"""Gemini Live bidirectional WebSocket voice bridge enforcing Option A and tool guards."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import json
import logging
import math
import time
from typing import Any
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types
from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.address_parser import parse_address_locally, redact_for_llm
from app.agent.claim_filter import output_claims_completed_action
from app.agent.guards import (
    GuardKind,
    check_pre_llm_guards,
    is_acknowledgement,
    is_spoken_yes,
)
from app.agent.language import detect_language
from app.models.schema import Language
from app.agent.templates import render_template
from app.agent.validators import (
    IST,
    MAX_REATTEMPT_DAYS,
    is_valid_pincode_format,
    resolve_reattempt_date,
    validate_slot,
)
from app.api.auth import get_app_settings, get_ws_manager, verify_ws_call_pass, verify_ws_ops_auth
from app.core.config import Settings
from app.core.crypto import decrypt_secret
from app.core.db import get_db, get_session_factory
from app.core.logging import scrub_pii
from app.models.schema import (
    ActionType,
    BrandConfig,
    Conversation,
    ConversationState,
    OptOut,
    Message,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.services.brands import get_brand_config
from app.services.cost import compute_cost_inr
from app.services.orchestrator import carry_waiting_request, decrypt_shipment_pii
from app.tms.client import TmsClient, TmsError
from app.tms.writeback import (
    TmsWritePermanentError,
    TmsWriteUnknownOutcomeError,
    execute_idempotent_write,
    successful_writes,
)
from app.voice.dialer import INPUT_SAMPLE_RATE, OUTPUT_SAMPLE_RATE

logger = logging.getLogger(__name__)

router = APIRouter(tags=["voice"])

INPUT_AUDIO_MIME = f"audio/pcm;rate={INPUT_SAMPLE_RATE}"
_MAX_AUDIO_CHUNK_BYTES = 128 * 1024
_MAX_TEXT_INPUT_CHARS = 2000
_MAX_TRANSCRIPT_ENTRIES = 200

_CONFIRMABLE_ACTIONS = frozenset({"reattempt", "address_update", "prepaid", "rto"})
_INELIGIBLE_VOICE_STATES = frozenset(
    {
        ConversationState.OPTED_OUT.value,
        ConversationState.CLOSED_POLITE.value,
        ConversationState.HUMAN_TAKEOVER.value,
        ConversationState.RESOLVED.value,
        ConversationState.RTO_CONFIRMED.value,
    }
)
_SENSITIVE_PENDING_KEYS = frozenset({"line1", "landmark", "note", "address", "street"})

_LANGUAGE_LABELS = {
    "en": "English",
    "hi": "Hindi (Devanagari)",
    "hinglish": "Hinglish (Hindi in Roman script mixed with English)",
    "ta": "Tamil",
}


# Seconds without another word before a customer turn is checked, if the agent stays silent.
_CUSTOMER_TURN_GAP_SECONDS = 1.5
_MAX_CORRECTIONS = 2
_CALL_NOTICE = {
    "en": "I am an AI assistant. Google's AI processes the audio of this call, so please do not say your address or phone number.",
    "hinglish": "Main ek AI assistant hoon. Is call ki awaaz Google ka AI process karta hai, isliye apna address ya phone number mat boliye.",
    "hi": "मैं एक एआई असिस्टेंट हूँ। इस कॉल की आवाज़ गूगल का एआई प्रोसेस करता है, इसलिए अपना पता या फ़ोन नंबर मत बोलिए।",
    "ta": "நான் ஒரு AI உதவியாளர். இந்த அழைப்பின் குரலை Google AI செயலாக்குகிறது, அதனால் உங்கள் முகவரி அல்லது ஃபோன் எண்ணைச் சொல்ல வேண்டாம்.",
}
_CORRECTION_CUE = (
    "[System note, not the customer] You just said something was done, but nothing is booked yet. "
    "Correct that in one short sentence, then ask your question again and wait for a clear yes."
)
_NOT_BOOKED_SAY = (
    "Nothing is booked yet. Tell the customer it could not be confirmed on this call and that a "
    "person from the delivery team will check and get back to them. Do not say it is booked."
)
_ANSWER_MISSING = {"ok": False, "error": "ask_customer_and_wait_for_reply"}
_ASK_FOR_A_CLEAR_YES = (
    "That was not a clear yes. Ask again and wait for a clear yes, such as 'yes', 'haan' or "
    "'ஆம்', or ask them to type Yes in the chat."
)


class CallTurns:
    """The call transcript, one entry per speaker turn.

    The model sends speech in fragments; masking needs whole turns, or an address split across
    two fragments gets through.
    """

    def __init__(self) -> None:
        self.items: list[tuple[str, str, datetime]] = []

    def add(self, role: str, fragment: str) -> None:
        if self.items and self.items[-1][0] == role:
            _, text, started = self.items[-1]
            self.items[-1] = (role, (text + fragment)[:_MAX_TEXT_INPUT_CHARS], started)
        elif len(self.items) < _MAX_TRANSCRIPT_ENTRIES:
            self.items.append((role, fragment, datetime.now(UTC)))


def _open_dates(now: datetime) -> list[str]:
    """The days a re-attempt may be booked for, as "2026-12-28 (Monday)"."""
    today = now.astimezone(IST).date()
    days = (today + timedelta(days=offset) for offset in range(MAX_REATTEMPT_DAYS + 1))
    return [f"{day.isoformat()} ({day.strftime('%A')})" for day in days if day.weekday() != 6]


def _safe_metadata_text(value: str | None) -> str:
    if not value:
        return ""
    return redact_for_llm(str(value)).strip()


def _mask_pending_payload(pending: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(pending, dict):
        return {}
    masked: dict[str, Any] = {}
    for key, val in pending.items():
        key_str = str(key)
        if key_str.lower() in _SENSITIVE_PENDING_KEYS and val:
            masked[key_str] = "[REDACTED]"
        elif isinstance(val, dict):
            masked[key_str] = _mask_pending_payload(val)
        elif isinstance(val, str):
            masked[key_str] = scrub_pii(val)
        else:
            masked[key_str] = val
    return masked


def _mask_transcript_text(text: str, name: str = "", address: str = "") -> str:
    parsed = parse_address_locally(text)
    cleaned = redact_for_llm(text, name, address, parsed).strip()
    return cleaned[:_MAX_TEXT_INPUT_CHARS]


def _endpoint_and_payload(awb: str, pending: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    encoded_awb = quote(awb, safe="")
    action = str(pending["action"])
    if action == "reattempt":
        return (
            "reattempt",
            f"/v1/shipments/{encoded_awb}/reattempt",
            {
                "date": pending["date"],
                "slot": pending["slot"],
                "note": pending.get("note", ""),
            },
        )
    if action == "address_update":
        return (
            "address_update",
            f"/v1/shipments/{encoded_awb}/address",
            {
                "line1": pending.get("line1", ""),
                "landmark": pending.get("landmark", ""),
                "city": pending.get("city", ""),
                "pincode": pending["pincode"],
            },
        )
    if action == "prepaid":
        return (
            "prepaid",
            f"/v1/shipments/{encoded_awb}/payment-mode",
            {"mode": "prepaid"},
        )
    if action == "rto":
        return (
            "rto",
            f"/v1/shipments/{encoded_awb}/rto",
            {"reason": pending.get("reason", "customer_requested")},
        )
    raise ValueError(f"Unsupported confirmable action: {action}")


def build_masked_voice_system_instruction(
    shipment: Shipment,
    conversation: Conversation,
    brand: BrandConfig,
    *,
    now_utc: datetime | None = None,
) -> str:
    """Build a strict Option A PII-free system instruction for Gemini Live voice calls.

    Never reads or decrypts customer names, phone numbers, emails, or stored street addresses.
    """
    now = now_utc if now_utc is not None else datetime.now(UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    now_ist = now.astimezone(IST)
    today_str = f"{now_ist.date().isoformat()} ({now_ist.strftime('%A')})"

    lang_code = (conversation.language or "en").strip().lower()
    lang_desc = _LANGUAGE_LABELS.get(lang_code, "English")
    brand_name = _safe_metadata_text(brand.brand_name) or "the brand"
    brand_tone = _safe_metadata_text(brand.tone) or "warm_concise"
    allowed_actions = ", ".join(str(a) for a in (brand.allowed_actions or [])) or "reattempt"
    escalation = _safe_metadata_text(brand.escalation_contact) or "support"
    reason_code = _safe_metadata_text(shipment.reason_code) or "UNKNOWN"
    city = _safe_metadata_text(shipment.city) or "unspecified"
    item_summary = _safe_metadata_text(shipment.item_summary) or "your order"
    cod_amount = f"INR {shipment.cod_amount}" if shipment.cod_amount is not None else "COD"
    attempt_no = int(shipment.attempt_no or 1)

    instruction = (
        f"You are a warm, respectful, and supportive delivery coordinator calling on behalf of {brand_name}.\n"
        f"Tone: {brand_tone}. Speak naturally like a caring human coordinator — acknowledge the customer's schedule or concern gently, avoid robotic IVR phrasing, and keep turns concise and clear over audio.\n"
        f"Active language code: {lang_code} ({lang_desc}). Speak politely and naturally in this language unless the customer switches.\n"
        f"Today's date in IST (Asia/Kolkata): {today_str}.\n"
        "\n"
        "Non-PII shipment context:\n"
        f"- Reason code: {reason_code}\n"
        f"- Delivery attempt: {attempt_no}\n"
        f"- Payment / COD amount: {cod_amount}\n"
        f"- City: {city}\n"
        f"- Item summary: {item_summary}\n"
        f"- Allowed actions for this brand: {allowed_actions}\n"
        f"- Escalation channel: {escalation}\n"
        "\n"
        "Mandatory rules:\n"
        "1. Privacy (Option A): Never ask the customer to read phone numbers, email addresses, or full street addresses aloud. "
        "For address updates, check only the 6-digit pincode using check_pincode and confirm the non-PII pincode before directing them to share full street details safely in chat if needed.\n"
        "2. No promises: Never promise discounts, refunds, waivers, or free delivery.\n"
        f"3. Re-attempt window: only these dates are open: {', '.join(_open_dates(now))}. NEVER Sunday. If the customer asks for any other day, politely offer the nearest open one. Never pick a day or time the customer did not say; ask.\n"
        "4. Two-turn confirmation: First call propose_outcome with the chosen action, read back the non-PII summary clearly, and ask for explicit confirmation. "
        "Wait for the customer's clear yes before calling confirm_and_write_tms. If what you heard is unclear or off topic, ask again.\n"
        "Until confirm_and_write_tms returns ok:true, the delivery is NOT booked: never say it is scheduled, booked, updated or done. "
        "Ask 'Shall I book ...?' instead. If a tool returns ok:false, never claim success; follow its 'say' text if it has one.\n"
        "5. Opt-out: If the customer says STOP, do not call again, or withdraws consent, immediately call opt_out_customer, apologize briefly, and end the call.\n"
        "6. Only use actions listed in Allowed actions for this brand.\n"
    )
    return scrub_pii(instruction)


def build_greeting_cue(language: str | None) -> str:
    """Make the agent speak first, starting with who it is and where the audio goes."""
    notice = _CALL_NOTICE.get((language or "en").strip().lower(), _CALL_NOTICE["en"])
    return (
        "[System note, not the customer] The customer just answered. Greet them for the brand, then "
        f"say this in full: \"{notice}\" Then ask when they would like the delivery."
    )


def build_voice_tools() -> list[types.Tool]:
    """Return Gemini Live function declarations matching VoiceToolExecutor."""
    declarations = [
        types.FunctionDeclaration(
            name="check_pincode",
            description="Validate a 6-digit Indian pincode and check delivery serviceability via TMS.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "pincode": {
                        "type": "string",
                        "description": "Exactly 6 ASCII digits representing the Indian postal pincode.",
                    }
                },
                "required": ["pincode"],
            },
        ),
        types.FunctionDeclaration(
            name="propose_outcome",
            description=(
                "Stage a customer-chosen NDR resolution for two-turn confirmation. "
                "Does NOT write to TMS yet; read back the non-PII summary and wait for yes."
            ),
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["reattempt", "address_update", "prepaid", "rto"],
                    },
                    "date": {
                        "type": "string",
                        "description": "IST delivery date in YYYY-MM-DD format (today..+3 days, never Sunday).",
                    },
                    "day_offset": {
                        "type": "integer",
                        "description": "Optional IST day offset from today (0..3) when date is omitted.",
                    },
                    "slot": {
                        "type": "string",
                        "enum": ["morning", "afternoon", "evening"],
                    },
                    "pincode": {
                        "type": "string",
                        "description": "6-digit pincode for address_update.",
                    },
                    "city": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["action"],
            },
        ),
        types.FunctionDeclaration(
            name="confirm_and_write_tms",
            description=(
                "Execute the staged pending_action write-back to TMS synchronously. "
                "Call ONLY after the customer explicitly confirmed the summary from propose_outcome."
            ),
            parameters_json_schema={"type": "object", "properties": {}},
        ),
        types.FunctionDeclaration(
            name="opt_out_customer",
            description="Immediately opt out the customer from all outbound contact on this tenant.",
            parameters_json_schema={
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                },
            },
        ),
    ]
    # Some Live models run tools in the background by default, and would then speak about a booking
    # before the TMS has answered.
    for declaration in declarations:
        declaration.behavior = types.Behavior.BLOCKING
    return [types.Tool(function_declarations=declarations)]


def _format_live_error_detail(exc: Exception, *, api_key: str = "", api_version: str = "") -> tuple[str, str]:
    """Return scrubbed (log_detail, user_message) for a Gemini Live session exception."""
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    reason_raw = getattr(response, "reason_phrase", None) or ""
    body_raw = getattr(response, "body", None)
    body_text = ""
    if isinstance(body_raw, (bytes, bytearray)):
        body_text = body_raw.decode("utf-8", errors="replace")
    elif isinstance(body_raw, str):
        body_text = body_raw
    snippet = " ".join(part for part in (str(reason_raw).strip(), body_text.strip()) if part)
    if api_key:
        snippet = snippet.replace(api_key, "[REDACTED]")
    snippet = scrub_pii(snippet)[:200].strip()

    if status_code is not None:
        log_detail = f"http_status={status_code} api_version={api_version}"
        if snippet:
            log_detail = f"{log_detail} reason={snippet!r}"
        user_msg = (
            f"Gemini Live rejected the handshake (HTTP {status_code}) on {api_version or 'default'}. "
            "Verify VOICE_LIVE_MODEL, VOICE_LIVE_API_VERSION (v1beta/v1alpha), and GEMINI_API_KEY access."
        )
        return log_detail, user_msg

    log_detail = f"api_version={api_version}"
    if snippet:
        log_detail = f"{log_detail} detail={snippet!r}"
    return log_detail, "Voice session terminated unexpectedly"


def build_live_connect_config(system_instruction: str) -> types.LiveConnectConfig:
    """Build LiveConnectConfig using google-genai types without deprecated options."""
    return types.LiveConnectConfig(
        response_modalities=[types.Modality.AUDIO],
        system_instruction=types.Content(parts=[types.Part(text=system_instruction)]),
        tools=build_voice_tools(),
        input_audio_transcription=types.AudioTranscriptionConfig(),
        output_audio_transcription=types.AudioTranscriptionConfig(),
    )


class VoiceToolExecutor:
    """Server-side authoritative tool executor shared by Gemini Live loop and unit tests."""

    def __init__(
        self,
        session: AsyncSession,
        shipment: Shipment,
        conversation: Conversation,
        brand: BrandConfig,
        tms_client: TmsClient,
        settings: Settings,
        *,
        ws_manager: Any = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.session = session
        self.shipment = shipment
        self.conversation = conversation
        self.brand = brand
        self.tms_client = tms_client
        self.settings = settings
        self.ws_manager = ws_manager
        self._clock = clock or (lambda: datetime.now(UTC))
        # What still has to happen before a write: the agent reads the request back, then the
        # customer answers. None means the customer has answered.
        self._waiting_for: str | None = "read_back"
        # The exact request read out on this call; the customer can type another in the chat.
        self.read_out: dict[str, Any] | None = None
        # What the customer has said in reply, and whether it was neither a yes nor a no.
        self._answer = ""
        self._unclear = False
        self._wrote = False
        self.claimed_early = False

    def note_agent_speech(self) -> None:
        """The agent spoke, so what the customer says next answers it."""
        if self._waiting_for == "read_back":
            self._waiting_for = "customer"
        self._answer = ""

    def note_customer_turn(self, text: str) -> None:
        """The customer answered. Only a clear yes, with no condition, is consent.

        A pause splits one answer into several calls, so the whole answer is judged each time.
        """
        if self._waiting_for == "read_back" or not text.strip():
            return
        self._answer = f"{self._answer} {text.strip()}".strip()
        guard = check_pre_llm_guards(self._answer, self._language())
        declined = guard is not None and guard.kind != GuardKind.CONFIRM_YES
        slot = (self.read_out or {}).get("slot")
        consent = not declined and (
            guard is not None
            or is_spoken_yes(self._answer, slot)
            # "Thank you" after a yes doesn't take it back.
            or (self._waiting_for is None and is_acknowledgement(text))
        )
        self._waiting_for = None if consent else "customer"
        self._unclear = not consent and not declined

    async def finish_customer_turn(self, text: str) -> bool:
        """Opt out at once if the customer said STOP, whatever the model makes of it."""
        guard = check_pre_llm_guards(text, self._language())
        if guard is None or guard.kind != GuardKind.OPT_OUT:
            return False
        await self.session.refresh(self.conversation)
        if not self.conversation.opted_out:
            await self.opt_out_customer("customer_opt_out:voice_guard")
        return True

    def is_false_claim(self, agent_turn: str) -> bool:
        """True if the agent said something is booked before any write went through."""
        return not self._wrote and output_claims_completed_action(agent_turn)

    def _language(self) -> Language:
        try:
            return Language(self.conversation.language)
        except ValueError:
            return Language.EN

    def _utcnow(self) -> datetime:
        now = self._clock()
        return now if now.tzinfo is not None else now.replace(tzinfo=UTC)

    async def _broadcast(self, event: dict[str, Any]) -> None:
        if self.ws_manager is None:
            return
        try:
            await self.ws_manager.broadcast(event)
        except Exception as exc:
            logger.warning(
                "voice_ws_broadcast_failed conv_id=%s error_type=%s",
                self.conversation.id,
                type(exc).__name__,
            )

    def _append_event(self, event_type: str, payload_masked: dict[str, Any]) -> None:
        self.session.add(
            TimelineEvent(
                shipment_id=self.shipment.id,
                tms_key_hash=self.shipment.tms_key_hash,
                awb=self.shipment.awb,
                conversation_id=self.conversation.id,
                actor=TimelineActor.VOICE_AGENT.value,
                event_type=event_type,
                payload_masked=payload_masked,
            )
        )

    async def _is_opted_out(self) -> bool:
        if self.conversation.opted_out or self.conversation.state == ConversationState.OPTED_OUT.value:
            return True
        if not self.shipment.customer_phone_hash:
            return False
        existing = (
            await self.session.execute(
                select(OptOut.tms_key_hash).where(
                    OptOut.tms_key_hash == self.shipment.tms_key_hash,
                    OptOut.phone_hash == self.shipment.customer_phone_hash,
                )
            )
        ).scalar_one_or_none()
        return existing is not None

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        """Validate 6-digit pincode format and verify serviceability via TMS."""
        started = time.monotonic()
        raw_pin = str(pincode or "").strip()
        if not is_valid_pincode_format(raw_pin):
            return {
                "ok": False,
                "error": "invalid_pincode:must_be_6_digits",
                "serviceable": False,
            }
        try:
            result = await self.tms_client.check_pincode(raw_pin)
        except TmsError as exc:
            logger.warning(
                "voice_tool_check_pincode_error conv_id=%s awb=%s status_code=%s",
                self.conversation.id,
                self.shipment.awb,
                exc.status_code,
            )
            return {
                "ok": False,
                "error": "tms_pincode_lookup_failed",
                "serviceable": False,
            }

        self._append_event(
            "pincode_checked",
            {
                "pincode": raw_pin,
                "serviceable": bool(result.serviceable),
                "city": scrub_pii(result.city or ""),
                "source": "voice",
            },
        )
        await self.session.commit()
        duration_ms = round((time.monotonic() - started) * 1000, 1)
        logger.info(
            "voice_tool_executed conv_id=%s tool=check_pincode serviceable=%s duration_ms=%s",
            self.conversation.id,
            bool(result.serviceable),
            duration_ms,
        )
        return {
            "ok": True,
            "pincode": raw_pin,
            "serviceable": bool(result.serviceable),
            "city": scrub_pii(result.city or ""),
            "state": scrub_pii(result.state or ""),
        }

    async def propose_outcome(
        self,
        action: str,
        *,
        date: str | None = None,
        day_offset: int | None = None,
        slot: str | None = None,
        pincode: str | None = None,
        city: str | None = None,
        line1: str | None = None,
        landmark: str | None = None,
        reason: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Validate and stage a resolution in pending_action for two-turn confirmation."""
        # The chat or the desk may have changed the conversation since the call started.
        await self.session.refresh(self.conversation)
        if await self._is_opted_out():
            return {"ok": False, "error": "conversation_opted_out"}
        if self.conversation.state in _INELIGIBLE_VOICE_STATES:
            return {"ok": False, "error": f"conversation_closed:{self.conversation.state}"}

        normalized_action = str(action or "").strip().lower()
        if normalized_action not in _CONFIRMABLE_ACTIONS:
            return {"ok": False, "error": f"unsupported_action:{normalized_action}"}
        allowed = [str(a).strip().lower() for a in (self.brand.allowed_actions or [])]
        if normalized_action not in allowed:
            return {
                "ok": False,
                "error": f"action_not_allowed_for_brand:{normalized_action}",
                "allowed_actions": allowed,
            }

        pending: dict[str, Any]
        if normalized_action == "reattempt":
            resolved_date, err = resolve_reattempt_date(day_offset, date, now_utc=self._utcnow())
            if err is not None or resolved_date is None:
                return {
                    "ok": False,
                    "error": err or "invalid_date",
                    "valid_dates": _open_dates(self._utcnow()),
                }
            valid_slot = validate_slot(slot)
            if valid_slot is None:
                return {"ok": False, "error": "invalid_slot:expected morning, afternoon, or evening"}
            pending = {
                "action": "reattempt",
                "date": resolved_date.isoformat(),
                "slot": valid_slot,
                "note": scrub_pii(note or ""),
            }
        elif normalized_action == "address_update":
            clean_pin = str(pincode or "").strip()
            if not is_valid_pincode_format(clean_pin):
                return {"ok": False, "error": "invalid_pincode:must_be_6_digits"}
            pin_check = await self.check_pincode(clean_pin)
            if not pin_check.get("ok"):
                return {
                    "ok": False,
                    "error": str(pin_check.get("error") or "tms_pincode_lookup_failed"),
                    "pincode": clean_pin,
                }
            if not pin_check.get("serviceable"):
                return {
                    "ok": False,
                    "error": "pincode_not_serviceable",
                    "pincode": clean_pin,
                }
            verified_city = scrub_pii(city or pin_check.get("city") or self.shipment.city or "")
            if not str(line1 or "").strip():
                logger.info(
                    "voice_tool_executed conv_id=%s tool=propose_outcome action=address_update requires_chat=true",
                    self.conversation.id,
                )
                return {
                    "ok": True,
                    "pincode_verified": True,
                    "requires_chat_for_address": True,
                    "pincode": clean_pin,
                    "city": verified_city,
                }
            pending = {
                "action": "address_update",
                "pincode": clean_pin,
                "city": verified_city,
                "line1": str(line1 or "").strip(),
                "landmark": str(landmark or "").strip(),
            }
        elif normalized_action == "prepaid":
            pending = {"action": "prepaid"}
        else:
            pending = {
                "action": "rto",
                "reason": scrub_pii(reason or "customer_requested"),
            }

        pending = carry_waiting_request(pending, self.conversation.pending_action)
        masked_pending = _mask_pending_payload(pending)
        self._waiting_for = "read_back"
        self.read_out = pending
        self._answer, self._unclear = "", False
        self.conversation.pending_action = pending
        self.conversation.state = ConversationState.AWAITING_CONFIRMATION.value
        self._append_event(
            "confirmation_requested",
            {
                "channel": "voice",
                "pending": masked_pending,
            },
        )
        await self.session.commit()
        await self._broadcast(
            {
                "event": "conversation_updated",
                "conversation_id": str(self.conversation.id),
                "awb": self.shipment.awb,
                "state": self.conversation.state,
                "final_action": self.conversation.final_action,
                "opted_out": self.conversation.opted_out,
            }
        )
        logger.info(
            "voice_tool_executed conv_id=%s tool=propose_outcome action=%s",
            self.conversation.id,
            normalized_action,
        )
        return {
            "ok": True,
            "awaiting_confirmation": True,
            "booked": False,
            "pending": masked_pending,
            "say": self._read_back(pending),
        }

    def _read_back(self, pending: dict[str, Any]) -> str:
        """The question to ask, without any address (nothing with one is read out on a call)."""
        action = str(pending["action"])
        if action == "address_update":
            question = f"Shall I update the address to the one you sent in chat, pincode {pending['pincode']}?"
        elif action == "reattempt":
            question = render_template(
                "confirm_reattempt", self._language(), date=pending["date"], slot=pending["slot"]
            )
        else:
            question = render_template(
                f"confirm_{action}", self._language(), awb=self.shipment.awb
            )
        return f"Not booked yet. Ask this in the customer's language, then wait: {question}"

    async def _is_being_returned(self) -> bool:
        """Ask the TMS whether this shipment is already in RTO_CONFIRMED."""
        try:
            remote = await self.tms_client.get_shipment(self.shipment.awb)
        except TmsError as exc:
            logger.warning(
                "voice_return_check_failed conv_id=%s awb=%s error=%s",
                self.conversation.id,
                self.shipment.awb,
                exc.safe_detail,
            )
            plans = await successful_writes(self.session, self.shipment, "reattempt", "rto")
            return bool(plans) and plans[-1].action == "rto"
        return remote.status.strip().upper() == "RTO_CONFIRMED"

    async def confirm_and_write_tms(self) -> dict[str, Any]:
        """Synchronously commit the staged pending_action to TMS using Idempotency-Key."""
        await self.session.refresh(self.conversation)
        if await self._is_opted_out():
            return {"ok": False, "error": "conversation_opted_out"}

        pending = self.conversation.pending_action
        if (
            self.conversation.state != ConversationState.AWAITING_CONFIRMATION.value
            or not isinstance(pending, dict)
            or pending.get("action") not in _CONFIRMABLE_ACTIONS
        ):
            return {"ok": False, "error": "no_pending_confirmation"}
        if pending != self.read_out:
            return {
                "ok": False,
                "error": "request_changed_in_chat",
                "say": "Nothing is booked. Ask what the customer wants now, then call propose_outcome.",
            }
        if self._waiting_for is not None:
            if self._unclear:
                say = f"{_ASK_FOR_A_CLEAR_YES} {self._read_back(pending)}"
                return {**_ANSWER_MISSING, "say": say}
            return dict(_ANSWER_MISSING)

        action = str(pending["action"]).strip().lower()
        allowed = [str(a).strip().lower() for a in (self.brand.allowed_actions or [])]
        if action not in allowed:
            return {"ok": False, "error": f"action_not_allowed_for_brand:{action}"}

        if action == "reattempt":
            resolved_date, err = resolve_reattempt_date(
                None, str(pending.get("date") or ""), now_utc=self._utcnow()
            )
            valid_slot = validate_slot(str(pending.get("slot") or ""))
            if err is not None or resolved_date is None or valid_slot is None:
                return {
                    "ok": False,
                    "error": err or "invalid_slot",
                    "valid_dates": _open_dates(self._utcnow()),
                }
        elif action == "address_update":
            if not is_valid_pincode_format(str(pending.get("pincode") or "")):
                return {"ok": False, "error": "invalid_pincode:must_be_6_digits"}
            if not str(pending.get("line1") or "").strip():
                return {"ok": False, "error": "address_line1_required_collect_via_chat"}

        returned = action != "rto" and await self._is_being_returned()
        # A STOP in the chat may have arrived while the TMS was answering.
        await self.session.refresh(self.conversation, with_for_update=returned or None)
        if await self._is_opted_out():
            await self.session.commit()
            return {"ok": False, "error": "conversation_opted_out"}
        if returned:
            self.conversation.state = ConversationState.HUMAN_TAKEOVER.value
            self.conversation.pending_action = None
            self.conversation.next_reminder_at = None
            self.conversation.next_voice_at = None
            self._append_event(
                "guard_triggered",
                {
                    "kind": "change_after_return",
                    "requested": action,
                    "channel": "voice",
                },
            )
            await self.session.commit()
            await self._broadcast(
                {
                    "event": "conversation_updated",
                    "conversation_id": str(self.conversation.id),
                    "awb": self.shipment.awb,
                    "state": self.conversation.state,
                    "final_action": self.conversation.final_action,
                    "opted_out": self.conversation.opted_out,
                }
            )
            return {
                "ok": False,
                "error": "shipment_already_rto_escalated_to_ops",
                "say": _NOT_BOOKED_SAY,
                "action": action,
                "status": ConversationState.HUMAN_TAKEOVER.value,
            }

        waiting = pending.get("also") if isinstance(pending.get("also"), dict) else None
        action_name, endpoint, payload = _endpoint_and_payload(self.shipment.awb, pending)
        masked_pending = _mask_pending_payload(pending)
        try:
            result = await execute_idempotent_write(
                self.session,
                self.tms_client,
                self.shipment,
                self.conversation.id,
                action_name,
                endpoint,
                payload,
            )
        except (TmsWritePermanentError, TmsWriteUnknownOutcomeError) as exc:
            logger.warning(
                "voice_tool_confirm_tms_error conv_id=%s action=%s error_type=%s status_code=%s",
                self.conversation.id,
                action_name,
                type(exc).__name__,
                exc.status_code,
            )
            unknown = isinstance(exc, TmsWriteUnknownOutcomeError)
            await self._hand_failed_write_to_desk(action_name, exc.idempotency_key, unknown=unknown)
            return {
                "ok": False,
                "error": "tms_write_unknown_outcome" if unknown else "tms_write_permanent_error",
                "say": _NOT_BOOKED_SAY,
                "action": action_name,
            }

        self._wrote = True
        now = self._utcnow()
        # A STOP or a takeover that arrived during the write stands; the booking is still recorded.
        await self.session.refresh(self.conversation, with_for_update=True)
        overtaken = self.conversation.opted_out or self.conversation.state in (
            ConversationState.HUMAN_TAKEOVER.value,
            ConversationState.OPTED_OUT.value,
        )
        target_state = (
            ConversationState.RTO_CONFIRMED.value
            if action_name == "rto"
            else ConversationState.RESOLVED.value
        )
        self.conversation.final_action = action_name
        self.conversation.resolved_at = self.conversation.resolved_at or now
        self.conversation.next_reminder_at = None
        self.conversation.next_voice_at = None

        masked_next: dict[str, Any] | None = None
        if overtaken:
            pass
        elif waiting is not None:
            waiting_action = str(waiting.get("action") or "").strip().lower()
            next_confirmable = False
            if waiting_action in _CONFIRMABLE_ACTIONS:
                if waiting_action == "reattempt":
                    w_date, w_err = resolve_reattempt_date(
                        None, str(waiting.get("date") or ""), now_utc=now
                    )
                    w_slot = validate_slot(str(waiting.get("slot") or ""))
                    next_confirmable = w_err is None and w_date is not None and w_slot is not None
                elif waiting_action == "address_update":
                    next_confirmable = bool(
                        is_valid_pincode_format(str(waiting.get("pincode") or ""))
                        and str(waiting.get("line1") or "").strip()
                    )
                else:
                    next_confirmable = True
            self.conversation.pending_action = waiting
            self._waiting_for = "read_back"
            self.read_out = waiting
            self._answer, self._unclear = "", False
            self.conversation.state = (
                ConversationState.AWAITING_CONFIRMATION.value
                if next_confirmable
                else ConversationState.AWAITING_REPLY.value
            )
            masked_next = _mask_pending_payload(waiting)
            self._append_event(
                "confirmation_requested",
                {
                    "channel": "voice",
                    "pending": masked_next,
                    "queued_after": action_name,
                },
            )
        else:
            self.conversation.pending_action = None
            self.conversation.state = target_state

        self._append_event(
            "outcome_confirmed",
            {
                "channel": "voice",
                "action": action_name,
                "pending": masked_pending,
                "idempotency_key": result.idempotency_key,
                "deduped": bool(result.deduped),
            },
        )
        await self.session.commit()
        await self._broadcast(
            {
                "event": "conversation_updated",
                "conversation_id": str(self.conversation.id),
                "awb": self.shipment.awb,
                "state": self.conversation.state,
                "final_action": action_name,
                "opted_out": self.conversation.opted_out,
            }
        )
        logger.info(
            "voice_tool_executed conv_id=%s tool=confirm_and_write_tms action=%s deduped=%s",
            self.conversation.id,
            action_name,
            bool(result.deduped),
        )
        response: dict[str, Any] = {
            "ok": True,
            "action": action_name,
            "status": self.conversation.state,
            "idempotency_key": result.idempotency_key,
            "deduped": bool(result.deduped),
        }
        if masked_next is not None:
            response["pending_next"] = masked_next
            response["awaiting_next_confirmation"] = (
                self.conversation.state == ConversationState.AWAITING_CONFIRMATION.value
            )
        return response

    async def _hand_failed_write_to_desk(self, action: str, key: str, *, unknown: bool) -> None:
        """Leave the same trail as the chat, so the desk can check or retry the write."""
        await self.session.refresh(self.conversation, with_for_update=True)
        if not self.conversation.opted_out:
            self.conversation.state = ConversationState.HUMAN_TAKEOVER.value
        self.conversation.pending_action = {
            "action": "ops_reconcile",
            "original_action": action,
            "idempotency_key": key,
            "status": "unknown_timeout" if unknown else "failed_permanent",
        }
        self.conversation.next_reminder_at = None
        self.conversation.next_voice_at = None
        self._append_event(
            "guard_triggered",
            {
                "kind": "tms_write_reconcile_pending" if unknown else "tms_write_permanent_failure",
                "action": action,
                "idempotency_key": key,
                "channel": "voice",
            },
        )
        await self.session.commit()
        await self._broadcast(
            {
                "event": "conversation_updated",
                "conversation_id": str(self.conversation.id),
                "awb": self.shipment.awb,
                "state": self.conversation.state,
                "final_action": self.conversation.final_action,
                "opted_out": self.conversation.opted_out,
            }
        )

    async def opt_out_customer(self, reason: str = "customer_opt_out:voice") -> dict[str, Any]:
        """Execute tenant-scoped STOP opt-out immediately and cancel pending actions."""
        await self.session.refresh(self.conversation)
        already_opted_out = bool(self.conversation.opted_out)
        safe_reason = scrub_pii(reason or "customer_opt_out:voice")[:255]
        encoded_awb = quote(self.shipment.awb, safe="")

        if not already_opted_out:
            try:
                await execute_idempotent_write(
                    self.session,
                    self.tms_client,
                    self.shipment,
                    self.conversation.id,
                    "opt_out",
                    f"/v1/shipments/{encoded_awb}/opt-out",
                    {},
                )
            except (TmsWritePermanentError, TmsWriteUnknownOutcomeError) as exc:
                logger.warning(
                    "voice_opt_out_tms_error conv_id=%s error_type=%s status_code=%s",
                    self.conversation.id,
                    type(exc).__name__,
                    exc.status_code,
                )
                self._append_event(
                    "tms_write_failed",
                    {
                        "action": "opt_out",
                        "error_type": type(exc).__name__,
                        "status_code": exc.status_code,
                    },
                )

        now = self._utcnow()
        self.conversation.opted_out = True
        # The desk still has to settle a write whose outcome is unknown.
        if (self.conversation.pending_action or {}).get("action") != "ops_reconcile":
            self.conversation.pending_action = None
        if self.conversation.final_action not in _CONFIRMABLE_ACTIONS:
            self.conversation.final_action = ActionType.OPT_OUT.value
        self.conversation.state = ConversationState.OPTED_OUT.value
        self.conversation.resolved_at = now
        self.conversation.next_reminder_at = None
        self.conversation.next_voice_at = None

        if self.shipment.customer_phone_hash:
            await self.session.execute(
                pg_insert(OptOut)
                .values(
                    tms_key_hash=self.shipment.tms_key_hash,
                    phone_hash=self.shipment.customer_phone_hash,
                    awb=self.shipment.awb,
                    reason=safe_reason,
                )
                .on_conflict_do_nothing(
                    index_elements=[OptOut.tms_key_hash, OptOut.phone_hash]
                )
            )

        self._append_event(
            "opt_out",
            {"channel": "voice", "reason": safe_reason},
        )
        await self.session.commit()
        await self._broadcast(
            {
                "event": "conversation_updated",
                "conversation_id": str(self.conversation.id),
                "awb": self.shipment.awb,
                "state": ConversationState.OPTED_OUT.value,
                "final_action": self.conversation.final_action,
                "opted_out": True,
            }
        )
        logger.info(
            "voice_tool_executed conv_id=%s tool=opt_out_customer",
            self.conversation.id,
        )
        return {
            "ok": True,
            "opted_out": True,
            "state": ConversationState.OPTED_OUT.value,
        }

    async def execute_tool_call(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        """Dispatch an untrusted model tool call with strict server-side validation."""
        conv_id = self.conversation.id
        safe_args = args if isinstance(args, dict) else {}
        try:
            if name == "check_pincode":
                return await self.check_pincode(str(safe_args.get("pincode") or ""))
            if name == "propose_outcome":
                day_offset_raw = safe_args.get("day_offset")
                day_offset = (
                    day_offset_raw
                    if isinstance(day_offset_raw, int) and not isinstance(day_offset_raw, bool)
                    else None
                )
                return await self.propose_outcome(
                    action=str(safe_args.get("action") or ""),
                    date=safe_args.get("date"),
                    day_offset=day_offset,
                    slot=safe_args.get("slot"),
                    pincode=safe_args.get("pincode"),
                    city=safe_args.get("city"),
                    reason=safe_args.get("reason"),
                )
            if name == "confirm_and_write_tms":
                return await self.confirm_and_write_tms()
            if name == "opt_out_customer":
                return await self.opt_out_customer(
                    str(safe_args.get("reason") or "customer_opt_out:voice")
                )
            return {"ok": False, "error": f"unknown_tool:{name}"}
        except Exception as exc:
            try:
                await self.session.rollback()
                await self.session.refresh(self.conversation)
                await self.session.refresh(self.shipment)
            except Exception:
                pass
            logger.error(
                "voice_tool_unhandled_error conv_id=%s tool=%s error_type=%s",
                conv_id,
                name,
                type(exc).__name__,
            )
            failed: dict[str, Any] = {"ok": False, "error": "tool_execution_error"}
            if name == "confirm_and_write_tms":
                failed["say"] = _NOT_BOOKED_SAY
                await self._flag_for_desk("voice_write_error")
            return failed

    async def _flag_for_desk(self, reason: str) -> None:
        try:
            self._append_event("needs_attention", {"reason": reason, "channel": "voice"})
            await self.session.commit()
        except Exception as exc:
            logger.error(
                "voice_flag_failed conv_id=%s error_type=%s",
                self.conversation.id,
                type(exc).__name__,
            )

    async def note_false_claim(self) -> None:
        """Record that the agent called something booked when it wasn't."""
        self.claimed_early = True
        self._append_event("guard_triggered", {"kind": "false_booking_claim", "channel": "voice"})
        await self.session.commit()

    async def _wait_for_another_call(self) -> None:
        """Let a customer whose line dropped mid-question answer the page's call again."""
        await self.session.refresh(self.conversation, with_for_update=True)
        if (
            self.read_out is not None
            and not self._wrote
            and not self.conversation.opted_out
            and self.conversation.state == ConversationState.AWAITING_CONFIRMATION.value
            and self.conversation.pending_action == self.read_out
        ):
            self.conversation.state = ConversationState.VOICE_ESCALATED.value
        await self.session.commit()

    async def close(self, *, dropped: bool = False) -> None:
        """Settle what the call left open; ``dropped`` means nobody chose to end it."""
        # The customer may wrongly think something is booked, so leave the chat to the desk.
        if self.claimed_early and not self._wrote and not self.conversation.opted_out:
            await self._flag_for_desk("voice_false_booking_claim")
        if dropped:
            await self._wait_for_another_call()


async def persist_voice_session_end(
    session: AsyncSession,
    *,
    shipment: Shipment,
    conversation: Conversation,
    settings: Settings,
    elapsed_seconds: float,
    transcripts: list[tuple[str, str, datetime]],
    reason: str = "ended",
    ws_manager: Any = None,
) -> None:
    """Persist voice duration, INR unit cost, masked transcripts, and end timeline event."""
    if not session.is_active:
        try:
            await session.rollback()
        except Exception:
            pass
    if sa_inspect(conversation).expired_attributes:
        await session.refresh(conversation)
    if sa_inspect(shipment).expired_attributes:
        await session.refresh(shipment)
    added_seconds = max(0, int(math.ceil(elapsed_seconds))) if elapsed_seconds > 0 else 0
    conversation.voice_seconds = int(conversation.voice_seconds or 0) + added_seconds
    conversation.estimated_cost_inr = compute_cost_inr(
        conversation.input_tokens,
        conversation.output_tokens,
        conversation.voice_seconds,
        settings,
    )

    # Saved calls are replayed to the text model as history.
    name, address = decrypt_shipment_pii(shipment, settings.DATA_ENCRYPTION_KEY)
    saved_count = 0
    for role, raw_text, said_at in transcripts[:_MAX_TRANSCRIPT_ENTRIES]:
        masked_text = _mask_transcript_text(raw_text, name, address)
        if not masked_text:
            continue
        direction = "inbound" if role == "customer" else "outbound"
        session.add(
            Message(
                conversation_id=conversation.id,
                direction=direction,
                channel="voice",
                body_raw=masked_text,
                body_masked=masked_text,
                metadata_json={"source": "gemini_live", "role": role},
                created_at=said_at,
            )
        )
        saved_count += 1

    session.add(
        TimelineEvent(
            shipment_id=shipment.id,
            tms_key_hash=shipment.tms_key_hash,
            awb=shipment.awb,
            conversation_id=conversation.id,
            actor=TimelineActor.VOICE_AGENT.value,
            event_type="voice_call_ended",
            payload_masked={
                "duration_seconds": added_seconds,
                "total_voice_seconds": conversation.voice_seconds,
                "estimated_cost_inr": str(conversation.estimated_cost_inr),
                "transcript_count": saved_count,
                "reason": scrub_pii(reason)[:64],
            },
        )
    )
    await session.commit()

    if ws_manager is not None:
        try:
            await ws_manager.broadcast(
                {
                    "event": "voice_call_ended",
                    "conversation_id": str(conversation.id),
                    "awb": shipment.awb,
                    "duration_seconds": added_seconds,
                    "estimated_cost_inr": str(conversation.estimated_cost_inr),
                    "state": conversation.state,
                }
            )
        except Exception:
            pass


@asynccontextmanager
async def _open_ws_db(websocket: WebSocket) -> AsyncIterator[AsyncSession]:
    override = websocket.app.dependency_overrides.get(get_db)
    if override is not None:
        gen = override()
        session = await gen.__anext__()
        try:
            yield session
        finally:
            try:
                await gen.aclose()
            except Exception:
                pass
        return
    async with get_session_factory()() as session:
        yield session


@asynccontextmanager
async def _open_ws_tms_client(websocket: WebSocket, api_key: str) -> AsyncIterator[TmsClient]:
    settings = get_app_settings(websocket)
    factory = getattr(websocket.app.state, "tms_client_factory", None)
    if factory is not None:
        client = factory(api_key)
    else:
        client = TmsClient(
            base_url=settings.TMS_BASE_URL,
            api_key=api_key,
            rate_limiter=websocket.app.state.rate_limiter,
        )
    try:
        yield client
    finally:
        aclose = getattr(client, "aclose", None)
        if callable(aclose):
            await aclose()


def _resolve_tenant_tms_key(shipment: Shipment, settings: Settings) -> str:
    if shipment.tms_key_ref:
        if not settings.DATA_ENCRYPTION_KEY:
            return ""
        try:
            return decrypt_secret(shipment.tms_key_ref, settings.DATA_ENCRYPTION_KEY).strip()
        except Exception:
            return ""
    return settings.TMS_API_KEY.strip()


async def _send_ws_json_safe(websocket: WebSocket, payload: dict[str, Any]) -> None:
    try:
        await websocket.send_json(payload)
    except Exception:
        pass


@router.websocket("/ws/voice/{conversation_id}")
async def ws_voice_endpoint(websocket: WebSocket, conversation_id: str) -> None:
    """Bidirectional WebSocket bridge (16 kHz PCM16 in / 24 kHz PCM16 out) to Gemini Live."""
    settings = get_app_settings(websocket)
    # 1. Authenticate strictly BEFORE accepting the upgrade: the customer's own call pass, or ops.
    is_customer = verify_ws_call_pass(websocket, conversation_id, settings)
    if not is_customer and not verify_ws_ops_auth(websocket, settings):
        await websocket.close(code=1008, reason="Unauthorized")
        return

    # 2. Validate conversation UUID BEFORE accepting.
    try:
        conv_uuid = UUID(conversation_id)
    except (ValueError, TypeError):
        await websocket.close(code=1008, reason="Invalid conversation_id")
        return

    # The API runs as one process, so a set in memory is enough to allow one call per chat.
    active: set[UUID] = websocket.app.state.active_voice_calls
    if conv_uuid in active:
        await websocket.close(code=1008, reason="A call is already in progress")
        return
    active.add(conv_uuid)
    try:
        await _run_voice_call(websocket, conv_uuid, settings, is_customer=is_customer)
    finally:
        active.discard(conv_uuid)


async def _run_voice_call(
    websocket: WebSocket, conv_uuid: UUID, settings: Settings, *, is_customer: bool
) -> None:
    ws_manager = get_ws_manager(websocket)

    async with _open_ws_db(websocket) as session:
        conv = await session.get(Conversation, conv_uuid)
        if conv is None:
            await websocket.close(code=1008, reason="Conversation not found")
            return
        shipment = await session.get(Shipment, conv.shipment_id)
        if shipment is None:
            await websocket.close(code=1008, reason="Shipment not found")
            return

        # 3. Block opted-out (flag or tenant opt_outs row) and closed conversations BEFORE accepting.
        if conv.opted_out or conv.state in _INELIGIBLE_VOICE_STATES:
            await websocket.close(code=1008, reason="Conversation ineligible for voice")
            return
        if is_customer and conv.state != ConversationState.VOICE_ESCALATED.value:
            await websocket.close(code=1008, reason="No call is waiting")
            return
        if shipment.customer_phone_hash:
            opt_out_exists = (
                await session.execute(
                    select(OptOut.tms_key_hash).where(
                        OptOut.tms_key_hash == shipment.tms_key_hash,
                        OptOut.phone_hash == shipment.customer_phone_hash,
                    )
                )
            ).scalar_one_or_none()
            if opt_out_exists is not None:
                await websocket.close(code=1008, reason="Conversation opted out")
                return

        await websocket.accept()

        # 4. Require env-configured Gemini Live credentials/model (never hardcode model IDs).
        api_key = settings.GEMINI_API_KEY.strip()
        model = settings.VOICE_LIVE_MODEL.strip()
        if not api_key or not model:
            await _send_ws_json_safe(
                websocket,
                {
                    "type": "error",
                    "code": "voice_not_configured",
                    "message": "Voice bridge requires GEMINI_API_KEY and VOICE_LIVE_MODEL",
                },
            )
            await websocket.close(code=1011)
            return

        tenant_api_key = _resolve_tenant_tms_key(shipment, settings)
        if not tenant_api_key:
            await _send_ws_json_safe(
                websocket,
                {
                    "type": "error",
                    "code": "tms_not_configured",
                    "message": "TMS API key is not configured for this conversation",
                },
            )
            await websocket.close(code=1011)
            return

        brand = await get_brand_config(session, shipment.brand_name)
        system_instruction = build_masked_voice_system_instruction(shipment, conv, brand)
        live_config = build_live_connect_config(system_instruction)

        name, address = decrypt_shipment_pii(shipment, settings.DATA_ENCRYPTION_KEY)
        turns = CallTurns()
        end_reason = "completed"
        started_monotonic = time.monotonic()

        async with _open_ws_tms_client(websocket, tenant_api_key) as tms_client:
            executor = VoiceToolExecutor(
                session=session,
                shipment=shipment,
                conversation=conv,
                brand=brand,
                tms_client=tms_client,
                settings=settings,
                ws_manager=ws_manager,
            )

            session.add(
                TimelineEvent(
                    shipment_id=shipment.id,
                    tms_key_hash=shipment.tms_key_hash,
                    awb=shipment.awb,
                    conversation_id=conv.id,
                    actor=TimelineActor.VOICE_AGENT.value,
                    event_type="voice_call_started",
                    payload_masked={
                        "model": model,
                        "sample_rate_in": INPUT_SAMPLE_RATE,
                        "sample_rate_out": OUTPUT_SAMPLE_RATE,
                        "joined_by": "customer" if is_customer else "ops",
                    },
                )
            )
            await session.commit()
            if ws_manager is not None:
                try:
                    await ws_manager.broadcast(
                        {
                            "event": "voice_call_started",
                            "conversation_id": str(conv.id),
                            "awb": shipment.awb,
                            "state": conv.state,
                        }
                    )
                except Exception:
                    pass

            await _send_ws_json_safe(
                websocket,
                {
                    "type": "status",
                    "status": "connecting",
                    "sample_rate_in": INPUT_SAMPLE_RATE,
                    "sample_rate_out": OUTPUT_SAMPLE_RATE,
                },
            )

            voice_session_factory = getattr(websocket.app.state, "voice_session_factory", None)
            voice_api_version = (settings.VOICE_LIVE_API_VERSION or "").strip() or "v1beta"
            genai_client: genai.Client | None = None
            try:
                if voice_session_factory is not None:
                    live_ctx = voice_session_factory(model=model, config=live_config)
                else:
                    genai_client = genai.Client(
                        api_key=api_key,
                        http_options=types.HttpOptions(api_version=voice_api_version),
                    )
                    live_ctx = genai_client.aio.live.connect(model=model, config=live_config)

                async with live_ctx as live_session:
                    await _send_ws_json_safe(
                        websocket,
                        {
                            "type": "status",
                            "status": "connected",
                            "sample_rate_in": INPUT_SAMPLE_RATE,
                            "sample_rate_out": OUTPUT_SAMPLE_RATE,
                        },
                    )

                    # Both directions and the timer below use one database session.
                    db_lock = asyncio.Lock()
                    stopped = asyncio.Event()
                    heard = ""  # what the customer said since the last check
                    spoken = ""  # what the agent said this turn
                    last_heard = 0.0
                    corrections = 0
                    gap_timer: asyncio.Task[None] | None = None

                    async def _check_customer_turn() -> bool:
                        """Act on what the customer just said. True means they said STOP."""
                        nonlocal heard
                        async with db_lock:
                            if stopped.is_set():
                                return True
                            text, heard = heard, ""
                            if not text.strip():
                                return False
                            if await executor.finish_customer_turn(text):
                                stopped.set()
                                return True
                            executor.note_customer_turn(text)
                            return False

                    async def _check_after_gap() -> None:
                        while (quiet := time.monotonic() - last_heard) < _CUSTOMER_TURN_GAP_SECONDS:
                            await asyncio.sleep(_CUSTOMER_TURN_GAP_SECONDS - quiet)
                        try:
                            await _check_customer_turn()
                        except Exception as exc:
                            logger.error(
                                "voice_turn_check_failed conv_id=%s error_type=%s",
                                conv.id,
                                type(exc).__name__,
                            )

                    def _restart_gap_timer() -> None:
                        nonlocal gap_timer, last_heard
                        last_heard = time.monotonic()
                        if gap_timer is None or gap_timer.done():
                            gap_timer = asyncio.create_task(_check_after_gap())

                    async def _finish_agent_turn() -> None:
                        nonlocal spoken, corrections
                        text, spoken = spoken, ""
                        if not executor.is_false_claim(text):
                            return
                        async with db_lock:
                            await executor.note_false_claim()
                        if corrections < _MAX_CORRECTIONS:
                            corrections += 1
                            await live_session.send_realtime_input(text=_CORRECTION_CUE)

                    async def _upstream() -> str:
                        nonlocal heard
                        while True:
                            message = await websocket.receive()
                            msg_type = message.get("type")
                            if msg_type == "websocket.disconnect":
                                return "client_disconnect"
                            raw_bytes = message.get("bytes")
                            if raw_bytes is not None:
                                if raw_bytes and len(raw_bytes) <= _MAX_AUDIO_CHUNK_BYTES:
                                    await live_session.send_realtime_input(
                                        audio=types.Blob(data=raw_bytes, mime_type=INPUT_AUDIO_MIME)
                                    )
                                continue
                            raw_text = message.get("text")
                            if raw_text is None:
                                continue
                            try:
                                frame = json.loads(raw_text)
                            except json.JSONDecodeError:
                                continue
                            if not isinstance(frame, dict):
                                continue
                            frame_type = str(frame.get("type") or "").strip().lower()
                            if frame_type == "hangup":
                                try:
                                    await live_session.send_realtime_input(audio_stream_end=True)
                                except Exception:
                                    pass
                                return "hangup"
                            if frame_type == "text":
                                text_val = str(frame.get("text") or "").strip()[:_MAX_TEXT_INPUT_CHARS]
                                safe_text = _mask_transcript_text(text_val, name, address) if text_val else ""
                                if safe_text:
                                    turns.add("customer", f"{safe_text} ")
                                    heard += f" {text_val}"
                                    if await _check_customer_turn():
                                        return "opt_out"
                                    await live_session.send_realtime_input(text=safe_text)

                    async def _downstream() -> str:
                        # google-genai AsyncSession.receive() yields one turn and breaks at
                        # turn_complete=True; loop until the upstream stream yields nothing.
                        nonlocal heard, spoken
                        while True:
                            saw_any = False
                            async for response in live_session.receive():
                                saw_any = True
                                content = getattr(response, "server_content", None)
                                if content is not None:
                                    in_tx = getattr(content, "input_transcription", None)
                                    if in_tx is not None and getattr(in_tx, "text", None):
                                        turns.add("customer", in_tx.text)
                                        heard += in_tx.text
                                        _restart_gap_timer()
                                        safe_in = _mask_transcript_text(in_tx.text)
                                        if safe_in:
                                            await _send_ws_json_safe(
                                                websocket,
                                                {"type": "transcript", "role": "customer", "text": safe_in},
                                            )
                                    model_turn = getattr(content, "model_turn", None)
                                    out_tx = getattr(content, "output_transcription", None)
                                    agent_text = getattr(out_tx, "text", None) if out_tx else None
                                    if agent_text or model_turn is not None:
                                        # The agent is answering, so the customer's turn is over.
                                        if await _check_customer_turn():
                                            return "opt_out"
                                    if model_turn is not None and getattr(model_turn, "parts", None):
                                        for part in model_turn.parts:
                                            inline_data = getattr(part, "inline_data", None)
                                            if inline_data is not None and getattr(inline_data, "data", None):
                                                await websocket.send_bytes(inline_data.data)
                                    if agent_text:
                                        turns.add("agent", agent_text)
                                        spoken += agent_text
                                        executor.note_agent_speech()
                                        safe_out = _mask_transcript_text(agent_text)
                                        if safe_out:
                                            await _send_ws_json_safe(
                                                websocket,
                                                {"type": "transcript", "role": "agent", "text": safe_out},
                                            )
                                    interrupted = getattr(content, "interrupted", None) is True
                                    if interrupted:
                                        await _send_ws_json_safe(
                                            websocket,
                                            {"type": "status", "status": "interrupted"},
                                        )
                                    if interrupted or getattr(content, "turn_complete", None) is True:
                                        await _finish_agent_turn()

                                tool_call = getattr(response, "tool_call", None)
                                if tool_call is not None and getattr(tool_call, "function_calls", None):
                                    if await _check_customer_turn():
                                        return "opt_out"
                                    fn_responses: list[types.FunctionResponse] = []
                                    should_close_opt_out = False
                                    for fc in tool_call.function_calls:
                                        fc_name = str(getattr(fc, "name", "") or "")
                                        async with db_lock:
                                            res = await executor.execute_tool_call(
                                                fc_name, getattr(fc, "args", None)
                                            )
                                        if not is_customer:
                                            await _send_ws_json_safe(
                                                websocket,
                                                {"type": "tool", "name": fc_name, "result": res},
                                            )
                                        fn_responses.append(
                                            types.FunctionResponse(
                                                id=getattr(fc, "id", None),
                                                name=fc_name,
                                                response=res,
                                            )
                                        )
                                        if fc_name == "opt_out_customer" and res.get("ok"):
                                            should_close_opt_out = True
                                    if should_close_opt_out:
                                        return "opt_out"
                                    await live_session.send_tool_response(
                                        function_responses=fn_responses
                                    )

                                if getattr(response, "go_away", None) is not None:
                                    await _send_ws_json_safe(
                                        websocket,
                                        {"type": "status", "status": "go_away"},
                                    )
                                    return "go_away"
                            if not saw_any:
                                return "upstream_closed"

                    async def _until_stop() -> str:
                        await stopped.wait()
                        return "opt_out"

                    await live_session.send_realtime_input(text=build_greeting_cue(conv.language))
                    tasks = {
                        asyncio.create_task(_upstream()),
                        asyncio.create_task(_downstream()),
                        asyncio.create_task(_until_stop()),
                    }
                    try:
                        done, _ = await asyncio.wait(
                            tasks,
                            timeout=settings.VOICE_MAX_CALL_SECONDS,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        # A write that has begun must finish, or its outcome is lost.
                        async with db_lock:
                            for task in tasks:
                                task.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
                        if not done:
                            end_reason = "time_limit"
                        for task in done:
                            exc = task.exception()
                            if exc is None:
                                end_reason = str(task.result() or "completed")
                            elif isinstance(exc, WebSocketDisconnect):
                                end_reason = "client_disconnect"
                            else:
                                raise exc
                    finally:
                        for task in tasks:
                            task.cancel()
                        # The last words may still be unchecked, for example a STOP and a hang-up.
                        if gap_timer is not None:
                            async with db_lock:  # it may be writing an opt-out
                                gap_timer.cancel()
                            await asyncio.gather(gap_timer, return_exceptions=True)
                        if await _check_customer_turn():
                            end_reason = "opt_out"
                        if executor.is_false_claim(spoken):
                            await executor.note_false_claim()
                        # Nobody who hung up, said STOP or used up the time is rung again.
                        await executor.close(
                            dropped=is_customer
                            and end_reason not in ("hangup", "opt_out", "time_limit")
                        )
                    if end_reason in ("opt_out", "time_limit"):
                        await _send_ws_json_safe(
                            websocket, {"type": "status", "status": end_reason}
                        )
            except WebSocketDisconnect:
                end_reason = "client_disconnect"
            except Exception as exc:
                end_reason = f"error:{type(exc).__name__}"
                log_detail, user_message = _format_live_error_detail(
                    exc,
                    api_key=api_key,
                    api_version=voice_api_version,
                )
                logger.error(
                    "voice_live_session_error conv_id=%s awb=%s error_type=%s %s",
                    conv.id,
                    shipment.awb,
                    type(exc).__name__,
                    log_detail,
                )
                await _send_ws_json_safe(
                    websocket,
                    {
                        "type": "error",
                        "code": "voice_session_error",
                        "message": "The call dropped. Please continue in the chat."
                        if is_customer
                        else user_message,
                    },
                )
            finally:
                if genai_client is not None:
                    aio_close = getattr(genai_client.aio, "aclose", None)
                    if callable(aio_close):
                        try:
                            await aio_close()
                        except Exception:
                            pass
                elapsed = time.monotonic() - started_monotonic
                try:
                    if not session.is_active:
                        await session.rollback()
                    await persist_voice_session_end(
                        session,
                        shipment=shipment,
                        conversation=conv,
                        settings=settings,
                        elapsed_seconds=elapsed,
                        transcripts=turns.items,
                        reason=end_reason,
                        ws_manager=ws_manager,
                    )
                except Exception as persist_exc:
                    logger.error(
                        "voice_session_persist_failed conv_id=%s error_type=%s",
                        conv.id,
                        type(persist_exc).__name__,
                    )
                try:
                    await websocket.close(code=1000)
                except Exception:
                    pass
