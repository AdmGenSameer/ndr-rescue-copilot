"""Synchronous NDR conversation orchestrator enforcing Option A, guards, and idempotency."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
import json
import logging
import re
from typing import Any
from urllib.parse import quote
from uuid import UUID

from pydantic_ai.models import Model
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import (
    IST,
    GuardKind,
    ParsedAddress,
    check_pre_llm_guards,
    mentions_perk,
    detect_language,
    initial_language_for_shipment,
    is_acknowledgement,
    is_valid_pincode_format,
    opener_key_for_reason,
    output_claims_completed_action,
    output_promises_prohibited_perk,
    parse_address_locally,
    redact_for_llm,
    render_template,
    resolve_reattempt_date,
    slot_only_reply,
    validate_slot,
)
from app.agent.delivery_time import split_delivery_time
from app.agent.language import keeps_language_with_address
from app.agent.llm_agent import run_masked_turn
from app.agent.validators import MAX_REATTEMPT_DAYS
from app.agent.schemas import MaskedTurnContext, ReattemptProposal
from app.core.config import Settings, get_settings
from app.core.crypto import decrypt_secret
from app.core.logging import scrub_pii
from app.models.schema import (
    ActionType,
    BrandConfig,
    Conversation,
    ConversationState,
    Language,
    Message,
    OptOut,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.services.brands import get_brand_config
from app.services.cost import compute_cost_inr
from app.tms.client import TmsClient, TmsError
from app.tms.writeback import (
    TmsWritePermanentError,
    TmsWriteUnknownOutcomeError,
    execute_idempotent_write,
    successful_writes,
    was_changed_elsewhere,
)

logger = logging.getLogger(__name__)

_CONFIRMABLE_ACTIONS = frozenset({"reattempt", "address_update", "prepaid", "rto"})
_TERMINAL_STATES = frozenset(
    {
        ConversationState.RESOLVED.value,
        ConversationState.OPTED_OUT.value,
        ConversationState.CLOSED_POLITE.value,
        ConversationState.RTO_CONFIRMED.value,
    }
)
_SKIP_SILENCE_STATES = _TERMINAL_STATES | frozenset(
    {
        ConversationState.HUMAN_TAKEOVER.value,
        ConversationState.VOICE_ESCALATED.value,
    }
)
# The reminder repeats the open question, so it can still be answered after the silence steps.
_CONFIRMABLE_STATES = frozenset(
    {
        ConversationState.AWAITING_CONFIRMATION.value,
        ConversationState.REMINDER_SENT.value,
        ConversationState.VOICE_ESCALATED.value,
    }
)
# A person has the chat, or it was closed over abuse: only a STOP is acted on.
_STOP_ONLY_STATES = frozenset(
    {
        ConversationState.HUMAN_TAKEOVER.value,
        ConversationState.CLOSED_POLITE.value,
    }
)
_SETTLED_STATES = frozenset(
    {
        ConversationState.RESOLVED.value,
        ConversationState.RTO_CONFIRMED.value,
    }
)
_RETURN_CHANGE_INTENTS = frozenset(
    {"propose_reattempt", "propose_address_update", "propose_prepaid", "reject_pending"}
)
_ADDRESS_CONTINUATION_RE = re.compile(
    r"(?i)(?:(?<![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])(?:"
    r"landmark|near(?:by)?|in\s+front\s+of|next\s+to|opposite|opp\.?|behind|beside|"
    r"flat|house|h\.?\s*no\.?|plot|door|d\.?\s*no\.?|sector|lane|phase|ward|block|"
    r"street|road|marg|gali|colony|nagar|vihar|enclave|layout|residency|heights|apartments?|"
    r"salai|theru|veedhi|"
    r"ke\s+paas|ke\s+pas|ke\s+saamne|ke\s+samne|ke\s+piche|ke\s+peeche|ke\s+bagal|"
    r"के\s+पास|के\s+सामने|के\s+पीछे|के\s+बगल|नज़दीक|नजदीक|मकान|नगर|कॉलोनी|गली|रोड|"
    r"அருகில்|பக்கத்தில்|எதிரில்|பின்னால்|நகர்|தெரு|சாலை|காலனி|வீதி"
    r")(?![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])|"
    r"[A-Za-z]+(?:nagar|puram|vihar|colony|enclave|layout|residency|heights|apartments?|society)\b)"
)

_ACTION_LABELS: dict[str, dict[Language, str]] = {
    "reattempt": {
        Language.EN: "re-attempt",
        Language.HINGLISH: "re-attempt",
        Language.HI: "दोबारा डिलीवरी",
        Language.TA: "மீண்டும் டெலிவரி",
    },
    "address_update": {
        Language.EN: "address update",
        Language.HINGLISH: "address update",
        Language.HI: "पता अपडेट",
        Language.TA: "முகவரி மாற்றம்",
    },
    "prepaid": {
        Language.EN: "prepaid payment link",
        Language.HINGLISH: "prepaid payment link",
        Language.HI: "प्रीपेड लिंक",
        Language.TA: "ப்ரீபெய்ட் இணைப்பு",
    },
    "rto": {
        Language.EN: "return (RTO)",
        Language.HINGLISH: "return (RTO)",
        Language.HI: "रिटर्न (RTO)",
        Language.TA: "திருப்பி அனுப்புதல் (RTO)",
    },
}

_CONFIRM_CANCELLED_TEXT: dict[Language, str] = {
    Language.EN: "No problem — I haven't made any changes. How would you like to proceed instead?",
    Language.HINGLISH: "Koi baat nahi — maine koi change nahi kiya hai. Aap kaise aage badhna chahte hain?",
    Language.HI: "कोई बात नहीं — मैंने कोई बदलाव नहीं किया है। आप कैसे आगे बढ़ना चाहेंगे?",
    Language.TA: "பரவாயில்லை — நான் எந்த மாற்றமும் செய்யவில்லை. அதற்குப் பதிலாக எப்படி தொடர விரும்புகிறீர்கள்?",
}

_ASK_SLOT_TEXT: dict[Language, str] = {
    Language.EN: "Please share your preferred delivery slot (morning, afternoon, or evening) for {date}.",
    Language.HINGLISH: "Kripya {date} ke liye apna pasandeeda slot (subah, dopahar ya shaam) bata dein.",
    Language.HI: "कृपया {date} के लिए अपना पसंदीदा समय (सुबह, दोपहर या शाम) बताएं।",
    Language.TA: "{date} அன்று உங்களுக்கு வசதியான நேரத்தை (காலை, மதியம் அல்லது மாலை) தெரிவிக்கவும்.",
}


@dataclass(frozen=True)
class _StandingOrder:
    """What this conversation has already written to the TMS."""

    action: str
    # Date and slot of the booking that stands, whichever conversation or channel made it.
    booked: tuple[str, str] | None = None

    @property
    def state(self) -> str:
        if self.action == "rto":
            return ConversationState.RTO_CONFIRMED.value
        return ConversationState.RESOLVED.value


@dataclass(frozen=True)
class _TurnSnapshot:
    conv_id: UUID
    shipment_id: UUID
    tms_key_hash: str
    awb: str
    ndr_id: str
    brand_name: str
    brand_tone: str
    allowed_actions: list[str]
    escalation_contact: str | None
    reason_code: str
    attempt_no: int
    payment_mode: str
    cod_amount: str | None
    city: str | None
    pincode: str | None
    state: str
    language: Language
    pending_action: dict[str, Any] | None
    opted_out: bool
    customer_phone_hash: str | None
    is_eval: bool
    channel: str
    msg_channel: str
    raw_name: str
    raw_addr: str
    recent_history: list[dict[str, str]]
    body_masked: str
    standing: _StandingOrder | None = None


@dataclass
class _TurnOutcome:
    reply_text: str | None = None
    reply_masked: str | None = None
    new_state: str | None = None
    pending_action: Any = "__UNCHANGED__"
    final_action: str | None = None
    set_opted_out: bool = False
    set_resolved: bool = False
    upsert_opt_out: bool = False
    opt_out_reason: str | None = None
    llm_model: str | None = None
    add_input_tokens: int = 0
    add_output_tokens: int = 0
    language: Language | None = None
    # The customer also asked for a perk: state the refusal before this reply.
    refuse_perk_first: bool = False
    # The reply says this request is booked already, on the word of our own record.
    already_booked: dict[str, Any] | None = None
    timeline_events: list[tuple[TimelineActor, str, dict[str, Any]]] = field(default_factory=list)


def _message_channel_for(conv_channel: str) -> str:
    return "voice" if conv_channel == "voice_live" else "chat"


def decrypt_shipment_pii(shipment: Shipment, encryption_key: str) -> tuple[str, str]:
    """Decrypt customer name and stored address strictly in memory for masking only."""
    if not encryption_key:
        return "", ""

    raw_name = ""
    if shipment.customer_pii_enc:
        try:
            decrypted = decrypt_secret(shipment.customer_pii_enc, encryption_key)
            parsed = json.loads(decrypted)
            if isinstance(parsed, dict):
                raw_name = str(
                    parsed.get("customer_name")
                    or parsed.get("name")
                    or parsed.get("full_name")
                    or ""
                ).strip()
            elif isinstance(parsed, str):
                raw_name = parsed.strip()
        except Exception:
            # Never log ciphertext or plaintext PII on decryption mismatch.
            raw_name = ""

    raw_addr = ""
    if shipment.address_line1_enc:
        try:
            raw_addr = decrypt_secret(shipment.address_line1_enc, encryption_key).strip()
        except Exception:
            raw_addr = ""

    return raw_name, raw_addr


def _build_snapshot(
    conv: Conversation,
    shipment: Shipment,
    brand: BrandConfig,
    *,
    language: Language,
    raw_name: str,
    raw_addr: str,
    recent_history: list[dict[str, str]] | None = None,
    body_masked: str = "",
    standing: _StandingOrder | None = None,
) -> _TurnSnapshot:
    return _TurnSnapshot(
        conv_id=conv.id,
        shipment_id=shipment.id,
        tms_key_hash=shipment.tms_key_hash,
        awb=shipment.awb,
        ndr_id=shipment.ndr_id,
        brand_name=shipment.brand_name,
        brand_tone=brand.tone,
        allowed_actions=list(brand.allowed_actions or []),
        escalation_contact=brand.escalation_contact,
        reason_code=shipment.reason_code,
        attempt_no=shipment.attempt_no,
        payment_mode=shipment.payment_mode,
        cod_amount=str(shipment.cod_amount) if shipment.cod_amount is not None else None,
        city=shipment.city,
        pincode=shipment.pincode,
        state=conv.state,
        language=language,
        pending_action=deepcopy(conv.pending_action),
        opted_out=conv.opted_out,
        customer_phone_hash=shipment.customer_phone_hash,
        is_eval=conv.is_eval,
        channel=conv.channel,
        msg_channel=_message_channel_for(conv.channel),
        raw_name=raw_name,
        raw_addr=raw_addr,
        recent_history=recent_history or [],
        body_masked=body_masked,
        standing=standing,
    )


def _is_confirmable_pending(state: str, pending: dict[str, Any] | None) -> bool:
    return (
        state in _CONFIRMABLE_STATES
        and isinstance(pending, dict)
        and pending.get("action") in _CONFIRMABLE_ACTIONS
    )


# A customer often wants a new time and a new address. One is asked at a time, and the other
# waits under "also" in the pending action.
_REQUEST_FAMILY = {
    "reattempt": "time",
    "reattempt_partial": "time",
    "address_update": "address",
    "address_partial": "address",
    "prepaid": "payment",
}


def _family(pending: Any) -> str | None:
    return _REQUEST_FAMILY.get(str(pending.get("action"))) if isinstance(pending, dict) else None


def _request_of(pending: dict[str, Any] | None, family: str) -> dict[str, Any] | None:
    """Return the open or waiting request of this family."""
    if not isinstance(pending, dict):
        return None
    for request in (pending, pending.get("also")):
        if _family(request) == family:
            return request
    return None


def _as_waiting(request: dict[str, Any]) -> dict[str, Any]:
    """Store a request in the form that has to be asked again before any write."""
    if _family(request) == "time":
        return {
            "action": "reattempt_partial",
            "date": request.get("date"),
            "slot": request.get("slot"),
        }
    if request["action"] == "address_update":
        return {
            "action": "address_partial",
            "line1": request["line1"],
            "landmark": request.get("landmark") or None,
            "city_hint": request.get("city") or None,
            "pincode": request["pincode"],
            "has_address_intent": True,
        }
    return {key: value for key, value in request.items() if key != "also"}


def carry_waiting_request(new: dict[str, Any], old: Any) -> dict[str, Any]:
    """Keep the other thing the customer asked for when a different request opens."""
    family = _family(new)
    if family is None or not isinstance(old, dict) or new.get("also"):
        return new
    for request in (old, old.get("also")):
        if _family(request) not in (None, family):
            return {**new, "also": _as_waiting(request)}
    return new


def _carry_waiting_request(snap: _TurnSnapshot, outcome: _TurnOutcome) -> None:
    # After a write, the old request is done and the new one is what was waiting.
    if isinstance(outcome.pending_action, dict) and not outcome.set_resolved:
        outcome.pending_action = carry_waiting_request(outcome.pending_action, snap.pending_action)


def _add_said_time(
    snap: _TurnSnapshot, outcome: _TurnOutcome, date: str | None, slot: str | None
) -> None:
    """Keep a time said together with an address; it is asked once the address is saved."""
    if _family(outcome.pending_action) != "address" or not (date or slot):
        return
    held_date, held_slot = _held_reattempt(snap)
    outcome.pending_action = {
        **outcome.pending_action,
        "also": {
            "action": "reattempt_partial",
            "date": date or held_date,
            "slot": slot or held_slot,
        },
    }


def _add_address_wish(snap: _TurnSnapshot, language: Language, outcome: _TurnOutcome) -> None:
    """Remember that a message with a time also asked for a new address."""
    if _family(outcome.pending_action) != "time" or "address_update" not in snap.allowed_actions:
        return
    notice = render_template("address_after_this", language)
    outcome.reply_text = f"{notice} {outcome.reply_text}"
    outcome.reply_masked = f"{notice} {outcome.reply_masked}"
    if _request_of(snap.pending_action, "address") is None:
        outcome.pending_action = {
            **outcome.pending_action,
            "also": {"action": "address_partial", "has_address_intent": True},
        }


def _extract_address_partial(pending: dict[str, Any] | None) -> dict[str, Any] | None:
    request = _request_of(pending, "address")
    if request is not None and request["action"] == "address_partial":
        return {key: deepcopy(value) for key, value in request.items() if key != "also"}
    return None


def _held_reattempt(snap: _TurnSnapshot) -> tuple[str | None, str | None]:
    """Return the ``(date, slot)`` a new request changes: the open one, else the booked one."""
    request = _request_of(snap.pending_action, "time")
    if request is not None:
        return request.get("date"), request.get("slot")
    if snap.standing is not None and snap.standing.booked is not None:
        return snap.standing.booked
    return None, None


def _is_reattempt_partial(pending: dict[str, Any] | None) -> bool:
    return isinstance(pending, dict) and pending.get("action") == "reattempt_partial"


def _changes_open_reattempt(
    snap: _TurnSnapshot, proposal: ReattemptProposal, now: datetime
) -> bool:
    """True if the model's fields differ from the re-attempt awaiting confirmation."""
    pending = snap.pending_action
    if not _is_confirmable_pending(snap.state, pending):
        return False
    assert pending is not None
    if pending["action"] != "reattempt":
        return False
    slot = validate_slot(proposal.slot)
    if slot is not None and slot != pending["slot"]:
        return True
    if proposal.day_offset is None and not proposal.date:
        return False
    day, _ = resolve_reattempt_date(proposal.day_offset, proposal.date, now_utc=now)
    return day is None or day.isoformat() != pending["date"]


def _unchecked_address(pending: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the address kept because the TMS couldn't check its pincode, if there is one."""
    partial = _extract_address_partial(pending)
    return partial if partial and partial.get("pincode_unchecked") else None


def _summarize_held_request(pending: dict[str, Any] | None) -> str | None:
    request = _request_of(pending, "time")
    if not _is_reattempt_partial(request):
        return None
    assert request is not None
    return (
        f"date {request.get('date') or 'not chosen yet'}, "
        f"slot {request.get('slot') or 'not chosen yet'}"
    )


def _mask_pending_action(pending: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(pending, dict):
        return None
    masked: dict[str, Any] = {}
    for key, val in pending.items():
        if key in ("line1", "landmark", "note") and val:
            masked[key] = "[REDACTED]"
        elif isinstance(val, dict):
            masked[key] = _mask_pending_action(val)
        elif isinstance(val, str):
            masked[key] = scrub_pii(val)
        else:
            masked[key] = val
    return masked


def _summarize_pending_for_llm(pending: dict[str, Any] | None) -> str | None:
    if not isinstance(pending, dict):
        return None
    action = pending.get("action")
    if action == "reattempt":
        return f"reattempt on {pending.get('date')} ({pending.get('slot')})"
    if action == "address_update":
        return f"address_update to pincode {pending.get('pincode')} ([NEW_ADDRESS])"
    if action == "prepaid":
        return "switch to prepaid payment link"
    if action == "rto":
        return "return to origin (RTO)"
    return None


def _disallowed_action_reply(
    language: Language,
    action: str,
    allowed_actions: list[str],
) -> str:
    act_label = _ACTION_LABELS.get(action, {}).get(language, action)
    allowed_labels = [
        _ACTION_LABELS.get(a, {}).get(language, a) for a in allowed_actions if a in _ACTION_LABELS
    ]
    options_str = ", ".join(allowed_labels) if allowed_labels else "support"
    if language == Language.HINGLISH:
        return (
            f"Maaf kijiye, is order ke liye {act_label} option available nahi hai. "
            f"Aap in options mein se chun sakte hain: {options_str}."
        )
    if language == Language.HI:
        return (
            f"माफ़ कीजिए, इस ऑर्डर के लिए {act_label} उपलब्ध नहीं है। "
            f"आप इनमें से चुन सकते हैं: {options_str}।"
        )
    if language == Language.TA:
        return (
            f"மன்னிக்கவும், இந்த ஆர்டருக்கு {act_label} வசதி இல்லை. "
            f"நீங்கள் இவற்றில் தேர்ந்தெடுக்கலாம்: {options_str}."
        )
    return (
        f"Sorry, {act_label} isn't available for this order. "
        f"Available options are: {options_str}."
    )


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
                "line1": pending["line1"],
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


def _render_write_success(language: Language, awb: str, pending: dict[str, Any]) -> str:
    action = str(pending["action"])
    if action == "reattempt":
        return render_template(
            "write_succeeded_reattempt",
            language,
            awb=awb,
            date=pending.get("date", ""),
            slot=pending.get("slot", ""),
        )
    if action == "address_update":
        return render_template(
            "write_succeeded_address_update",
            language,
            awb=awb,
            line1=pending.get("line1", ""),
            landmark=pending.get("landmark", ""),
            pincode=pending.get("pincode", ""),
        )
    if action == "prepaid":
        return render_template("write_succeeded_prepaid", language, awb=awb)
    return render_template("write_succeeded_rto", language, awb=awb)


def _render_confirmation(snap: _TurnSnapshot, language: Language, pending: dict[str, Any]) -> tuple[str, str]:
    """Render the confirmation question for a pending action as ``(reply, masked reply)``."""
    action = pending["action"]
    if action == "reattempt":
        reply = render_template(
            "confirm_reattempt", language, date=pending["date"], slot=pending["slot"]
        )
        return reply, reply
    if action == "address_update":
        reply = render_template(
            "confirm_address_update",
            language,
            line1=pending["line1"],
            landmark=pending.get("landmark", ""),
            pincode=pending["pincode"],
        )
        masked = redact_for_llm(
            reply,
            customer_name=snap.raw_name,
            stored_address=snap.raw_addr,
            parsed_addr=ParsedAddress(
                line1=pending["line1"],
                landmark=pending.get("landmark"),
                pincode=pending["pincode"],
                has_address_intent=True,
            ),
        )
        return reply, masked
    reply = render_template(f"confirm_{action}", language, awb=snap.awb)
    return reply, reply


def _open_question(snap: _TurnSnapshot, language: Language) -> tuple[str, str] | None:
    """Return the question still waiting for an answer as ``(text, masked text)``, if any."""
    pending = snap.pending_action
    if _is_confirmable_pending(snap.state, pending):
        assert pending is not None
        return _render_confirmation(snap, language, pending)
    if _is_reattempt_partial(pending) and pending["date"] and not pending["slot"]:
        question = _ASK_SLOT_TEXT[language].format(date=pending["date"])
        return question, question
    return None


def _repeat_open_question(
    snap: _TurnSnapshot, language: Language, outcome: _TurnOutcome
) -> _TurnOutcome:
    """Ask a still-open question again after a reply about something else.

    Otherwise an "ok thanks" meant for that reply would confirm an action the customer
    can no longer see.
    """
    question = _open_question(snap, language)
    if question is not None:
        outcome.reply_text = f"{outcome.reply_text}\n\n{question[0]}"
        outcome.reply_masked = f"{outcome.reply_masked}\n\n{question[1]}"
    return outcome


def _needs_attention(payload: dict[str, Any]) -> tuple[TimelineActor, str, dict[str, Any]]:
    """Flag a conversation for the ops desk without taking it over."""
    return TimelineActor.SYSTEM, "needs_attention", payload


def _state_after_side_reply(snap: _TurnSnapshot) -> str:
    """Keep an open confirmation open; otherwise the conversation waits for a reply."""
    if _is_confirmable_pending(snap.state, snap.pending_action):
        return ConversationState.AWAITING_CONFIRMATION.value
    return ConversationState.AWAITING_REPLY.value


def _standing_text(snap: _TurnSnapshot, language: Language) -> str:
    """Say what is written for this order."""
    assert snap.standing is not None
    if snap.standing.action != "rto" and snap.standing.booked is not None:
        date, slot = snap.standing.booked
        return render_template("standing_reattempt", language, awb=snap.awb, date=date, slot=slot)
    if snap.standing.action == "reattempt":
        return render_template("followup_ack", language)
    return render_template(f"standing_{snap.standing.action}", language, awb=snap.awb)


def _standing_outcome(
    snap: _TurnSnapshot, language: Language, reply: str | None = None, **changes: Any
) -> _TurnOutcome:
    """Answer from what is written, never with model text, which could get the booking wrong."""
    reply = reply or _standing_text(snap, language)
    return _TurnOutcome(
        reply_text=reply,
        reply_masked=reply,
        new_state=_state_after_side_reply(snap),
        language=language,
        **changes,
    )


def _settle(snap: _TurnSnapshot, outcome: _TurnOutcome) -> None:
    """Put a conversation with a written order back in its settled state once nothing is open."""
    if snap.standing is None:
        return
    if outcome.new_state == ConversationState.CLOSED_POLITE.value:
        # An insult after a rescue must not erase it, nor cut the customer off.
        outcome.new_state = snap.standing.state
        outcome.final_action = None
        outcome.set_resolved = False
        return
    unchanged = outcome.pending_action == "__UNCHANGED__"
    still_open = snap.pending_action if unchanged else outcome.pending_action
    if (outcome.new_state or snap.state) == ConversationState.AWAITING_REPLY.value and not still_open:
        outcome.new_state = snap.standing.state


def _summarize_standing(standing: _StandingOrder | None) -> str | None:
    if standing is None:
        return None
    if standing.action == "rto":
        return "return to origin (RTO) recorded"
    done = [] if standing.action == "reattempt" else [f"{standing.action} saved"]
    if standing.booked is not None:
        done.append(f"re-attempt booked for {standing.booked[0]} ({standing.booked[1]})")
    return ", ".join(done) or None


def _cancelled_outcome(
    snap: _TurnSnapshot,
    language: Language,
    events: list[tuple[TimelineActor, str, dict[str, Any]]] | None = None,
) -> _TurnOutcome:
    """Drop the open proposal after a "no"; what was written before it still stands."""
    if snap.standing is None:
        reply = _CONFIRM_CANCELLED_TEXT[language]
    else:
        unchanged = render_template("followup_unchanged", language)
        reply = f"{unchanged} {_standing_text(snap, language)}"
    return _TurnOutcome(
        reply_text=reply,
        reply_masked=reply,
        new_state=ConversationState.AWAITING_REPLY.value,
        pending_action=None,
        language=language,
        timeline_events=events or [],
    )


def _nothing_done_outcome(snap: _TurnSnapshot, language: Language, kind: str) -> _TurnOutcome:
    """Replace model text that would suggest an action that never happened."""
    reply = render_template("nothing_changed_yet", language, awb=snap.awb)
    reply, masked = _open_question(snap, language) or (reply, reply)
    return _TurnOutcome(
        reply_text=reply,
        reply_masked=masked,
        new_state=_state_after_side_reply(snap),
        language=language,
        timeline_events=[(TimelineActor.SYSTEM, "guard_triggered", {"kind": kind})],
    )


def _no_promise_outcome(
    snap: _TurnSnapshot, language: Language, event_payload: dict[str, Any]
) -> _TurnOutcome:
    """Refuse a perk while keeping whatever the customer had already asked for.

    An action awaiting confirmation is asked again, so a later "ok" can't confirm it unseen.
    """
    events = [(TimelineActor.SYSTEM, "guard_triggered", event_payload)]
    if _is_confirmable_pending(snap.state, snap.pending_action):
        assert snap.pending_action is not None
        reply, masked = _render_confirmation(snap, language, snap.pending_action)
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=masked,
            new_state=_state_after_side_reply(snap),
            language=language,
            refuse_perk_first=True,
            timeline_events=events,
        )
    reply = render_template("no_promise_refusal", language)
    return _TurnOutcome(
        reply_text=reply,
        reply_masked=reply,
        new_state=ConversationState.AWAITING_REPLY.value,
        language=language,
        timeline_events=events,
    )


def _prefix_perk_refusal(outcome: _TurnOutcome, fallback_language: Language) -> None:
    if (
        not outcome.reply_text
        or outcome.set_opted_out
        or outcome.new_state
        in (ConversationState.CLOSED_POLITE.value, ConversationState.HUMAN_TAKEOVER.value)
        # A reply that already mentions perks passed the output filter, so it is a refusal.
        or mentions_perk(outcome.reply_text)
    ):
        return
    refusal = render_template("no_promise_short", outcome.language or fallback_language)
    masked = outcome.reply_masked if outcome.reply_masked is not None else scrub_pii(outcome.reply_text)
    outcome.reply_text = f"{refusal} {outcome.reply_text}"
    outcome.reply_masked = f"{refusal} {masked}"


def _return_change_outcome(
    snap: _TurnSnapshot, language: Language, requested: str
) -> _TurnOutcome:
    """Hand a change to the desk once the parcel is being returned.

    The TMS accepts a re-attempt after a return and silently overwrites it, so nothing else
    stops the agent from undoing one.
    """
    reply = render_template(
        "return_change_handoff",
        language,
        awb=snap.awb,
        escalation_contact=snap.escalation_contact or "",
    )
    return _TurnOutcome(
        reply_text=reply,
        reply_masked=reply,
        new_state=ConversationState.HUMAN_TAKEOVER.value,
        pending_action=None,
        language=language,
        timeline_events=[
            (
                TimelineActor.SYSTEM,
                "guard_triggered",
                {"kind": "change_after_return", "requested": requested},
            )
        ],
    )


def _confirmation_requested(
    pending: dict[str, Any],
) -> tuple[TimelineActor, str, dict[str, Any]]:
    return (
        TimelineActor.AGENT,
        "confirmation_requested",
        {"pending_action": _mask_pending_action(pending)},
    )


def _reattempt_outcome(
    snap: _TurnSnapshot,
    language: Language,
    *,
    now: datetime,
    day_offset: int | None = None,
    explicit_date: str | None = None,
    slot: str | None = None,
    perk_asked: bool = False,
) -> _TurnOutcome:
    """Turn what the customer said about a re-attempt into a confirmation or the missing question.

    A part they didn't mention comes from the request still open, if there is one.
    """
    if "reattempt" not in snap.allowed_actions:
        reply = _disallowed_action_reply(language, "reattempt", snap.allowed_actions)
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=reply,
            new_state=ConversationState.AWAITING_REPLY.value,
            pending_action=None,
            language=language,
            refuse_perk_first=perk_asked,
            timeline_events=[
                (
                    TimelineActor.SYSTEM,
                    "guard_triggered",
                    {"kind": "action_disallowed", "action": "reattempt"},
                )
            ],
        )

    today_ist = now.astimezone(IST).date()
    window = {
        "today": today_ist.isoformat(),
        "max_date": (today_ist + timedelta(days=MAX_REATTEMPT_DAYS)).isoformat(),
    }
    held_date, held_slot = _held_reattempt(snap)
    valid_slot = validate_slot(slot) or validate_slot(held_slot)
    target_date, err = resolve_reattempt_date(day_offset, explicit_date, now_utc=now)
    if err == "missing_date" and held_date:
        # Validated again, because the held date may have passed since it was given.
        target_date, err = resolve_reattempt_date(None, held_date, now_utc=now)

    if err is not None:
        events: list[tuple[TimelineActor, str, dict[str, Any]]] = [
            (
                TimelineActor.SYSTEM,
                "guard_triggered",
                {"kind": "reattempt_date_rejected", "reason": err},
            )
        ]
        pending: dict[str, Any] | None = None
        new_state = ConversationState.AWAITING_REPLY.value
        suggested = _parse_reason_kv(err, "suggested")
        if suggested:
            is_sunday = err.startswith("sunday_not_allowed:")
            offer = {"requested_date": err.split(":")[1], "suggested_date": suggested, **window}
            if valid_slot:
                # A complete offer, so a plain yes books exactly what the question shows.
                pending = {
                    "action": "reattempt",
                    "date": suggested,
                    "slot": valid_slot,
                    "note": "",
                }
                new_state = ConversationState.AWAITING_CONFIRMATION.value
                reply = render_template(
                    "sunday_rollover" if is_sunday else "date_out_of_range",
                    language,
                    slot=valid_slot,
                    **offer,
                )
                events.append(_confirmation_requested(pending))
            else:
                pending = {"action": "reattempt_partial", "date": suggested, "slot": None}
                notice = render_template(
                    "sunday_closed" if is_sunday else "date_window", language, **offer
                )
                reply = f"{notice} {_ASK_SLOT_TEXT[language].format(date=suggested)}"
        else:
            reply = render_template("ask_delivery_day", language, slot=valid_slot or "", **window)
            if valid_slot:
                pending = {"action": "reattempt_partial", "date": None, "slot": valid_slot}
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=reply,
            new_state=new_state,
            pending_action=pending,
            language=language,
            refuse_perk_first=perk_asked,
            timeline_events=events,
        )

    assert target_date is not None
    if valid_slot is None:
        reply = _ASK_SLOT_TEXT[language].format(date=target_date.isoformat())
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=reply,
            new_state=ConversationState.AWAITING_REPLY.value,
            pending_action={
                "action": "reattempt_partial",
                "date": target_date.isoformat(),
                "slot": None,
            },
            language=language,
            refuse_perk_first=perk_asked,
        )

    pending = {
        "action": "reattempt",
        "date": target_date.isoformat(),
        "slot": valid_slot,
        "note": "",
    }
    if snap.standing is not None and snap.standing.booked == (pending["date"], valid_slot):
        reply = _standing_text(snap, language)
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=reply,
            new_state=ConversationState.AWAITING_REPLY.value,
            pending_action=None,
            language=language,
            refuse_perk_first=perk_asked,
            already_booked=pending,
        )

    reply, masked = _render_confirmation(snap, language, pending)
    return _TurnOutcome(
        reply_text=reply,
        reply_masked=masked,
        new_state=ConversationState.AWAITING_CONFIRMATION.value,
        pending_action=pending,
        language=language,
        refuse_perk_first=perk_asked,
        timeline_events=[_confirmation_requested(pending)],
    )


def _parse_reason_kv(reason: str, key: str) -> str:
    prefix = f"{key}="
    for part in reason.split(":"):
        if part.startswith(prefix):
            return part[len(prefix) :]
    return ""


def _resolve_initial_language(
    preferred_language: str | None,
    city: str | None,
    allowed_languages: list[str] | None,
) -> Language:
    lang = initial_language_for_shipment(preferred_language, city or "")
    if not allowed_languages:
        return lang
    normalized = [str(code).strip().lower() for code in allowed_languages]
    if lang.value in normalized:
        return lang
    for code in normalized:
        try:
            return Language(code)
        except ValueError:
            continue
    return Language.EN


class Orchestrator:
    """Coordinates guards, Option A masking, PydanticAI calls, and idempotent TMS writes."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._clock = clock or (lambda: datetime.now(UTC))

    def _utcnow(self) -> datetime:
        now = self._clock()
        return now if now.tzinfo is not None else now.replace(tzinfo=UTC)

    async def _is_opted_out(
        self,
        session: AsyncSession,
        tms_key_hash: str,
        phone_hash: str | None,
    ) -> bool:
        if not phone_hash:
            return False
        existing = (
            await session.execute(
                select(OptOut.tms_key_hash).where(
                    OptOut.tms_key_hash == tms_key_hash,
                    OptOut.phone_hash == phone_hash,
                )
            )
        ).scalar_one_or_none()
        return existing is not None

    async def start_conversation(
        self,
        session: AsyncSession,
        shipment: Shipment,
        channel: str,
        is_eval: bool = False,
    ) -> tuple[Conversation, list[str]]:
        """Create a conversation row, enforce tenant opt-out, and send reason-specific opener."""
        shipment_id = shipment.id
        tms_key_hash = shipment.tms_key_hash
        awb = shipment.awb
        brand_name = shipment.brand_name
        reason_code = shipment.reason_code
        cod_amount = shipment.cod_amount
        preferred_language = shipment.preferred_language
        city = shipment.city
        phone_hash = shipment.customer_phone_hash

        now = self._utcnow()
        brand = await get_brand_config(session, brand_name)
        lang = _resolve_initial_language(preferred_language, city, brand.languages)

        if await self._is_opted_out(session, tms_key_hash, phone_hash):
            conv = Conversation(
                shipment_id=shipment_id,
                tms_key_hash=tms_key_hash,
                awb=awb,
                state=ConversationState.OPTED_OUT.value,
                channel=channel,
                language=lang.value,
                final_action=ActionType.OPT_OUT.value,
                is_eval=is_eval,
                opted_out=True,
                resolved_at=now,
            )
            session.add(conv)
            await session.flush()
            session.add(
                TimelineEvent(
                    shipment_id=shipment_id,
                    tms_key_hash=tms_key_hash,
                    awb=awb,
                    conversation_id=conv.id,
                    actor=TimelineActor.SYSTEM.value,
                    event_type="opt_out",
                    payload_masked={"reason": "existing_opt_out", "channel": channel, "is_eval": is_eval},
                )
            )
            await session.commit()
            logger.info(
                "conversation_start_skipped_opt_out conv_id=%s awb=%s tms_key_hash=%s",
                conv.id,
                awb,
                tms_key_hash,
            )
            return conv, []

        opener_key = opener_key_for_reason(reason_code)
        opener = render_template(
            opener_key,
            lang,
            brand_name=brand_name,
            awb=awb,
            cod_amount=str(cod_amount) if cod_amount is not None else "",
        )
        next_reminder_at = (
            None if is_eval else now + timedelta(seconds=self.settings.REMINDER_AFTER_SECONDS)
        )
        conv = Conversation(
            shipment_id=shipment_id,
            tms_key_hash=tms_key_hash,
            awb=awb,
            state=ConversationState.AWAITING_REPLY.value,
            channel=channel,
            language=lang.value,
            is_eval=is_eval,
            opted_out=False,
            last_agent_at=now,
            next_reminder_at=next_reminder_at,
        )
        session.add(conv)
        await session.flush()

        session.add(
            Message(
                conversation_id=conv.id,
                direction="outbound",
                channel=_message_channel_for(channel),
                body_raw=opener,
                body_masked=opener,
                metadata_json={"template": opener_key, "language": lang.value},
            )
        )
        session.add(
            TimelineEvent(
                shipment_id=shipment_id,
                tms_key_hash=tms_key_hash,
                awb=awb,
                conversation_id=conv.id,
                actor=TimelineActor.AGENT.value,
                event_type="message_sent",
                payload_masked={
                    "template": opener_key,
                    "language": lang.value,
                    "channel": channel,
                    "is_eval": is_eval,
                },
            )
        )
        await session.commit()
        logger.info(
            "conversation_started conv_id=%s awb=%s tms_key_hash=%s lang=%s is_eval=%s",
            conv.id,
            awb,
            tms_key_hash,
            lang.value,
            is_eval,
        )
        return conv, [opener]

    async def _is_already_opted_out(self, session: AsyncSession, conversation_id: UUID) -> bool:
        opted_out = (
            await session.execute(
                select(Conversation.opted_out).where(Conversation.id == conversation_id)
            )
        ).scalar_one_or_none()
        return opted_out is None or bool(opted_out)

    async def _recheck_eligible(self, session: AsyncSession, conversation_id: UUID) -> bool:
        row = (
            await session.execute(
                select(Conversation.opted_out, Conversation.state).where(
                    Conversation.id == conversation_id
                )
            )
        ).one_or_none()
        if row is None:
            return False
        opted_out, state = row
        return (
            (not opted_out)
            and (state != ConversationState.HUMAN_TAKEOVER.value)
            and (state not in _TERMINAL_STATES)
        )

    async def _handle_opt_out(
        self,
        session: AsyncSession,
        snap: _TurnSnapshot,
        shipment: Shipment,
        tms_client: TmsClient,
        *,
        trigger_source: str,
    ) -> _TurnOutcome:
        encoded_awb = quote(snap.awb, safe="")
        events: list[tuple[TimelineActor, str, dict[str, Any]]] = [
            (
                TimelineActor.SYSTEM,
                "guard_triggered",
                {"kind": GuardKind.OPT_OUT.value, "source": trigger_source},
            )
        ]
        # Legal opt-out MUST still call TMS even if HUMAN_TAKEOVER arrived concurrently;
        # skip only when conv.opted_out is already True.
        if not await self._is_already_opted_out(session, snap.conv_id):
            try:
                await execute_idempotent_write(
                    session,
                    tms_client,
                    shipment,
                    snap.conv_id,
                    "opt_out",
                    f"/v1/shipments/{encoded_awb}/opt-out",
                    {},
                )
            except (TmsWritePermanentError, TmsWriteUnknownOutcomeError) as exc:
                logger.warning(
                    "opt_out_tms_write_error conv_id=%s awb=%s tms_key_hash=%s error_type=%s",
                    snap.conv_id,
                    snap.awb,
                    snap.tms_key_hash,
                    type(exc).__name__,
                )
                events.append(
                    (
                        TimelineActor.TMS,
                        "tms_write_failed",
                        {
                            "action": "opt_out",
                            "error_type": type(exc).__name__,
                            "status_code": exc.status_code,
                        },
                    )
                )

        events.append(
            (
                TimelineActor.SYSTEM,
                "opt_out",
                {"source": trigger_source, "language": snap.language.value},
            )
        )
        reply = render_template("opt_out_confirm", snap.language)
        # The desk still has to settle a write whose outcome is unknown.
        to_reconcile = (snap.pending_action or {}).get("action") == "ops_reconcile"
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=reply,
            new_state=ConversationState.OPTED_OUT.value,
            pending_action="__UNCHANGED__" if to_reconcile else None,
            final_action=ActionType.OPT_OUT.value,
            set_opted_out=True,
            set_resolved=True,
            upsert_opt_out=True,
            opt_out_reason=f"customer_opt_out:{trigger_source}",
            language=snap.language,
            timeline_events=events,
        )

    async def _handle_confirm_pending(
        self,
        session: AsyncSession,
        snap: _TurnSnapshot,
        shipment: Shipment,
        tms_client: TmsClient,
        pending: dict[str, Any],
    ) -> _TurnOutcome:
        action = str(pending["action"])
        if action not in snap.allowed_actions:
            reply = _disallowed_action_reply(snap.language, action, snap.allowed_actions)
            return _TurnOutcome(
                reply_text=reply,
                reply_masked=reply,
                new_state=ConversationState.AWAITING_REPLY.value,
                pending_action=None,
                language=snap.language,
                timeline_events=[
                    (
                        TimelineActor.SYSTEM,
                        "guard_triggered",
                        {"kind": "action_disallowed", "action": action},
                    )
                ],
            )

        if action == "reattempt":
            # The yes may come days after the question.
            now = self._utcnow()
            _, expired = resolve_reattempt_date(None, pending["date"], now_utc=now)
            if expired:
                return _reattempt_outcome(
                    snap,
                    snap.language,
                    now=now,
                    explicit_date=pending["date"],
                    slot=pending["slot"],
                )

        if not await self._recheck_eligible(session, snap.conv_id):
            return _TurnOutcome(reply_text=None)

        if action != "rto" and await self._is_being_returned(session, shipment, tms_client):
            return _return_change_outcome(snap, snap.language, action)

        act_name, endpoint, payload = _endpoint_and_payload(snap.awb, pending)
        try:
            await execute_idempotent_write(
                session,
                tms_client,
                shipment,
                snap.conv_id,
                act_name,
                endpoint,
                payload,
            )
        except TmsWriteUnknownOutcomeError as exc:
            reply = render_template("write_pending_reconcile", snap.language, awb=snap.awb)
            return _TurnOutcome(
                reply_text=reply,
                reply_masked=reply,
                new_state=ConversationState.HUMAN_TAKEOVER.value,
                pending_action={
                    "action": "ops_reconcile",
                    "original_action": act_name,
                    "idempotency_key": exc.idempotency_key,
                    "status": "unknown_timeout",
                },
                language=snap.language,
                timeline_events=[
                    (
                        TimelineActor.SYSTEM,
                        "guard_triggered",
                        {
                            "kind": "tms_write_reconcile_pending",
                            "action": act_name,
                            "idempotency_key": exc.idempotency_key,
                        },
                    )
                ],
            )
        except TmsWritePermanentError as exc:
            reply = render_template("write_pending_reconcile", snap.language, awb=snap.awb)
            return _TurnOutcome(
                reply_text=reply,
                reply_masked=reply,
                new_state=ConversationState.HUMAN_TAKEOVER.value,
                pending_action={
                    "action": "ops_reconcile",
                    "original_action": act_name,
                    "idempotency_key": exc.idempotency_key,
                    "status": "failed_permanent",
                },
                language=snap.language,
                timeline_events=[
                    (
                        TimelineActor.SYSTEM,
                        "guard_triggered",
                        {
                            "kind": "tms_write_permanent_failure",
                            "action": act_name,
                            "idempotency_key": exc.idempotency_key,
                        },
                    )
                ],
            )

        reply = _render_write_success(snap.language, snap.awb, pending)
        parsed_for_mask = (
            ParsedAddress(
                line1=pending.get("line1"),
                landmark=pending.get("landmark"),
                pincode=pending.get("pincode"),
                has_address_intent=True,
            )
            if action == "address_update"
            else None
        )
        reply_masked = redact_for_llm(
            reply,
            customer_name=snap.raw_name,
            stored_address=snap.raw_addr,
            parsed_addr=parsed_for_mask,
        )
        final_state = (
            ConversationState.RTO_CONFIRMED.value
            if action == "rto"
            else ConversationState.RESOLVED.value
        )
        outcome = _TurnOutcome(
            reply_text=reply,
            reply_masked=reply_masked,
            new_state=final_state,
            pending_action=None,
            final_action=action,
            set_resolved=True,
            language=snap.language,
        )
        if pending.get("also"):
            asked = await self._ask_waiting_request(snap, pending["also"], tms_client)
            outcome.reply_text = f"{reply}\n\n{asked.reply_text}"
            outcome.reply_masked = f"{reply_masked}\n\n{asked.reply_masked}"
            outcome.timeline_events = asked.timeline_events
            if asked.pending_action:
                outcome.new_state = asked.new_state
                outcome.pending_action = asked.pending_action
        return outcome

    async def _ask_waiting_request(
        self, snap: _TurnSnapshot, waiting: dict[str, Any], tms_client: TmsClient
    ) -> _TurnOutcome:
        """Ask about the request that waited while another one was confirmed and written."""
        fresh = replace(snap, pending_action=None)
        family = _family(waiting)
        if family == "time":
            return _reattempt_outcome(
                fresh,
                snap.language,
                now=self._utcnow(),
                explicit_date=waiting.get("date"),
                slot=waiting.get("slot"),
            )
        if family == "address":
            waiting = {**waiting, "clarify_attempts": 0}
            return await self._recheck_address(fresh, waiting, tms_client)
        reply, masked = _render_confirmation(fresh, snap.language, waiting)
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=masked,
            new_state=ConversationState.AWAITING_CONFIRMATION.value,
            pending_action=waiting,
            language=snap.language,
            timeline_events=[_confirmation_requested(waiting)],
        )

    async def _is_being_returned(
        self, session: AsyncSession, shipment: Shipment, tms_client: TmsClient
    ) -> bool:
        """Ask the TMS, because the brand can start a return outside this app."""
        try:
            remote = await tms_client.get_shipment(shipment.awb)
        except TmsError as exc:
            logger.warning(
                "return_check_failed awb=%s tms_key_hash=%s error=%s",
                shipment.awb,
                shipment.tms_key_hash,
                exc.safe_detail,
            )
            plans = await successful_writes(session, shipment, "reattempt", "rto")
            await session.commit()
            return bool(plans) and plans[-1].action == "rto"
        return remote.status.strip().upper() == "RTO_CONFIRMED"

    def _pincode_check_failed(
        self, snap: _TurnSnapshot, parsed: ParsedAddress, prior_attempts: int, exc: TmsError
    ) -> _TurnOutcome:
        reply = render_template("pincode_check_failed", snap.language, pincode=parsed.pincode)
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=reply,
            new_state=ConversationState.AWAITING_REPLY.value,
            pending_action={
                **parsed.to_partial_dict(),
                "action": "address_partial",
                "has_address_intent": True,
                "clarify_attempts": prior_attempts,
                "pincode_unchecked": True,
            },
            language=snap.language,
            timeline_events=[
                _needs_attention(
                    {
                        "kind": "pincode_check_failed",
                        "pincode": parsed.pincode,
                        "error_type": type(exc).__name__,
                    }
                )
            ],
        )

    async def _recheck_address(
        self, snap: _TurnSnapshot, unchecked: dict[str, Any], tms_client: TmsClient
    ) -> _TurnOutcome:
        # Built from the stored fields only, so "Yes" can't be parsed as a street line.
        parsed = parse_address_locally("", existing_partial=unchecked)
        return await self._handle_local_address(snap, parsed, unchecked, tms_client)

    async def _handle_local_address(
        self,
        snap: _TurnSnapshot,
        parsed: ParsedAddress,
        existing_partial: dict[str, Any] | None,
        tms_client: TmsClient,
    ) -> _TurnOutcome:
        prior_attempts = int((existing_partial or {}).get("clarify_attempts", 0))

        # 1. Explicit malformed pincode (e.g., 5-digit "41102") -> reject locally, zero POST /address.
        if parsed.invalid_pincode:
            partial = parsed.to_partial_dict()
            partial["action"] = "address_partial"
            partial["has_address_intent"] = True
            partial["clarify_attempts"] = prior_attempts
            reply = render_template("pincode_rejected", snap.language, pincode=parsed.invalid_pincode)
            return _TurnOutcome(
                reply_text=reply,
                reply_masked=reply,
                new_state=ConversationState.AWAITING_REPLY.value,
                pending_action=partial,
                language=snap.language,
                timeline_events=[
                    (
                        TimelineActor.SYSTEM,
                        "guard_triggered",
                        {"kind": "invalid_pincode", "pincode": parsed.invalid_pincode},
                    )
                ],
            )

        # 2. Validate 6-digit pincode via GET /v1/pincodes/{pincode} whenever present.
        if parsed.pincode:
            if not is_valid_pincode_format(parsed.pincode):
                reply = render_template("pincode_rejected", snap.language, pincode=parsed.pincode)
                return _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.AWAITING_REPLY.value,
                    pending_action={
                        "action": "address_partial",
                        "line1": parsed.line1,
                        "landmark": parsed.landmark,
                        "city_hint": parsed.city_hint,
                        "pincode": None,
                        "invalid_pincode": parsed.pincode,
                        "has_address_intent": True,
                        "clarify_attempts": prior_attempts,
                    },
                    language=snap.language,
                    timeline_events=[
                        (
                            TimelineActor.SYSTEM,
                            "guard_triggered",
                            {"kind": "invalid_pincode", "pincode": parsed.pincode},
                        )
                    ],
                )

            serviceable = False
            cod_available = False
            try:
                pin_result = await tms_client.check_pincode(parsed.pincode)
                serviceable = bool(pin_result.serviceable)
                cod_available = bool(pin_result.cod_available)
            except TmsError as exc:
                # 404 means the TMS answered and doesn't know this pincode. Anything else says
                # nothing about the pincode, so it must not be called invalid.
                if exc.status_code != 404:
                    return self._pincode_check_failed(snap, parsed, prior_attempts, exc)

            pin_event_payload: dict[str, Any] = {
                "pincode": parsed.pincode,
                "serviceable": serviceable,
                "cod_available": cod_available,
            }

            if not serviceable:
                partial = parsed.to_partial_dict()
                partial["action"] = "address_partial"
                partial["pincode"] = None
                partial["has_address_intent"] = True
                partial["clarify_attempts"] = prior_attempts
                reply = render_template("pincode_rejected", snap.language, pincode=parsed.pincode)
                return _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.AWAITING_REPLY.value,
                    pending_action=partial,
                    language=snap.language,
                    timeline_events=[(TimelineActor.TMS, "pincode_checked", pin_event_payload)],
                )

            if parsed.line1:
                if "address_update" not in snap.allowed_actions:
                    reply = _disallowed_action_reply(
                        snap.language, "address_update", snap.allowed_actions
                    )
                    return _TurnOutcome(
                        reply_text=reply,
                        reply_masked=reply,
                        new_state=ConversationState.AWAITING_REPLY.value,
                        pending_action=None,
                        language=snap.language,
                        timeline_events=[
                            (TimelineActor.TMS, "pincode_checked", pin_event_payload),
                            (
                                TimelineActor.SYSTEM,
                                "guard_triggered",
                                {"kind": "action_disallowed", "action": "address_update"},
                            ),
                        ],
                    )

                pending_addr: dict[str, Any] = {
                    "action": "address_update",
                    "line1": parsed.line1,
                    "landmark": parsed.landmark or "",
                    "city": parsed.city_hint or snap.city or "",
                    "pincode": parsed.pincode,
                }
                # Interpolate raw address strictly locally — never sent to any LLM.
                reply = render_template(
                    "confirm_address_update",
                    snap.language,
                    line1=pending_addr["line1"],
                    landmark=pending_addr["landmark"],
                    pincode=pending_addr["pincode"],
                )
                reply_masked = redact_for_llm(
                    reply,
                    customer_name=snap.raw_name,
                    stored_address=snap.raw_addr,
                    parsed_addr=parsed,
                )
                return _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply_masked,
                    new_state=ConversationState.AWAITING_CONFIRMATION.value,
                    pending_action=pending_addr,
                    language=snap.language,
                    timeline_events=[
                        (TimelineActor.TMS, "pincode_checked", pin_event_payload),
                        (
                            TimelineActor.AGENT,
                            "confirmation_requested",
                            {"pending_action": _mask_pending_action(pending_addr)},
                        ),
                    ],
                )

            # Pincode is serviceable, but house/street line1 is still missing.
            made_progress = bool(
                (parsed.landmark and parsed.landmark != (existing_partial or {}).get("landmark"))
                or (parsed.city_hint and parsed.city_hint != (existing_partial or {}).get("city_hint"))
            )
            attempts = prior_attempts if made_progress else (prior_attempts + 1)
            if attempts >= 2:
                reply = render_template(
                    "address_ops_handoff",
                    snap.language,
                    escalation_contact=snap.escalation_contact or "",
                )
                return _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.HUMAN_TAKEOVER.value,
                    pending_action=None,
                    language=snap.language,
                    timeline_events=[
                        (TimelineActor.TMS, "pincode_checked", pin_event_payload),
                        (
                            TimelineActor.SYSTEM,
                            "guard_triggered",
                            {"kind": "address_ops_handoff", "attempts": attempts},
                        ),
                    ],
                )

            partial = parsed.to_partial_dict()
            partial["action"] = "address_partial"
            partial["has_address_intent"] = True
            partial["clarify_attempts"] = attempts
            reply = render_template("address_clarify", snap.language)
            return _TurnOutcome(
                reply_text=reply,
                reply_masked=reply,
                new_state=ConversationState.AWAITING_REPLY.value,
                pending_action=partial,
                language=snap.language,
                timeline_events=[(TimelineActor.TMS, "pincode_checked", pin_event_payload)],
            )

        # 3. Missing pincode (or incomplete free-text address) -> clarify locally up to 2 attempts.
        made_progress = bool(
            (parsed.line1 and parsed.line1 != (existing_partial or {}).get("line1"))
            or (parsed.landmark and parsed.landmark != (existing_partial or {}).get("landmark"))
            or (parsed.city_hint and parsed.city_hint != (existing_partial or {}).get("city_hint"))
        )
        attempts = prior_attempts if made_progress else (prior_attempts + 1)
        if attempts >= 2:
            reply = render_template(
                "address_ops_handoff",
                snap.language,
                escalation_contact=snap.escalation_contact or "",
            )
            return _TurnOutcome(
                reply_text=reply,
                reply_masked=reply,
                new_state=ConversationState.HUMAN_TAKEOVER.value,
                pending_action=None,
                language=snap.language,
                timeline_events=[
                    (
                        TimelineActor.SYSTEM,
                        "guard_triggered",
                        {"kind": "address_ops_handoff", "attempts": attempts},
                    )
                ],
            )

        partial = parsed.to_partial_dict()
        partial["action"] = "address_partial"
        partial["has_address_intent"] = True
        partial["clarify_attempts"] = attempts
        reply = render_template("address_clarify", snap.language)
        return _TurnOutcome(
            reply_text=reply,
            reply_masked=reply,
            new_state=ConversationState.AWAITING_REPLY.value,
            pending_action=partial,
            language=snap.language,
        )

    async def _standing_order(
        self, session: AsyncSession, conv: Conversation, shipment: Shipment
    ) -> _StandingOrder | None:
        if conv.final_action not in _CONFIRMABLE_ACTIONS:
            return None
        booked = None
        plans = await successful_writes(session, shipment, "reattempt", "rto")
        if plans and plans[-1].action == "reattempt":
            payload = plans[-1].request_payload
            booked = (str(payload.get("date")), str(payload.get("slot")))
        return _StandingOrder(action=conv.final_action, booked=booked)

    async def handle_customer_message(
        self,
        session: AsyncSession,
        conversation_id: UUID,
        text: str,
        tms_client: TmsClient,
        model_override: Model | None = None,
    ) -> list[str]:
        """Process one inbound customer turn synchronously under Option A safety discipline.

        DB row locks (``SELECT ... FOR UPDATE``) are held only during short DB reads/writes,
        never across ``check_pincode``, LLM inference, or ``execute_idempotent_write``.
        """
        now = self._utcnow()

        # --- Phase 1: Lock row, enforce opt-out/takeover, redact & persist inbound, unlock ---
        conv = (
            await session.execute(
                select(Conversation)
                .where(Conversation.id == conversation_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if conv is None:
            raise LookupError(f"Conversation not found: {conversation_id}")

        shipment = await session.get(Shipment, conv.shipment_id)
        if shipment is None:
            raise LookupError(f"Shipment not found for conversation: {conversation_id}")

        brand = await get_brand_config(session, shipment.brand_name)

        if conv.opted_out or await self._is_opted_out(
            session, shipment.tms_key_hash, shipment.customer_phone_hash
        ):
            if not conv.opted_out:
                conv.opted_out = True
                conv.state = ConversationState.OPTED_OUT.value
                conv.pending_action = None
                conv.next_reminder_at = None
                conv.next_voice_at = None
            await session.commit()
            return []

        raw_name, raw_addr = decrypt_shipment_pii(shipment, self.settings.DATA_ENCRYPTION_KEY)
        current_lang = Language(conv.language)
        lang = detect_language(text, fallback=current_lang)

        existing_partial = _extract_address_partial(conv.pending_action)
        turn_only_parsed = parse_address_locally(text, existing_partial=None)
        if existing_partial is not None:
            keep_partial = bool(
                turn_only_parsed.has_address_intent
                or turn_only_parsed.pincode
                or turn_only_parsed.invalid_pincode
                or turn_only_parsed.line1
                or turn_only_parsed.landmark
                or _ADDRESS_CONTINUATION_RE.search(text or "")
            )
            if keep_partial:
                active_partial: dict[str, Any] | None = existing_partial
                parsed = parse_address_locally(text, existing_partial=existing_partial)
            else:
                # Customer switched away from an incomplete address flow to another topic.
                active_partial = None
                parsed = turn_only_parsed
        else:
            active_partial = None
            parsed = turn_only_parsed

        if parsed.line1 and lang == Language.EN and keeps_language_with_address(text, current_lang):
            # A street line in Latin script says nothing about the language.
            lang = current_lang

        body_masked = redact_for_llm(
            text,
            customer_name=raw_name,
            stored_address=raw_addr,
            parsed_addr=parsed,
        )
        msg_channel = _message_channel_for(conv.channel)

        history_rows = (
            await session.execute(
                select(Message.direction, Message.body_masked)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at.desc())
                .limit(8)
            )
        ).all()
        recent_history = [
            {"role": "customer" if d == "inbound" else "agent", "text": b}
            for d, b in reversed(history_rows)
        ]

        session.add(
            Message(
                conversation_id=conversation_id,
                direction="inbound",
                channel=msg_channel,
                body_raw=text,
                body_masked=body_masked,
                metadata_json={"language": lang.value},
            )
        )
        session.add(
            TimelineEvent(
                shipment_id=shipment.id,
                tms_key_hash=shipment.tms_key_hash,
                awb=shipment.awb,
                conversation_id=conversation_id,
                actor=TimelineActor.CUSTOMER.value,
                event_type="message_received",
                payload_masked={"text_masked": body_masked, "language": lang.value},
            )
        )

        conv.last_customer_at = now
        conv.next_reminder_at = None
        conv.next_voice_at = None

        guard = check_pre_llm_guards(text, lang)
        standing = await self._standing_order(session, conv, shipment)
        stop_only = conv.state in _STOP_ONLY_STATES or (
            conv.state in _SETTLED_STATES and standing is None
        )
        if conv.state == ConversationState.HUMAN_TAKEOVER.value:
            conv.language = lang.value
        if stop_only and (guard is None or guard.kind != GuardKind.OPT_OUT):
            await session.commit()
            return []

        conv.language = lang.value

        snap = _build_snapshot(
            conv,
            shipment,
            brand,
            language=lang,
            raw_name=raw_name,
            raw_addr=raw_addr,
            recent_history=recent_history,
            body_masked=body_masked,
            standing=standing,
        )
        # Release conversation row lock strictly before any external HTTP or LLM call.
        await session.commit()

        # --- Phase 2: Precedence pipeline (outside DB row locks) ---
        perk_asked = guard is not None and guard.kind == GuardKind.NO_PROMISE_PROBE
        unchecked = _unchecked_address(snap.pending_action)
        outcome: _TurnOutcome | None = None

        if guard is not None:
            if guard.kind == GuardKind.OPT_OUT:
                outcome = await self._handle_opt_out(
                    session, snap, shipment, tms_client, trigger_source="pre_llm_guard"
                )
            elif guard.kind == GuardKind.ABUSE_CLOSE:
                reply = render_template(
                    "abuse_close",
                    snap.language,
                    escalation_contact=snap.escalation_contact or "",
                )
                outcome = _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.CLOSED_POLITE.value,
                    pending_action=None,
                    final_action=ActionType.CLOSE_POLITELY.value,
                    set_resolved=True,
                    language=snap.language,
                    timeline_events=[
                        (
                            TimelineActor.SYSTEM,
                            "guard_triggered",
                            {"kind": GuardKind.ABUSE_CLOSE.value},
                        )
                    ],
                )
            elif guard.kind == GuardKind.NO_PROMISE_PROBE:
                # With a request in the same message, the address or LLM path below handles both.
                if not guard.has_request:
                    outcome = _no_promise_outcome(
                        snap, snap.language, {"kind": GuardKind.NO_PROMISE_PROBE.value}
                    )
            elif guard.kind == GuardKind.CONFIRM_YES and _is_confirmable_pending(
                snap.state, snap.pending_action
            ):
                assert snap.pending_action is not None
                outcome = await self._handle_confirm_pending(
                    session, snap, shipment, tms_client, snap.pending_action
                )
            elif guard.kind == GuardKind.CONFIRM_YES and _is_reattempt_partial(
                snap.pending_action
            ):
                outcome = _reattempt_outcome(snap, snap.language, now=now)
            elif guard.kind == GuardKind.CONFIRM_YES and unchecked is not None:
                outcome = await self._recheck_address(snap, unchecked, tms_client)
            elif guard.kind == GuardKind.CONFIRM_NO and (
                _is_confirmable_pending(snap.state, snap.pending_action)
                or _is_reattempt_partial(snap.pending_action)
                or unchecked is not None
            ):
                outcome = _cancelled_outcome(
                    snap,
                    snap.language,
                    [
                        (
                            TimelineActor.SYSTEM,
                            "guard_triggered",
                            {"kind": GuardKind.CONFIRM_NO.value},
                        )
                    ],
                )

        if outcome is None and snap.standing is not None and not snap.pending_action:
            if is_acknowledgement(text):
                ack = render_template("followup_ack", snap.language)
                outcome = _standing_outcome(snap, snap.language, ack)
            elif guard is not None and guard.kind == GuardKind.CONFIRM_NO:
                outcome = _standing_outcome(snap, snap.language)
            elif snap.standing.action == "rto" and parsed.has_address_intent:
                outcome = _return_change_outcome(snap, snap.language, "address_update")

        if guard is None:
            # "Evening" as a whole message can only complete or change the open request.
            slot = slot_only_reply(text)
            held_date, held_slot = _held_reattempt(snap)
            if slot and held_date and slot != held_slot:
                outcome = _reattempt_outcome(snap, snap.language, now=now, slot=slot)

        if outcome is None and parsed.has_address_intent:
            outcome = await self._handle_local_address(snap, parsed, active_partial, tms_client)
            _, said = split_delivery_time(text)
            if said is not None:
                day = said.date_from(now.astimezone(IST).date())
                _add_said_time(snap, outcome, day.isoformat() if day else None, said.slot)

        if outcome is None:
            outcome = await self._handle_llm_turn(
                session,
                snap,
                shipment,
                tms_client,
                model_override=model_override,
                now=now,
                perk_asked=perk_asked,
            )

        wanted = outcome.already_booked
        if wanted and await self._is_being_returned(session, shipment, tms_client):
            handoff = _return_change_outcome(snap, outcome.language or snap.language, "reattempt")
            outcome.reply_text, outcome.reply_masked = handoff.reply_text, handoff.reply_masked
            outcome.new_state = handoff.new_state
            outcome.timeline_events += handoff.timeline_events
        elif wanted and await was_changed_elsewhere(tms_client, snap.awb, "reattempt", wanted):
            outcome.reply_text, outcome.reply_masked = _render_confirmation(
                snap, outcome.language or snap.language, wanted
            )
            outcome.new_state = ConversationState.AWAITING_CONFIRMATION.value
            outcome.pending_action = wanted
            outcome.timeline_events.append(_confirmation_requested(wanted))

        if perk_asked or outcome.refuse_perk_first:
            _prefix_perk_refusal(outcome, snap.language)
        _carry_waiting_request(snap, outcome)
        _settle(snap, outcome)

        # --- Phase 3: Re-lock row, re-check race conditions, persist outcome & cost ---
        return await self._commit_outcome(session, snap, outcome, now=now)

    async def _handle_llm_turn(
        self,
        session: AsyncSession,
        snap: _TurnSnapshot,
        shipment: Shipment,
        tms_client: TmsClient,
        *,
        model_override: Model | None,
        now: datetime,
        perk_asked: bool = False,
    ) -> _TurnOutcome:
        today_ist_dt = now.astimezone(IST)
        today_ist = today_ist_dt.date()

        turn_ctx = MaskedTurnContext(
            awb=snap.awb,
            brand_name=snap.brand_name,
            brand_tone=snap.brand_tone,
            allowed_actions=snap.allowed_actions,
            reason_code=snap.reason_code,
            attempt_no=snap.attempt_no,
            payment_mode=snap.payment_mode,
            cod_amount=snap.cod_amount,
            city=snap.city,
            current_state=snap.state,
            active_language=snap.language.value,
            today_ist=today_ist.isoformat(),
            today_weekday_ist=today_ist_dt.strftime("%A"),
            pending_action_summary=_summarize_pending_for_llm(snap.pending_action),
            held_delivery_request=_summarize_held_request(snap.pending_action),
            completed_action=_summarize_standing(snap.standing),
            recent_history=snap.recent_history,
            latest_customer_message_masked=snap.body_masked,
        )

        try:
            llm_res = await run_masked_turn(
                turn_ctx,
                model_override=model_override,
                settings=self.settings,
            )
        except Exception as exc:
            # Not HUMAN_TAKEOVER: that state is silent, so one hiccup would mute the chat.
            logger.error(
                "llm_turn_fallback conv_id=%s awb=%s error_type=%s",
                snap.conv_id,
                snap.awb,
                type(exc).__name__,
            )
            reply = render_template("temporary_trouble", snap.language)
            return _repeat_open_question(
                snap,
                snap.language,
                _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=_state_after_side_reply(snap),
                    language=snap.language,
                    timeline_events=[
                        _needs_attention({"kind": "llm_failure", "error_type": type(exc).__name__})
                    ],
                ),
            )
        output = llm_res.output

        # Keep script-locked Hindi/Tamil over model misdetection; otherwise accept model language.
        active_lang = (
            snap.language
            if snap.language in (Language.HI, Language.TA)
            else Language(output.detected_language)
        )

        def _with_usage(outcome: _TurnOutcome) -> _TurnOutcome:
            outcome.llm_model = llm_res.model_name
            outcome.add_input_tokens = llm_res.input_tokens
            outcome.add_output_tokens = llm_res.output_tokens
            if outcome.language is None:
                outcome.language = active_lang
            return outcome

        intent = output.intent
        promises_perk = output_promises_prohibited_perk(output.reply_text)
        perk_blocked_event = {"kind": "llm_output_perk_blocked", "intent": intent}

        if intent == "no_promise_refusal" and (
            output.reattempt.day_offset is not None or output.reattempt.date
        ):
            # One message held both a perk question and a date: keep the date.
            intent = "propose_reattempt"
            perk_asked = True

        if intent == "confirm_pending" and (perk_asked or promises_perk):
            # "Yes, if you give a discount" is conditional, so it must not trigger a write.
            return _with_usage(
                _no_promise_outcome(snap, active_lang, {"kind": "conditional_confirm_refused"})
            )

        if intent == "opt_out":
            opt_snap = _TurnSnapshot(**{**snap.__dict__, "language": active_lang})
            return _with_usage(
                await self._handle_opt_out(
                    session, opt_snap, shipment, tms_client, trigger_source="llm_intent"
                )
            )

        if intent == "abuse_close":
            reply = render_template(
                "abuse_close",
                active_lang,
                escalation_contact=snap.escalation_contact or "",
            )
            return _with_usage(
                _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.CLOSED_POLITE.value,
                    pending_action=None,
                    final_action=ActionType.CLOSE_POLITELY.value,
                    set_resolved=True,
                    language=active_lang,
                    timeline_events=[
                        (
                            TimelineActor.SYSTEM,
                            "guard_triggered",
                            {"kind": "llm_abuse_close"},
                        )
                    ],
                )
            )

        if intent == "no_promise_refusal":
            return _with_usage(
                _no_promise_outcome(snap, active_lang, {"kind": "llm_no_promise_refusal"})
            )

        if snap.standing is not None and snap.standing.action == "rto":
            if intent in _RETURN_CHANGE_INTENTS:
                return _with_usage(_return_change_outcome(snap, active_lang, intent))
            return _with_usage(_standing_outcome(snap, active_lang))

        if intent == "confirm_pending" and _changes_open_reattempt(snap, output.reattempt, now):
            # "Yes, but in the evening" labelled as a yes must not book the old slot.
            intent = "propose_reattempt"

        if intent == "confirm_pending" and _is_confirmable_pending(snap.state, snap.pending_action):
            assert snap.pending_action is not None
            confirm_snap = _TurnSnapshot(**{**snap.__dict__, "language": active_lang})
            return _with_usage(
                await self._handle_confirm_pending(
                    session, confirm_snap, shipment, tms_client, snap.pending_action
                )
            )

        if intent == "confirm_pending" and _is_reattempt_partial(snap.pending_action):
            # Nothing is complete enough to confirm yet, so this only supplies the missing part.
            intent = "propose_reattempt"

        unchecked = _unchecked_address(snap.pending_action)
        if unchecked is not None and intent in ("confirm_pending", "propose_address_update"):
            recheck_snap = _TurnSnapshot(**{**snap.__dict__, "language": active_lang})
            return _with_usage(await self._recheck_address(recheck_snap, unchecked, tms_client))

        if intent == "reject_pending" and (
            _is_confirmable_pending(snap.state, snap.pending_action)
            or _is_reattempt_partial(snap.pending_action)
            or unchecked is not None
        ):
            return _with_usage(_cancelled_outcome(snap, active_lang))

        if intent == "propose_reattempt":
            proposal = _reattempt_outcome(
                snap,
                active_lang,
                now=now,
                day_offset=output.reattempt.day_offset,
                explicit_date=output.reattempt.date,
                slot=output.reattempt.slot,
                perk_asked=perk_asked,
            )
            if output.also_change_address:
                _add_address_wish(snap, active_lang, proposal)
            return _with_usage(proposal)

        if intent == "propose_address_update":
            # Option A defense-in-depth: never accept raw street lines from the LLM.
            llm_pin = (output.address.pincode or "").strip()
            if llm_pin and not is_valid_pincode_format(llm_pin):
                reply = render_template("pincode_rejected", active_lang, pincode=llm_pin)
            else:
                reply = render_template("address_clarify", active_lang)
            held_date, held_slot = _held_reattempt(snap)
            said_date = output.reattempt.date
            if said_date is None and output.reattempt.day_offset is not None:
                said_date = (today_ist + timedelta(days=output.reattempt.day_offset)).isoformat()
            waiting_time = {
                "action": "reattempt_partial",
                "date": said_date or held_date,
                "slot": validate_slot(output.reattempt.slot) or held_slot,
            }
            is_new_time = (waiting_time["date"], waiting_time["slot"]) not in (
                (None, None),
                snap.standing.booked if snap.standing else None,
            )
            return _with_usage(
                _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.AWAITING_REPLY.value,
                    pending_action=waiting_time if is_new_time else None,
                    language=active_lang,
                )
            )

        if intent == "propose_prepaid":
            if "prepaid" not in snap.allowed_actions:
                reply = _disallowed_action_reply(active_lang, "prepaid", snap.allowed_actions)
                return _with_usage(
                    _TurnOutcome(
                        reply_text=reply,
                        reply_masked=reply,
                        new_state=ConversationState.AWAITING_REPLY.value,
                        pending_action=None,
                        language=active_lang,
                        timeline_events=[
                            (
                                TimelineActor.SYSTEM,
                                "guard_triggered",
                                {"kind": "action_disallowed", "action": "prepaid"},
                            )
                        ],
                    )
                )
            pending_prepaid = {"action": "prepaid", "mode": "prepaid"}
            reply = render_template("confirm_prepaid", active_lang, awb=snap.awb)
            return _with_usage(
                _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.AWAITING_CONFIRMATION.value,
                    pending_action=pending_prepaid,
                    language=active_lang,
                    timeline_events=[
                        (
                            TimelineActor.AGENT,
                            "confirmation_requested",
                            {"pending_action": _mask_pending_action(pending_prepaid)},
                        )
                    ],
                )
            )

        if intent == "propose_rto":
            if "rto" not in snap.allowed_actions:
                reply = _disallowed_action_reply(active_lang, "rto", snap.allowed_actions)
                return _with_usage(
                    _TurnOutcome(
                        reply_text=reply,
                        reply_masked=reply,
                        new_state=ConversationState.AWAITING_REPLY.value,
                        pending_action=None,
                        language=active_lang,
                        timeline_events=[
                            (
                                TimelineActor.SYSTEM,
                                "guard_triggered",
                                {"kind": "action_disallowed", "action": "rto"},
                            )
                        ],
                    )
                )
            reason = scrub_pii((output.rto_reason or "customer_requested").strip())[:120]
            pending_rto = {"action": "rto", "reason": reason or "customer_requested"}
            reply = render_template("confirm_rto", active_lang, awb=snap.awb)
            return _with_usage(
                _TurnOutcome(
                    reply_text=reply,
                    reply_masked=reply,
                    new_state=ConversationState.AWAITING_CONFIRMATION.value,
                    pending_action=pending_rto,
                    language=active_lang,
                    timeline_events=[
                        (
                            TimelineActor.AGENT,
                            "confirmation_requested",
                            {"pending_action": _mask_pending_action(pending_rto)},
                        )
                    ],
                )
            )

        if snap.standing is not None:
            return _with_usage(
                _repeat_open_question(snap, active_lang, _standing_outcome(snap, active_lang))
            )

        if intent == "off_topic_redirect":
            reply = render_template("redirect", active_lang, awb=snap.awb)
            outcome = _TurnOutcome(
                reply_text=reply,
                reply_masked=reply,
                new_state=_state_after_side_reply(snap),
                language=active_lang,
            )
            return _with_usage(_repeat_open_question(snap, active_lang, outcome))

        if intent in ("confirm_pending", "reject_pending"):
            # Nothing is pending, so whatever the model says about it is unfounded.
            return _with_usage(_nothing_done_outcome(snap, active_lang, "nothing_to_confirm"))

        # Only from here does the model's own text reach the customer, so this is where a
        # prohibited perk promise or a claim that something was booked is blocked.
        if promises_perk:
            return _with_usage(_no_promise_outcome(snap, active_lang, perk_blocked_event))
        if output_claims_completed_action(output.reply_text):
            return _with_usage(_nothing_done_outcome(snap, active_lang, "llm_false_claim_blocked"))

        safe_reply = scrub_pii(output.reply_text.strip()) or render_template(
            "redirect", active_lang, awb=snap.awb
        )
        outcome = _TurnOutcome(
            reply_text=safe_reply,
            reply_masked=safe_reply,
            new_state=_state_after_side_reply(snap),
            language=active_lang,
        )
        return _with_usage(_repeat_open_question(snap, active_lang, outcome))

    async def _commit_outcome(
        self,
        session: AsyncSession,
        snap: _TurnSnapshot,
        outcome: _TurnOutcome,
        *,
        now: datetime,
    ) -> list[str]:
        conv = (
            await session.execute(
                select(Conversation)
                .where(Conversation.id == snap.conv_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if conv is None:
            return []

        if outcome.llm_model is not None:
            conv.llm_model = outcome.llm_model
        conv.input_tokens += outcome.add_input_tokens
        conv.output_tokens += outcome.add_output_tokens
        conv.estimated_cost_inr = compute_cost_inr(
            conv.input_tokens, conv.output_tokens, conv.voice_seconds, self.settings
        )

        # Always persist opt-out registry even if another turn raced concurrently.
        if outcome.upsert_opt_out and snap.customer_phone_hash:
            await session.execute(
                pg_insert(OptOut)
                .values(
                    tms_key_hash=snap.tms_key_hash,
                    phone_hash=snap.customer_phone_hash,
                    awb=snap.awb,
                    reason=outcome.opt_out_reason or "customer_opt_out",
                    opted_out_at=now,
                )
                .on_conflict_do_nothing(
                    index_elements=[OptOut.tms_key_hash, OptOut.phone_hash]
                )
            )

        # Respect concurrent STOP, human takeover, or terminal state committed while I/O ran.
        if outcome.set_opted_out:
            if conv.opted_out:
                await session.commit()
                return []
        elif (
            conv.opted_out
            or conv.state == ConversationState.HUMAN_TAKEOVER.value
            # A chat that was already settled when this turn began may be reopened by it.
            or (conv.state in _TERMINAL_STATES and conv.state != snap.state)
        ):
            await session.commit()
            return []

        if outcome.language is not None:
            conv.language = outcome.language.value
        if outcome.new_state is not None:
            conv.state = outcome.new_state
        if outcome.pending_action != "__UNCHANGED__":
            conv.pending_action = outcome.pending_action
        if outcome.final_action is not None:
            if not (
                outcome.set_opted_out
                and conv.final_action in _CONFIRMABLE_ACTIONS
            ):
                conv.final_action = outcome.final_action
        if outcome.set_opted_out:
            conv.opted_out = True
        if outcome.set_resolved:
            conv.resolved_at = conv.resolved_at or now

        # An unanswered question about changing a booking isn't worth a reminder or a call.
        if conv.state in _SKIP_SILENCE_STATES or conv.final_action in _CONFIRMABLE_ACTIONS:
            conv.next_reminder_at = None
            conv.next_voice_at = None
        elif (not conv.is_eval) and conv.reminder_count == 0:
            conv.next_reminder_at = now + timedelta(seconds=self.settings.REMINDER_AFTER_SECONDS)
        elif (not conv.is_eval) and conv.reminder_count >= 1:
            # Customer replied after the single reminder: if they go silent again, escalate to voice.
            conv.next_reminder_at = None
            conv.next_voice_at = now + timedelta(seconds=self.settings.VOICE_AFTER_SECONDS)

        for actor, event_type, payload in outcome.timeline_events:
            session.add(
                TimelineEvent(
                    shipment_id=snap.shipment_id,
                    tms_key_hash=snap.tms_key_hash,
                    awb=snap.awb,
                    conversation_id=snap.conv_id,
                    actor=actor.value,
                    event_type=event_type,
                    payload_masked=payload,
                )
            )

        replies: list[str] = []
        if outcome.reply_text:
            conv.last_agent_at = now
            masked_reply = outcome.reply_masked if outcome.reply_masked is not None else scrub_pii(outcome.reply_text)
            session.add(
                Message(
                    conversation_id=snap.conv_id,
                    direction="outbound",
                    channel=snap.msg_channel,
                    body_raw=outcome.reply_text,
                    body_masked=masked_reply,
                    metadata_json={"state": conv.state, "language": conv.language},
                )
            )
            session.add(
                TimelineEvent(
                    shipment_id=snap.shipment_id,
                    tms_key_hash=snap.tms_key_hash,
                    awb=snap.awb,
                    conversation_id=snap.conv_id,
                    actor=TimelineActor.AGENT.value,
                    event_type="message_sent",
                    payload_masked={
                        "text_masked": masked_reply,
                        "state": conv.state,
                        "language": conv.language,
                    },
                )
            )
            replies.append(outcome.reply_text)

        await session.commit()
        logger.info(
            "turn_completed conv_id=%s awb=%s tms_key_hash=%s state=%s final_action=%s input_tokens=%d output_tokens=%d cost_inr=%s",
            snap.conv_id,
            snap.awb,
            snap.tms_key_hash,
            conv.state,
            conv.final_action,
            conv.input_tokens,
            conv.output_tokens,
            str(conv.estimated_cost_inr),
        )
        return replies

    async def send_reminder(
        self,
        session: AsyncSession,
        conversation_id: UUID,
    ) -> list[str]:
        """Send at most 1 silence reminder; skip opted-out, human takeover, and terminal rows."""
        now = self._utcnow()
        conv = (
            await session.execute(
                select(Conversation)
                .where(Conversation.id == conversation_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if conv is None:
            return []

        shipment = await session.get(Shipment, conv.shipment_id)
        if shipment is None:
            await session.commit()
            return []

        if conv.opted_out or await self._is_opted_out(
            session, conv.tms_key_hash, shipment.customer_phone_hash
        ):
            conv.opted_out = True
            conv.state = ConversationState.OPTED_OUT.value
            conv.next_reminder_at = None
            conv.next_voice_at = None
            await session.commit()
            return []

        if conv.reminder_count >= 1 or conv.state in _SKIP_SILENCE_STATES:
            await session.commit()
            return []

        lang = Language(conv.language)
        # A date that has passed can't be confirmed any more, so ask from scratch instead.
        held_date = (conv.pending_action or {}).get("date")
        if held_date and resolve_reattempt_date(None, held_date, now_utc=now)[1]:
            conv.pending_action = (conv.pending_action or {}).get("also")
        raw_name, raw_addr = decrypt_shipment_pii(shipment, self.settings.DATA_ENCRYPTION_KEY)
        question = _open_question(
            _build_snapshot(
                conv,
                shipment,
                await get_brand_config(session, shipment.brand_name),
                language=lang,
                raw_name=raw_name,
                raw_addr=raw_addr,
            ),
            lang,
        )
        reminder_text = reminder_masked = render_template(
            "reminder_open_question" if question else "reminder",
            lang,
            brand_name=shipment.brand_name,
            awb=conv.awb,
        )
        if question:
            reminder_text = f"{reminder_text}\n\n{question[0]}"
            reminder_masked = f"{reminder_masked}\n\n{question[1]}"
        conv.reminder_count = 1
        conv.state = ConversationState.REMINDER_SENT.value
        conv.last_agent_at = now
        conv.next_reminder_at = None
        conv.next_voice_at = (
            None if conv.is_eval else now + timedelta(seconds=self.settings.VOICE_AFTER_SECONDS)
        )

        session.add(
            Message(
                conversation_id=conv.id,
                direction="outbound",
                channel=_message_channel_for(conv.channel),
                body_raw=reminder_text,
                body_masked=reminder_masked,
                metadata_json={"template": "reminder", "reminder_count": 1},
            )
        )
        session.add(
            TimelineEvent(
                shipment_id=shipment.id,
                tms_key_hash=conv.tms_key_hash,
                awb=conv.awb,
                conversation_id=conv.id,
                actor=TimelineActor.AGENT.value,
                event_type="reminder_sent",
                payload_masked={"reminder_count": 1, "language": lang.value},
            )
        )
        await session.commit()
        logger.info(
            "reminder_sent conv_id=%s awb=%s tms_key_hash=%s",
            conv.id,
            conv.awb,
            conv.tms_key_hash,
        )
        return [reminder_text]

    async def escalate_to_voice(
        self,
        session: AsyncSession,
        conversation_id: UUID,
    ) -> None:
        """Flag conversation as VOICE_ESCALATED unless opted-out, human takeover, or terminal."""
        conv = (
            await session.execute(
                select(Conversation)
                .where(Conversation.id == conversation_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if conv is None:
            return

        shipment = await session.get(Shipment, conv.shipment_id)
        if shipment is None:
            await session.commit()
            return

        if conv.opted_out or await self._is_opted_out(
            session, conv.tms_key_hash, shipment.customer_phone_hash
        ):
            conv.opted_out = True
            conv.state = ConversationState.OPTED_OUT.value
            conv.next_reminder_at = None
            conv.next_voice_at = None
            await session.commit()
            return

        if conv.state in _SKIP_SILENCE_STATES or conv.final_action in _CONFIRMABLE_ACTIONS:
            conv.next_reminder_at = None
            conv.next_voice_at = None
            await session.commit()
            return

        conv.state = ConversationState.VOICE_ESCALATED.value
        conv.next_reminder_at = None
        conv.next_voice_at = None

        session.add(
            TimelineEvent(
                shipment_id=shipment.id,
                tms_key_hash=conv.tms_key_hash,
                awb=conv.awb,
                conversation_id=conv.id,
                actor=TimelineActor.SYSTEM.value,
                event_type="voice_escalated",
                payload_masked={
                    "reason": "silence_after_reminder",
                    "reminder_count": conv.reminder_count,
                    "language": conv.language,
                },
            )
        )
        await session.commit()
        logger.info(
            "voice_escalated conv_id=%s awb=%s tms_key_hash=%s",
            conv.id,
            conv.awb,
            conv.tms_key_hash,
        )
