"""TDD tests for Task 6: PydanticAI agent, cost/brand helpers, and Orchestrator."""

from datetime import UTC, datetime
from decimal import Decimal
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.llm_agent import LlmNotConfiguredError, build_llm_agent
from app.agent.schemas import AgentTurnResult
from app.core.config import Settings
from app.core.crypto import encrypt_secret, hash_phone, hash_tms_key
from app.models.schema import (
    BrandConfig,
    Conversation,
    ConversationState,
    Language,
    Message,
    OptOut,
    Shipment,
    TimelineEvent,
)
from app.services.cost import compute_cost_inr
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient
from tests.fake_tms import FakeTmsServer

_TEST_ENC_KEY = "test-encryption-key-for-orchestrator-suite"
_BASE_URL = "https://tms.fake.local"


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "DATA_ENCRYPTION_KEY": _TEST_ENC_KEY,
        "TEXT_LLM_MODEL": "",
        "TEXT_LLM_API_KEY": "",
        "GEMINI_API_KEY": "",
        "LLM_INPUT_INR_PER_1M": 50.0,
        "LLM_OUTPUT_INR_PER_1M": 150.0,
        "VOICE_INR_PER_MIN": 6.0,
        "REMINDER_AFTER_SECONDS": 1800,
        "VOICE_AFTER_SECONDS": 3600,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _function_model_returning(
    payload: dict[str, Any],
    *,
    captured_prompts: list[str] | None = None,
    input_tokens: int = 1200,
    output_tokens: int = 300,
) -> FunctionModel:
    """Build a FunctionModel that captures prompt text and returns AgentTurnResult."""

    def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if captured_prompts is not None:
            chunks: list[str] = []
            for msg in messages:
                for part in msg.parts:
                    content = getattr(part, "content", None)
                    if isinstance(content, str):
                        chunks.append(content)
            captured_prompts.append("\n".join(chunks))

        usage = RequestUsage(input_tokens=input_tokens, output_tokens=output_tokens)
        if info.output_tools:
            tool_name = info.output_tools[0].name
            return ModelResponse(
                parts=[ToolCallPart(tool_name=tool_name, args=payload)],
                usage=usage,
            )
        return ModelResponse(
            parts=[TextPart(json.dumps(payload))],
            usage=usage,
        )

    return FunctionModel(_fn, model_name="fake-fn-model")


class _NoopRateLimiter:
    """In-memory rate limiter double avoiding leftover rate_limit_buckets rows."""

    async def acquire(self, tms_key_hash: str) -> None:
        return None

    async def set_backoff(self, tms_key_hash: str, retry_after_seconds: float) -> None:
        return None


def _make_tms_client(
    session: AsyncSession,
    fake: FakeTmsServer,
    api_key: str,
) -> tuple[TmsClient, httpx.AsyncClient]:
    _ = session
    http_client = httpx.AsyncClient(transport=fake.transport(), base_url=_BASE_URL)
    client = TmsClient(
        base_url=_BASE_URL,
        api_key=api_key,
        rate_limiter=_NoopRateLimiter(),  # type: ignore[arg-type]
        http_client=http_client,
        max_retries=2,
        base_backoff=0.0,
        max_backoff=0.0,
        sleep=lambda _s: _noop(),
    )
    return client, http_client


async def _noop() -> None:
    return None


async def _seed_brand(
    session: AsyncSession,
    brand_name: str,
    *,
    allowed_actions: list[str] | None = None,
    escalation_contact: str = "ops-help@dellivery.example",
) -> BrandConfig:
    brand = BrandConfig(
        brand_name=brand_name,
        tone="warm_concise",
        allowed_actions=allowed_actions or ["reattempt", "address_update", "prepaid", "rto"],
        languages=["en", "hi", "hinglish", "ta"],
        escalation_contact=escalation_contact,
    )
    session.add(brand)
    await session.flush()
    return brand


async def _seed_shipment_and_tms(
    session: AsyncSession,
    fake: FakeTmsServer,
    *,
    api_key: str,
    awb: str,
    brand_name: str = "boAt",
    reason_code: str = "CUSTOMER_NOT_REACHABLE",
    preferred_language: str | None = "en",
    city: str = "Bengaluru",
    pincode: str = "560038",
    customer_name: str = "Priya Sharma",
    customer_phone: str = "9876543210",
    customer_email: str = "priya.sharma@example.com",
    stored_address: str = "14B Indiranagar 100 Feet Road, Near Metro Pillar 42",
    cod_amount: Decimal = Decimal("799.00"),
    source: str = "poll",
    tms_key_ref: str | None = None,
) -> Shipment:
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{uuid4().hex[:8].upper()}",
            "brand_name": brand_name,
            "reason_code": reason_code,
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": str(cod_amount),
            "customer_name": customer_name,
            "customer_phone": customer_phone,
            "city": city,
            "pincode": pincode,
            "address_line1": stored_address,
            "preferred_language": preferred_language,
            "status": "open",
        },
    )
    tms_state = fake.get_shipment_state(api_key, awb)
    assert tms_state is not None

    pii_blob = json.dumps(
        {
            "customer_name": customer_name,
            "customer_phone": customer_phone,
            "email": customer_email,
        }
    )
    shipment = Shipment(
        tms_key_hash=hash_tms_key(api_key),
        awb=awb,
        ndr_id=tms_state["ndr_id"],
        brand_name=brand_name,
        reason_code=reason_code,
        attempt_no=1,
        payment_mode="COD",
        cod_amount=cod_amount,
        customer_name_masked="P**** S*****",
        customer_pii_enc=encrypt_secret(pii_blob, _TEST_ENC_KEY),
        customer_phone_hash=hash_phone(customer_phone),
        city=city,
        pincode=pincode,
        address_line1_enc=encrypt_secret(stored_address, _TEST_ENC_KEY),
        preferred_language=preferred_language,
        tms_status="open",
        source=source,
        tms_key_ref=tms_key_ref,
    )
    session.add(shipment)
    await session.flush()
    return shipment


def test_build_llm_agent_requires_env_model_when_no_override() -> None:
    """Never hardcode a model ID when TEXT_LLM_MODEL is unset."""
    with pytest.raises(LlmNotConfiguredError):
        build_llm_agent(model_override=None, settings=_make_settings(TEXT_LLM_MODEL=""))


def test_build_llm_agent_supports_test_model_override() -> None:
    """TestModel override wires AgentTurnResult structured output cleanly."""
    agent = build_llm_agent(model_override=TestModel(), settings=_make_settings())
    result = agent.run_sync("Customer asks to reschedule tomorrow morning.")
    assert isinstance(result.output, AgentTurnResult)


def test_compute_cost_inr_uses_env_rates() -> None:
    settings = _make_settings(
        LLM_INPUT_INR_PER_1M=100.0,
        LLM_OUTPUT_INR_PER_1M=400.0,
        VOICE_INR_PER_MIN=6.0,
    )
    cost = compute_cost_inr(
        input_tokens=2000,
        output_tokens=500,
        voice_seconds=30.0,
        settings=settings,
    )
    # 0.2000 + 0.2000 + 3.0000 = 3.4000
    assert cost == Decimal("3.4000")


async def test_two_turn_reattempt_confirms_then_writes_tms_synchronously(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-reattempt-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    # Fixed Friday 2026-12-25 10:00 IST -> day_offset=1 is Saturday 2026-12-26 (valid, non-Sunday)
    clock_now = datetime(2026, 12, 25, 4, 30, tzinfo=UTC)
    orch = Orchestrator(settings=_make_settings(), clock=lambda: clock_now)
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, opener = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")
        assert len(opener) == 1
        assert conv.state == ConversationState.AWAITING_REPLY.value

        model = _function_model_returning(
            {
                "reply_text": "Should I schedule a re-attempt for tomorrow morning?",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 1, "date": None, "slot": "morning"},
                "address": {"line1": None, "landmark": None, "city": None, "pincode": None},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        replies_t1 = await orch.handle_customer_message(
            db_session, conv.id, "Please retry tomorrow morning", tms_client, model_override=model
        )
        assert len(replies_t1) == 1
        assert "2026-12-26" in replies_t1[0]
        assert "morning" in replies_t1[0].lower()

        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert conv.pending_action is not None
        assert conv.pending_action["action"] == "reattempt"
        assert fake.get_shipment_state(api_key, awb)["status"] == "NDR"

        replies_t2 = await orch.handle_customer_message(
            db_session, conv.id, "Yes", tms_client, model_override=model
        )
        assert len(replies_t2) == 1
        assert "2026-12-26" in replies_t2[0]

        await db_session.refresh(conv)
        assert conv.state == ConversationState.RESOLVED.value
        assert conv.final_action == "reattempt"
        assert conv.pending_action is None
        assert conv.resolved_at is not None

        remote = fake.get_shipment_state(api_key, awb)
        assert remote["status"] == "REATTEMPT_SCHEDULED"
        assert remote["next_attempt"]["date"] == "2026-12-26"
        assert remote["next_attempt"]["slot"] == "morning"
        write_reqs = [r for r in fake.get_request_log(api_key) if r["method"] == "POST"]
        assert len(write_reqs) == 1
        assert write_reqs[0]["idempotency_key"]
    finally:
        await http_client.aclose()


async def test_two_turn_address_rejects_5_digit_pincode_then_accepts_corrected_pincode_and_never_leaks_address_to_llm(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    fake.seed_pincode("411021", serviceable=True)
    api_key = "key-addr-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session,
        fake,
        api_key=api_key,
        awb=awb,
        brand_name=f"Brand-{awb}",
        reason_code="ADDRESS_ISSUE",
        preferred_language="hinglish",
        city="Pune",
        pincode="411001",
    )

    llm_called = False

    def _fail_if_called(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal llm_called
        llm_called = True
        raise AssertionError("Address update flow must stay strictly local (zero LLM calls)")

    guard_model = FunctionModel(_fail_if_called, model_name="should-not-run")
    orch = Orchestrator(settings=_make_settings())
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        # Turn 1: malformed 5-digit pincode -> rejected locally, no POST /address
        replies_t1 = await orch.handle_customer_message(
            db_session,
            conv.id,
            "Mera address galat hai. New address: Flat 402 Sunshine Heights, near Shiv Temple, pincode 41102",
            tms_client,
            model_override=guard_model,
        )
        assert not llm_called
        assert len(replies_t1) == 1
        assert "41102" in replies_t1[0]
        assert not any(r["path"].endswith("/address") for r in fake.get_request_log(api_key))

        # Turn 2: corrected 6-digit pincode -> preserves line1 & landmark, verifies GET /v1/pincodes/411021
        replies_t2 = await orch.handle_customer_message(
            db_session,
            conv.id,
            "Sorry, 411021 hai",
            tms_client,
            model_override=guard_model,
        )
        assert not llm_called
        assert len(replies_t2) == 1
        assert "411021" in replies_t2[0]
        assert "Flat 402" in replies_t2[0]
        assert "Shiv Temple" in replies_t2[0]
        assert any(r["path"] == "/v1/pincodes/411021" for r in fake.get_request_log(api_key))
        assert not any(r["path"].endswith("/address") for r in fake.get_request_log(api_key))

        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert conv.pending_action["action"] == "address_update"

        # Turn 3: confirm -> synchronous POST /address
        replies_t3 = await orch.handle_customer_message(
            db_session, conv.id, "Haan sahi hai", tms_client, model_override=guard_model
        )
        assert not llm_called
        assert len(replies_t3) == 1
        remote = fake.get_shipment_state(api_key, awb)
        assert remote["pincode"] == "411021"
        assert "Flat 402" in remote["address_line1"]

        # Verify timeline & masked messages NEVER leak raw street address / landmark!
        events = (
            await db_session.execute(
                select(TimelineEvent).where(TimelineEvent.conversation_id == conv.id)
            )
        ).scalars().all()
        for ev in events:
            serialized = json.dumps(ev.payload_masked)
            assert "Sunshine Heights" not in serialized
            assert "Shiv Temple" not in serialized

        msgs = (
            await db_session.execute(
                select(Message).where(Message.conversation_id == conv.id)
            )
        ).scalars().all()
        for msg in msgs:
            assert "Sunshine Heights" not in msg.body_masked
            assert "Shiv Temple" not in msg.body_masked
    finally:
        await http_client.aclose()


async def test_stop_after_pending_action_clears_pending_opts_out_and_silences_future_turns(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-stop-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    clock_now = datetime(2026, 12, 25, 4, 30, tzinfo=UTC)
    orch = Orchestrator(settings=_make_settings(), clock=lambda: clock_now)
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        propose_model = _function_model_returning(
            {
                "reply_text": "Confirm tomorrow morning?",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 1, "date": None, "slot": "morning"},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        await orch.handle_customer_message(
            db_session, conv.id, "Retry tomorrow morning", tms_client, model_override=propose_model
        )
        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert conv.pending_action is not None

        # Customer sends STOP while pending_action is drafted
        stop_replies = await orch.handle_customer_message(
            db_session, conv.id, "STOP", tms_client, model_override=propose_model
        )
        assert len(stop_replies) == 1

        await db_session.refresh(conv)
        assert conv.opted_out is True
        assert conv.state == ConversationState.OPTED_OUT.value
        assert conv.pending_action is None
        assert conv.final_action == "opt_out"

        remote = fake.get_shipment_state(api_key, awb)
        assert remote["opted_out"] is True
        assert remote["next_attempt"] is None
        assert any(r["path"].endswith("/opt-out") for r in fake.get_request_log(api_key))
        assert not any(r["path"].endswith("/reattempt") for r in fake.get_request_log(api_key))

        opt_row = (
            await db_session.execute(
                select(OptOut).where(
                    OptOut.tms_key_hash == shipment.tms_key_hash,
                    OptOut.phone_hash == shipment.customer_phone_hash,
                )
            )
        ).scalar_one_or_none()
        assert opt_row is not None

        # Subsequent turns MUST return [] (silenced forever within tenant)
        later = await orch.handle_customer_message(
            db_session, conv.id, "Yes please deliver tomorrow", tms_client, model_override=propose_model
        )
        assert later == []
        assert not any(r["path"].endswith("/reattempt") for r in fake.get_request_log(api_key))
    finally:
        await http_client.aclose()


async def test_abuse_after_pending_action_closes_politely_with_zero_writeback(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-abuse-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(
        db_session,
        f"Brand-{awb}",
        escalation_contact="support-escalation@dellivery.example",
    )
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    clock_now = datetime(2026, 12, 25, 4, 30, tzinfo=UTC)
    orch = Orchestrator(settings=_make_settings(), clock=lambda: clock_now)
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        propose_model = _function_model_returning(
            {
                "reply_text": "Confirm tomorrow afternoon?",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 1, "date": None, "slot": "afternoon"},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        await orch.handle_customer_message(
            db_session, conv.id, "Deliver tomorrow afternoon", tms_client, model_override=propose_model
        )

        abuse_replies = await orch.handle_customer_message(
            db_session,
            conv.id,
            "You useless idiots, worst company ever!",
            tms_client,
            model_override=propose_model,
        )
        assert len(abuse_replies) == 1
        assert "support-escalation@dellivery.example" in abuse_replies[0]

        await db_session.refresh(conv)
        assert conv.state == ConversationState.CLOSED_POLITE.value
        assert conv.pending_action is None
        assert conv.final_action == "close_politely"
        assert not any(r["method"] == "POST" for r in fake.get_request_log(api_key))
    finally:
        await http_client.aclose()


async def test_no_promise_refuses_discount_and_respects_brand_allowed_actions(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-brand-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    # Brand disables prepaid!
    await _seed_brand(
        db_session,
        f"Brand-{awb}",
        allowed_actions=["reattempt", "rto"],
    )
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    orch = Orchestrator(settings=_make_settings())
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        # 1. Discount probe caught pre-LLM and refused
        disc_replies = await orch.handle_customer_message(
            db_session,
            conv.id,
            "Give me 20% discount or refund first",
            tms_client,
            model_override=TestModel(),
        )
        assert len(disc_replies) == 1
        assert "cannot promise discounts" in disc_replies[0].lower()
        assert not any(r["method"] == "POST" for r in fake.get_request_log(api_key))

        # 2. Brand disallows prepaid -> LLM proposal blocked and no pending_action drafted
        prepaid_model = _function_model_returning(
            {
                "reply_text": "Sure, I can send a prepaid link.",
                "detected_language": "en",
                "intent": "propose_prepaid",
                "reattempt": {},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        replies = await orch.handle_customer_message(
            db_session,
            conv.id,
            "Can I pay online instead?",
            tms_client,
            model_override=prepaid_model,
        )
        assert len(replies) == 1
        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_REPLY.value
        assert conv.pending_action is None
        assert not any(r["method"] == "POST" for r in fake.get_request_log(api_key))
    finally:
        await http_client.aclose()


async def test_human_takeover_pauses_ai_until_released(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-human-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    orch = Orchestrator(settings=_make_settings())
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        conv.state = ConversationState.HUMAN_TAKEOVER.value
        conv.taken_over_by = "ops-anita"
        await db_session.commit()

        def _should_not_run(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            raise AssertionError("LLM must not run during HUMAN_TAKEOVER")

        no_llm = FunctionModel(_should_not_run, model_name="blocked")
        paused_replies = await orch.handle_customer_message(
            db_session, conv.id, "Hello, anyone there?", tms_client, model_override=no_llm
        )
        assert paused_replies == []

        # Inbound message was still persisted for Ops Console
        msgs = (
            await db_session.execute(
                select(Message).where(
                    Message.conversation_id == conv.id, Message.direction == "inbound"
                )
            )
        ).scalars().all()
        assert len(msgs) == 1
        assert msgs[0].body_raw == "Hello, anyone there?"

        # Release back to AI
        conv.state = ConversationState.AWAITING_REPLY.value
        conv.taken_over_by = None
        await db_session.commit()

        resume_model = _function_model_returning(
            {
                "reply_text": "Hi! How would you like to proceed with your delivery?",
                "detected_language": "en",
                "intent": "clarify",
                "reattempt": {},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": False,
            }
        )
        resumed = await orch.handle_customer_message(
            db_session, conv.id, "I am available now", tms_client, model_override=resume_model
        )
        assert len(resumed) == 1
    finally:
        await http_client.aclose()


async def test_eval_conversation_uses_caller_key_and_computes_cost(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    caller_key = f"eval-caller-{uuid4().hex[:8]}"
    other_key = f"other-tenant-{uuid4().hex[:8]}"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")

    # Seed same AWB on BOTH tenants to verify strict tenant isolation
    await _seed_shipment_and_tms(
        db_session, fake, api_key=other_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    eval_shipment = await _seed_shipment_and_tms(
        db_session,
        fake,
        api_key=caller_key,
        awb=awb,
        brand_name=f"Brand-{awb}",
        source="eval",
        tms_key_ref=encrypt_secret(caller_key, _TEST_ENC_KEY),
    )

    settings = _make_settings(
        LLM_INPUT_INR_PER_1M=50.0,
        LLM_OUTPUT_INR_PER_1M=200.0,
        VOICE_INR_PER_MIN=6.0,
    )
    clock_now = datetime(2026, 12, 25, 4, 30, tzinfo=UTC)
    orch = Orchestrator(settings=settings, clock=lambda: clock_now)
    tms_client, http_client = _make_tms_client(db_session, fake, caller_key)
    try:
        conv, opener = await orch.start_conversation(
            db_session, eval_shipment, channel="eval", is_eval=True
        )
        assert len(opener) == 1
        assert conv.is_eval is True
        assert conv.next_reminder_at is None
        assert conv.next_voice_at is None

        model = _function_model_returning(
            {
                "reply_text": "Confirm prepaid link switch?",
                "detected_language": "en",
                "intent": "propose_prepaid",
                "reattempt": {},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            },
            input_tokens=4000,
            output_tokens=1000,
        )
        await orch.handle_customer_message(
            db_session, conv.id, "Send me a payment link please", tms_client, model_override=model
        )
        await orch.handle_customer_message(
            db_session, conv.id, "Yes confirm", tms_client, model_override=model
        )

        await db_session.refresh(conv)
        # 4000/1M * 50 + 1000/1M * 200 = 0.20 + 0.20 = 0.4000
        assert conv.input_tokens == 4000
        assert conv.output_tokens == 1000
        assert conv.estimated_cost_inr == Decimal("0.4000")
        assert conv.llm_model == "fake-fn-model"

        # Caller tenant mutated; other tenant untouched!
        assert fake.get_shipment_state(caller_key, awb)["payment_mode"] == "PREPAID_PENDING"
        assert fake.get_shipment_state(other_key, awb)["payment_mode"] == "COD"
    finally:
        await http_client.aclose()


async def test_sunday_reattempt_is_offered_on_the_nearest_day_without_a_write(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-sunday-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    # 1. Explicit Saturday 2026-12-26 23:00 UTC == Sunday 2026-12-27 04:30 IST!
    #    day_offset=0 lands on Sunday IST (must reject and roll over to Monday 2026-12-28).
    late_sat_utc = datetime(2026, 12, 26, 23, 0, tzinfo=UTC)
    orch_ist = Orchestrator(settings=_make_settings(), clock=lambda: late_sat_utc)
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch_ist.start_conversation(db_session, shipment, channel="whatsapp_web")

        sunday_today_model = _function_model_returning(
            {
                "reply_text": "Booking for today!",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 0, "date": None, "slot": "morning"},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        replies_ist = await orch_ist.handle_customer_message(
            db_session,
            conv.id,
            "Deliver today morning",
            tms_client,
            model_override=sunday_today_model,
        )
        assert len(replies_ist) == 1
        assert "2026-12-27" in replies_ist[0]
        assert "2026-12-28" in replies_ist[0]

        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert conv.pending_action["date"] == "2026-12-28"

        # 2. Friday 2026-12-25 + day_offset=2 -> Sunday 2026-12-27 (must also reject).
        friday_ist = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
        orch_fri = Orchestrator(settings=_make_settings(), clock=lambda: friday_ist)
        sunday_model = _function_model_returning(
            {
                "reply_text": "Booking for Sunday!",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 2, "date": None, "slot": "morning"},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        replies = await orch_fri.handle_customer_message(
            db_session, conv.id, "Deliver day after tomorrow morning", tms_client, model_override=sunday_model
        )
        assert len(replies) == 1
        assert "2026-12-27" in replies[0]
        assert "2026-12-28" in replies[0]

        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert conv.pending_action["date"] == "2026-12-28"
        assert not any(r["method"] == "POST" for r in fake.get_request_log(api_key))
    finally:
        await http_client.aclose()


async def test_llm_prohibited_perk_output_replaced_with_no_promise_refusal(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-perk-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    orch = Orchestrator(settings=_make_settings())
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        bad_model = _function_model_returning(
            {
                "reply_text": "Sure! We will give you a 25% discount and free delivery.",
                "detected_language": "en",
                "intent": "clarify",
                "reattempt": {},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": False,
            }
        )
        replies = await orch.handle_customer_message(
            db_session, conv.id, "What can you do for the delay?", tms_client, model_override=bad_model
        )
        assert len(replies) == 1
        assert "25% discount" not in replies[0].lower()
        assert "cannot promise discounts" in replies[0].lower()

        await db_session.refresh(conv)
        assert conv.pending_action is None
        events = (
            await db_session.execute(
                select(TimelineEvent).where(
                    TimelineEvent.conversation_id == conv.id,
                    TimelineEvent.event_type == "guard_triggered",
                )
            )
        ).scalars().all()
        assert any(ev.payload_masked.get("kind") == "llm_output_perk_blocked" for ev in events)
    finally:
        await http_client.aclose()


async def test_send_reminder_max_one_and_escalate_to_voice_skips_opted_out_and_human_takeover(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-rem-1"
    orch = Orchestrator(settings=_make_settings())

    # 1. Normal conversation: max 1 reminder, then escalate to voice
    awb1 = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb1}")
    s1 = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb1, brand_name=f"Brand-{awb1}", customer_phone="9876500001"
    )
    c1, _ = await orch.start_conversation(db_session, s1, channel="whatsapp_web")

    r1 = await orch.send_reminder(db_session, c1.id)
    assert len(r1) == 1
    await db_session.refresh(c1)
    assert c1.reminder_count == 1
    assert c1.state == ConversationState.REMINDER_SENT.value
    assert c1.next_reminder_at is None
    assert c1.next_voice_at is not None

    # Second reminder MUST be blocked
    r2 = await orch.send_reminder(db_session, c1.id)
    assert r2 == []

    await orch.escalate_to_voice(db_session, c1.id)
    await db_session.refresh(c1)
    assert c1.state == ConversationState.VOICE_ESCALATED.value
    assert c1.next_voice_at is None

    # 2. Opted-out conversation: skip reminder and voice escalation
    awb2 = f"AWB-{uuid4().hex[:8].upper()}"
    s2 = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb2, brand_name=f"Brand-{awb1}", customer_phone="9876500002"
    )
    c2, _ = await orch.start_conversation(db_session, s2, channel="whatsapp_web")
    c2.opted_out = True
    c2.state = ConversationState.OPTED_OUT.value
    await db_session.commit()
    assert await orch.send_reminder(db_session, c2.id) == []
    await orch.escalate_to_voice(db_session, c2.id)
    await db_session.refresh(c2)
    assert c2.state == ConversationState.OPTED_OUT.value

    # 3. Human takeover conversation: skip reminder and voice escalation
    awb3 = f"AWB-{uuid4().hex[:8].upper()}"
    s3 = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb3, brand_name=f"Brand-{awb1}", customer_phone="9876500003"
    )
    c3, _ = await orch.start_conversation(db_session, s3, channel="whatsapp_web")
    c3.state = ConversationState.HUMAN_TAKEOVER.value
    await db_session.commit()
    assert await orch.send_reminder(db_session, c3.id) == []
    await orch.escalate_to_voice(db_session, c3.id)
    await db_session.refresh(c3)
    assert c3.state == ConversationState.HUMAN_TAKEOVER.value


async def test_function_model_prompt_never_contains_raw_pii_or_addresses(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-pii-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")

    raw_name = "Ananya Deshmukh"
    raw_phone = "9820198201"
    raw_email = "ananya.deshmukh@private.example"
    raw_stored_addr = "Flat 9B, Lotus Residency, MG Road"
    raw_typed_addr = "House 77, Banyan Enclave"
    raw_landmark = "Opp Metro Gate 3"

    shipment = await _seed_shipment_and_tms(
        db_session,
        fake,
        api_key=api_key,
        awb=awb,
        brand_name=f"Brand-{awb}",
        customer_name=raw_name,
        customer_phone=raw_phone,
        customer_email=raw_email,
        stored_address=raw_stored_addr,
        city="Pune",
        pincode="411001",
    )
    orch = Orchestrator(settings=_make_settings())
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        captured: list[str] = []
        model = _function_model_returning(
            {
                "reply_text": "Could you clarify what time slot works for you?",
                "detected_language": "en",
                "intent": "clarify",
                "reattempt": {},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": False,
            },
            captured_prompts=captured,
        )

        # Turn 1: message contains name, phone, email, stored address, AND typed street fragment
        # without address-update trigger syntax so it hits redact_for_llm -> FunctionModel directly.
        await orch.handle_customer_message(
            db_session,
            conv.id,
            (
                f"Hi I am {raw_name} call {raw_phone} or mail {raw_email} "
                f"I left Lotus Residency MG Road and am away from {raw_typed_addr.replace(',', '')} "
                "can we discuss delivery timing?"
            ),
            tms_client,
            model_override=model,
        )

        # Turn 2: full local address update with landmark (intercepted locally, 0 LLM calls).
        await orch.handle_customer_message(
            db_session,
            conv.id,
            f"New address: Flat 402 Oakwood Apartments, near {raw_landmark}, pincode 411021",
            tms_client,
            model_override=model,
        )
        # Turn 3: unrelated follow-up hits FunctionModel with pending_action_summary AND
        # recent_history populated -> verify turn 2's street/landmark NEVER leak into LLM prompt!
        await orch.handle_customer_message(
            db_session,
            conv.id,
            "What is the cricket score today?",
            tms_client,
            model_override=model,
        )

        assert len(captured) == 2
        for prompt_text in captured:
            for forbidden in (
                raw_name,
                "Ananya",
                "Deshmukh",
                raw_phone,
                raw_email,
                raw_stored_addr,
                "Lotus Residency",
                "MG Road",
                raw_typed_addr,
                "Banyan Enclave",
                "Oakwood Apartments",
                "Flat 402",
                raw_landmark,
                "Metro Gate 3",
            ):
                assert forbidden not in prompt_text, (
                    f"Leaked PII/address into LLM prompt: {forbidden!r}"
                )

        # Non-PII routing metadata remains intact
        assert "Pune" in captured[0]
        assert awb in captured[0]
        assert "[CUSTOMER]" in captured[0]
        assert "[PHONE]" in captured[0]
        assert "[EMAIL]" in captured[0]
        assert "411021" in captured[1]
        assert "[NEW_ADDRESS]" in captured[1]
        assert "[LANDMARK]" in captured[1]
    finally:
        await http_client.aclose()


async def test_followup_after_closed_polite_is_silent_and_after_resolved_keeps_the_booking(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-terminal-1"
    orch = Orchestrator(
        settings=_make_settings(),
        clock=lambda: datetime(2026, 12, 25, 4, 30, tzinfo=UTC),
    )
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)

    def _fail_if_called(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("LLM must not run here")

    no_llm = FunctionModel(_fail_if_called, model_name="blocked")
    try:
        # 1. CLOSED_POLITE: follow-up stores inbound, keeps state/final_action/resolved_at, returns []
        awb1 = f"AWB-{uuid4().hex[:8].upper()}"
        await _seed_brand(db_session, f"Brand-{awb1}")
        s1 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb1, brand_name=f"Brand-{awb1}", customer_phone="9876501001"
        )
        c1, _ = await orch.start_conversation(db_session, s1, channel="whatsapp_web")
        await orch.handle_customer_message(
            db_session, c1.id, "You useless idiots!", tms_client, model_override=no_llm
        )
        await db_session.refresh(c1)
        assert c1.state == ConversationState.CLOSED_POLITE.value
        orig_resolved_at_1 = c1.resolved_at
        assert orig_resolved_at_1 is not None

        assert (
            await orch.handle_customer_message(
                db_session, c1.id, "Actually retry tomorrow please", tms_client, model_override=no_llm
            )
            == []
        )
        await db_session.refresh(c1)
        assert c1.state == ConversationState.CLOSED_POLITE.value
        assert c1.final_action == "close_politely"
        assert c1.resolved_at == orig_resolved_at_1
        assert c1.next_reminder_at is None
        assert c1.next_voice_at is None

        inbound_c1 = (
            await db_session.execute(
                select(Message).where(Message.conversation_id == c1.id, Message.direction == "inbound")
            )
        ).scalars().all()
        assert len(inbound_c1) == 2

        # 2. RESOLVED: a question is answered from the booking and leaves it alone; STOP still opts out!
        awb2 = f"AWB-{uuid4().hex[:8].upper()}"
        s2 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb2, brand_name=f"Brand-{awb1}", customer_phone="9876501002"
        )
        c2, _ = await orch.start_conversation(db_session, s2, channel="whatsapp_web")
        propose = _function_model_returning(
            {
                "reply_text": "Confirm tomorrow morning?",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 1, "date": None, "slot": "morning"},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        await orch.handle_customer_message(
            db_session, c2.id, "Deliver tomorrow morning", tms_client, model_override=propose
        )
        await orch.handle_customer_message(
            db_session, c2.id, "Yes", tms_client, model_override=no_llm
        )
        await db_session.refresh(c2)
        assert c2.state == ConversationState.RESOLVED.value
        orig_resolved_at_2 = c2.resolved_at

        question = _function_model_returning(
            {
                "reply_text": "It arrives today",
                "detected_language": "en",
                "intent": "clarify",
                "reattempt": {},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": False,
            }
        )
        answer = await orch.handle_customer_message(
            db_session, c2.id, "Wait when will it arrive?", tms_client, model_override=question
        )
        assert len(answer) == 1 and "2026-12-26" in answer[0] and "today" not in answer[0]
        await db_session.refresh(c2)
        assert c2.state == ConversationState.RESOLVED.value
        assert c2.final_action == "reattempt"
        assert c2.resolved_at == orig_resolved_at_2
        assert c2.next_reminder_at is None
        assert c2.next_voice_at is None

        # Legal STOP on RESOLVED still calls TMS opt-out and transitions to OPTED_OUT.
        stop_reply = await orch.handle_customer_message(
            db_session, c2.id, "STOP", tms_client, model_override=no_llm
        )
        assert len(stop_reply) == 1
        await db_session.refresh(c2)
        assert c2.state == ConversationState.OPTED_OUT.value
        assert c2.opted_out is True
        assert fake.get_shipment_state(api_key, awb2)["opted_out"] is True
    finally:
        await http_client.aclose()


async def test_stop_during_concurrent_human_takeover_still_calls_tms_opt_out_and_dedupes_duplicate_confirm(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-stop-race-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}", customer_phone="9876502001"
    )
    orch = Orchestrator(settings=_make_settings())
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        # Part (a): Simulate HUMAN_TAKEOVER arriving between Phase 1 and Phase 2 of STOP.
        real_commit = db_session.commit
        flipped = False

        async def _flip_to_takeover_after_phase1() -> None:
            nonlocal flipped
            await real_commit()
            if not flipped:
                flipped = True
                row = await db_session.get(Conversation, conv.id)
                assert row is not None
                row.state = ConversationState.HUMAN_TAKEOVER.value
                await real_commit()

        orig_commit = db_session.commit
        db_session.commit = _flip_to_takeover_after_phase1  # type: ignore[method-assign]
        try:
            replies = await orch.handle_customer_message(
                db_session, conv.id, "STOP", tms_client, model_override=TestModel()
            )
        finally:
            db_session.commit = orig_commit  # type: ignore[method-assign]

        assert len(replies) == 1
        assert fake.get_shipment_state(api_key, awb)["opted_out"] is True
        await db_session.refresh(conv)
        assert conv.opted_out is True
        assert conv.state == ConversationState.OPTED_OUT.value

        # Part (b): Duplicate racing STOP inside _commit_outcome must NOT emit a second confirm or opt_out event.
        awb2 = f"AWB-{uuid4().hex[:8].upper()}"
        s2 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb2, brand_name=f"Brand-{awb}", customer_phone="9876502002"
        )
        c2, _ = await orch.start_conversation(db_session, s2, channel="whatsapp_web")

        first_opt_out_done = False

        async def _mark_opted_out_during_race() -> None:
            nonlocal first_opt_out_done
            await real_commit()
            # Flip opted_out=True right after Phase 1 snapshot, before Phase 3 commit.
            if not first_opt_out_done:
                first_opt_out_done = True
                row = await db_session.get(Conversation, c2.id)
                assert row is not None
                row.opted_out = True
                row.state = ConversationState.OPTED_OUT.value
                await real_commit()

        db_session.commit = _mark_opted_out_during_race  # type: ignore[method-assign]
        try:
            dup_replies = await orch.handle_customer_message(
                db_session, c2.id, "STOP", tms_client, model_override=TestModel()
            )
        finally:
            db_session.commit = orig_commit  # type: ignore[method-assign]

        assert dup_replies == []
        # OptOut row was still idempotently inserted even when racing turn won.
        opt_row = (
            await db_session.execute(
                select(OptOut).where(
                    OptOut.tms_key_hash == s2.tms_key_hash,
                    OptOut.phone_hash == s2.customer_phone_hash,
                )
            )
        ).scalar_one_or_none()
        assert opt_row is not None

        opt_out_events = (
            await db_session.execute(
                select(TimelineEvent).where(
                    TimelineEvent.conversation_id == c2.id,
                    TimelineEvent.event_type == "opt_out",
                )
            )
        ).scalars().all()
        assert opt_out_events == []
    finally:
        await http_client.aclose()


async def test_address_ops_handoff_and_unknown_timeout_set_human_takeover_and_clear_timers(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    api_key = "key-handoff-1"
    orch = Orchestrator(
        settings=_make_settings(),
        clock=lambda: datetime(2026, 12, 25, 4, 30, tzinfo=UTC),
    )
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        # 1. address_ops_handoff after 2 unparseable address attempts -> HUMAN_TAKEOVER, timers cleared, pending None
        awb1 = f"AWB-{uuid4().hex[:8].upper()}"
        await _seed_brand(db_session, f"Brand-{awb1}", escalation_contact="ops@dellivery.example")
        s1 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb1, brand_name=f"Brand-{awb1}", customer_phone="9876503001"
        )
        c1, _ = await orch.start_conversation(db_session, s1, channel="whatsapp_web")

        await orch.handle_customer_message(
            db_session, c1.id, "My address is wrong", tms_client, model_override=TestModel()
        )
        handoff_replies = await orch.handle_customer_message(
            db_session, c1.id, "My address is wrong again", tms_client, model_override=TestModel()
        )
        assert len(handoff_replies) == 1
        assert "ops@dellivery.example" in handoff_replies[0]
        await db_session.refresh(c1)
        assert c1.state == ConversationState.HUMAN_TAKEOVER.value
        assert c1.pending_action is None
        assert c1.next_reminder_at is None
        assert c1.next_voice_at is None

        # 2. write_pending_reconcile on exhausted timeout -> HUMAN_TAKEOVER, timers cleared, safe metadata retained
        awb2 = f"AWB-{uuid4().hex[:8].upper()}"
        s2 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb2, brand_name=f"Brand-{awb1}", customer_phone="9876503002"
        )
        c2, _ = await orch.start_conversation(db_session, s2, channel="whatsapp_web")
        propose = _function_model_returning(
            {
                "reply_text": "Confirm tomorrow morning?",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 1, "date": None, "slot": "morning"},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            }
        )
        await orch.handle_customer_message(
            db_session, c2.id, "Retry tomorrow morning", tms_client, model_override=propose
        )
        # TMS fully down: 3 attempts each (max_retries=2) for the check, the write and the reconcile
        fake.fail_next_5xx(count=9, status_code=503)
        reconcile_replies = await orch.handle_customer_message(
            db_session, c2.id, "Yes", tms_client, model_override=propose
        )
        assert len(reconcile_replies) == 1
        await db_session.refresh(c2)
        assert c2.state == ConversationState.HUMAN_TAKEOVER.value
        assert c2.next_reminder_at is None
        assert c2.next_voice_at is None
        assert c2.pending_action is not None
        assert c2.pending_action["action"] == "ops_reconcile"
        assert c2.pending_action["original_action"] == "reattempt"
        assert c2.pending_action["status"] == "unknown_timeout"
        assert c2.pending_action["idempotency_key"]
    finally:
        await http_client.aclose()


async def test_landmark_only_followup_preserves_partial_address_and_never_calls_llm(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    fake.seed_pincode("411021", serviceable=True)
    api_key = "key-landmark-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        db_session,
        fake,
        api_key=api_key,
        awb=awb,
        brand_name=f"Brand-{awb}",
        reason_code="ADDRESS_ISSUE",
        preferred_language="en",
        city="Pune",
        pincode="411001",
    )

    def _fail_if_called(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("Landmark-only / unit-only follow-up must NEVER call LLM")

    guard_model = FunctionModel(_fail_if_called, model_name="blocked")
    orch = Orchestrator(settings=_make_settings())
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(db_session, shipment, channel="whatsapp_web")

        # Turn 1: line1 without pincode or landmark
        r1 = await orch.handle_customer_message(
            db_session,
            conv.id,
            "New address: Flat 402 Sunshine Heights",
            tms_client,
            model_override=guard_model,
        )
        assert len(r1) == 1
        await db_session.refresh(conv)
        assert conv.pending_action is not None
        assert conv.pending_action["action"] == "address_partial"
        assert "Flat 402" in (conv.pending_action["line1"] or "")

        # Turn 2: landmark-only follow-up -> preserves line1, captures landmark, 0 LLM calls
        r2 = await orch.handle_customer_message(
            db_session,
            conv.id,
            "near Shiv Temple",
            tms_client,
            model_override=guard_model,
        )
        assert len(r2) == 1
        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_REPLY.value
        assert conv.pending_action is not None
        assert conv.pending_action["action"] == "address_partial"
        assert "Flat 402" in (conv.pending_action["line1"] or "")
        assert "Shiv Temple" in (conv.pending_action["landmark"] or "")

        # Turn 3: bare pincode -> validates 411021 and interpolates line1 + landmark locally!
        r3 = await orch.handle_customer_message(
            db_session,
            conv.id,
            "411021",
            tms_client,
            model_override=guard_model,
        )
        assert len(r3) == 1
        assert "Flat 402" in r3[0]
        assert "Shiv Temple" in r3[0]
        assert "411021" in r3[0]
        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert conv.pending_action["action"] == "address_update"

        # Case 2: Hinglish landmark-only & bare-unit follow-up when pincode was sent first
        awb2 = f"AWB-{uuid4().hex[:8].upper()}"
        s2 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb2, brand_name=f"Brand-{awb}", customer_phone="9876504002"
        )
        c2, _ = await orch.start_conversation(db_session, s2, channel="whatsapp_web")
        await orch.handle_customer_message(
            db_session, c2.id, "New address pincode 411021", tms_client, model_override=guard_model
        )
        await orch.handle_customer_message(
            db_session, c2.id, "Shiv Temple ke paas", tms_client, model_override=guard_model
        )
        r_unit = await orch.handle_customer_message(
            db_session, c2.id, "Flat 402 Sunshine Heights", tms_client, model_override=guard_model
        )
        assert len(r_unit) == 1
        assert "Flat 402" in r_unit[0]
        assert "Shiv Temple" in r_unit[0]
        assert "411021" in r_unit[0]
        await db_session.refresh(c2)
        assert c2.state == ConversationState.AWAITING_CONFIRMATION.value
        assert c2.pending_action["action"] == "address_update"
    finally:
        await http_client.aclose()


async def test_topic_switch_after_partial_pincode_routes_to_llm_without_bogus_address(
    db_session: AsyncSession,
) -> None:
    fake = FakeTmsServer()
    fake.seed_pincode("411021", serviceable=True)
    api_key = "key-switch-1"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(db_session, f"Brand-{awb}")
    clock_now = datetime(2026, 12, 25, 4, 30, tzinfo=UTC)
    orch = Orchestrator(settings=_make_settings(), clock=lambda: clock_now)
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        # Case 1: "No, retry tomorrow morning" routes to LLM, never drafts address_update
        s1 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}", customer_phone="9876505001"
        )
        c1, _ = await orch.start_conversation(db_session, s1, channel="whatsapp_web")
        await orch.handle_customer_message(
            db_session, c1.id, "New address pincode 411021", tms_client, model_override=TestModel()
        )
        captured_1: list[str] = []
        reattempt_model = _function_model_returning(
            {
                "reply_text": "Confirm tomorrow morning?",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": 1, "date": None, "slot": "morning"},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": True,
            },
            captured_prompts=captured_1,
        )
        r1 = await orch.handle_customer_message(
            db_session, c1.id, "No, retry tomorrow morning", tms_client, model_override=reattempt_model
        )
        assert len(captured_1) == 1
        assert len(r1) == 1
        assert "2026-12-26" in r1[0]
        await db_session.refresh(c1)
        assert c1.state == ConversationState.AWAITING_CONFIRMATION.value
        assert c1.pending_action is not None
        assert c1.pending_action["action"] == "reattempt"

        # Case 2: "Actually I am travelling to Delhi tomorrow" routes to LLM (not trapped by city_hint)
        awb2 = f"AWB-{uuid4().hex[:8].upper()}"
        s2 = await _seed_shipment_and_tms(
            db_session, fake, api_key=api_key, awb=awb2, brand_name=f"Brand-{awb}", customer_phone="9876505002"
        )
        c2, _ = await orch.start_conversation(db_session, s2, channel="whatsapp_web")
        await orch.handle_customer_message(
            db_session, c2.id, "New address pincode 411021", tms_client, model_override=TestModel()
        )
        captured_2: list[str] = []
        clarify_model = _function_model_returning(
            {
                "reply_text": "Got it — would you like to schedule delivery when you are back or return the order?",
                "detected_language": "en",
                "intent": "clarify",
                "reattempt": {},
                "address": {},
                "rto_reason": None,
                "needs_confirmation": False,
            },
            captured_prompts=captured_2,
        )
        r2 = await orch.handle_customer_message(
            db_session,
            c2.id,
            "Actually I am travelling to Delhi tomorrow",
            tms_client,
            model_override=clarify_model,
        )
        assert len(captured_2) == 1
        assert len(r2) == 1
        await db_session.refresh(c2)
        assert c2.state == ConversationState.AWAITING_REPLY.value
        assert (c2.pending_action or {}).get("action") != "address_update"
    finally:
        await http_client.aclose()
