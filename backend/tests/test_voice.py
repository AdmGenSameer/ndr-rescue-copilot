"""TDD tests for Task 9: Gemini Live outbound voice bridge and PSTN adapter boundary."""

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.websockets import WebSocketDisconnect

from app.agent.validators import IST
from app.core.config import Settings, get_settings
from app.core.crypto import encrypt_secret, hash_phone, hash_tms_key
from app.core.db import get_db
from app.models.schema import (
    BrandConfig,
    Conversation,
    ConversationState,
    Message,
    OptOut,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.models.seed import seed_default_brands
from app.tms.client import TmsClient
from app.tms.rate_limiter import PostgresRateLimiter
from tests.fake_tms import FakeTmsServer

_TEST_ENC_KEY = "test-encryption-key-for-voice-suite"
_BASE_URL = "https://tms.fake.local"


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "DATA_ENCRYPTION_KEY": _TEST_ENC_KEY,
        "TMS_BASE_URL": _BASE_URL,
        "TMS_API_KEY": "",
        "TMS_RATE_LIMIT_RPM": 28,
        "TEXT_LLM_MODEL": "",
        "TEXT_LLM_API_KEY": "",
        "GEMINI_API_KEY": "",
        "VOICE_LIVE_MODEL": "",
        "LLM_INPUT_INR_PER_1M": 50.0,
        "LLM_OUTPUT_INR_PER_1M": 150.0,
        "VOICE_INR_PER_MIN": 6.0,
        "OPS_API_TOKEN": "",
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _build_tms_factory(fake_tms: FakeTmsServer, db_engine: AsyncEngine) -> Any:
    session_factory = async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)
    limiter = PostgresRateLimiter(session_factory, rpm=28, burst=28.0)

    def _factory(api_key: str) -> TmsClient:
        http_client = httpx.AsyncClient(
            transport=fake_tms.transport(),
            base_url=_BASE_URL,
        )
        client = TmsClient(
            base_url=_BASE_URL,
            api_key=api_key,
            rate_limiter=limiter,
            http_client=http_client,
            max_retries=2,
            base_backoff=0.01,
            max_backoff=0.05,
        )
        client._owns_client = True
        return client

    return _factory


def _make_nullpool_factory() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(get_settings().DATABASE_URL, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


def _override_db_factory(app: Any, factory: async_sessionmaker[AsyncSession]) -> None:
    async def _get_test_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _get_test_db


async def _cleanup_tenant(factory: async_sessionmaker[AsyncSession], tenant_hash: str) -> None:
    async with factory() as session:
        await session.execute(delete(OptOut).where(OptOut.tms_key_hash == tenant_hash))
        await session.execute(delete(Shipment).where(Shipment.tms_key_hash == tenant_hash))
        await session.commit()


async def _seed_voice_fixture(
    db_session: AsyncSession,
    *,
    api_key: str,
    phone: str = "+919876543210",
    name: str = "Aarav Deshmukh",
    address: str = "Flat 402, Lotus Residency, Baner Road",
    email: str = "aarav.deshmukh@example.com",
    city: str = "Pune",
    pincode: str = "411045",
    state: str = ConversationState.VOICE_ESCALATED.value,
    opted_out: bool = False,
    language: str = "hinglish",
    item_summary: str = "boAt Airdopes 141",
) -> tuple[Shipment, Conversation, BrandConfig]:
    await seed_default_brands(db_session)
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-VOICE-{uuid4().hex[:8].upper()}"
    shipment = Shipment(
        tms_key_hash=tenant_hash,
        awb=awb,
        ndr_id=f"NDR-{awb}",
        brand_name="boAt",
        reason_code="CUSTOMER_NOT_REACHABLE",
        attempt_no=2,
        payment_mode="COD",
        cod_amount=Decimal("1499.00"),
        customer_name_masked="A*** D***",
        customer_pii_enc=encrypt_secret(
            f'{{"customer_name": "{name}", "phone": "{phone}", "email": "{email}"}}',
            _TEST_ENC_KEY,
        ),
        customer_phone_hash=hash_phone(phone),
        city=city,
        pincode=pincode,
        address_line1_enc=encrypt_secret(address, _TEST_ENC_KEY),
        preferred_language=language,
        item_summary=item_summary,
        tms_status="open",
        source="poll",
        tms_key_ref=encrypt_secret(api_key, _TEST_ENC_KEY),
    )
    db_session.add(shipment)
    await db_session.flush()

    conv = Conversation(
        shipment_id=shipment.id,
        tms_key_hash=tenant_hash,
        awb=awb,
        state=state,
        channel="voice_live",
        language=language,
        is_eval=False,
        opted_out=opted_out,
        input_tokens=0,
        output_tokens=0,
        voice_seconds=0,
    )
    db_session.add(conv)
    await db_session.commit()

    brand = (
        await db_session.execute(select(BrandConfig).where(BrandConfig.brand_name == "boAt"))
    ).scalar_one()
    return shipment, conv, brand


async def test_voice_system_instruction_contains_zero_pii(db_session: AsyncSession) -> None:
    """Option A: system instruction includes safe metadata only, zero phone/name/email/street."""
    from app.voice.gemini_live import build_masked_voice_system_instruction

    api_key = f"dlv_voice_pii_{uuid4().hex[:8]}"
    shipment, conv, brand = await _seed_voice_fixture(
        db_session,
        api_key=api_key,
        name="Rohan Kulkarni",
        phone="+919822334455",
        email="rohan.kulkarni@secretmail.in",
        address="House 19, Shanti Nagar, Near SBI ATM",
        item_summary="boAt Rockerz 255 call +919822334455 or rohan.kulkarni@secretmail.in",
    )

    instruction = build_masked_voice_system_instruction(shipment, conv, brand)

    # Safe metadata must be present.
    assert "boAt" in instruction
    assert "CUSTOMER_NOT_REACHABLE" in instruction
    assert "hinglish" in instruction
    assert "1499" in instruction
    assert "Pune" in instruction
    assert "Sunday" in instruction
    assert "confirm_and_write_tms" in instruction
    assert "discount" in instruction.lower()

    # Zero PII must appear anywhere in the instruction.
    lower = instruction.lower()
    for secret in (
        "rohan",
        "kulkarni",
        "9822334455",
        "secretmail.in",
        "house 19",
        "shanti nagar",
        "sbi atm",
        "a*** d***",
        shipment.address_line1_enc or "__none__",
        shipment.customer_pii_enc or "__none__",
    ):
        assert secret not in lower, f"Leaked PII fragment {secret!r} into voice instruction"


async def test_voice_ws_rejects_opted_out_conversation_and_unauthenticated_when_token_set() -> None:
    """/ws/voice rejects unauthenticated upgrades when OPS_API_TOKEN is set and opted-out rows."""
    from app.main import create_app

    api_key = f"dlv_voice_auth_{uuid4().hex[:8]}"
    tenant_hash = hash_tms_key(api_key)
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    engine, factory = _make_nullpool_factory()
    try:
        async with factory() as session:
            _, active_conv, _ = await _seed_voice_fixture(
                session, api_key=api_key, opted_out=False, state=ConversationState.VOICE_ESCALATED.value
            )
            _, opted_conv, _ = await _seed_voice_fixture(
                session,
                api_key=api_key,
                phone="+919811002200",
                opted_out=True,
                state=ConversationState.OPTED_OUT.value,
            )
            table_opt_ship, table_opt_conv, _ = await _seed_voice_fixture(
                session,
                api_key=api_key,
                phone="+919811003300",
                opted_out=False,
                state=ConversationState.AWAITING_REPLY.value,
            )
            session.add(
                OptOut(
                    tms_key_hash=table_opt_ship.tms_key_hash,
                    phone_hash=table_opt_ship.customer_phone_hash,
                    awb=table_opt_ship.awb,
                    reason="customer_opt_out",
                )
            )
            await session.commit()

        settings = _make_settings(OPS_API_TOKEN="super-secret-ops-token")
        app = create_app(
            tms_client_factory=_build_tms_factory(fake_tms, engine),
            settings_override=settings,
        )
        _override_db_factory(app, factory)

        with TestClient(app) as client:
            # 1. Missing auth header/cookie -> closed with 1008.
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(f"/ws/voice/{active_conv.id}"):
                    pass
            assert exc_info.value.code == 1008

            # 2. Wrong bearer token -> closed with 1008.
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(
                    f"/ws/voice/{active_conv.id}",
                    headers={"Authorization": "Bearer wrong-token"},
                ):
                    pass
            assert exc_info.value.code == 1008

            # 3. Authenticated but opted_out flag is True -> closed with 1008.
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(
                    f"/ws/voice/{opted_conv.id}",
                    headers={"Authorization": "Bearer super-secret-ops-token"},
                ):
                    pass
            assert exc_info.value.code == 1008

            # 4. Authenticated but phone_hash present in tenant opt_outs table -> closed with 1008.
            with pytest.raises(WebSocketDisconnect) as exc_info:
                with client.websocket_connect(
                    f"/ws/voice/{table_opt_conv.id}",
                    headers={"Authorization": "Bearer super-secret-ops-token"},
                ):
                    pass
            assert exc_info.value.code == 1008
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_voice_ws_reports_unconfigured_cleanly_without_api_key() -> None:
    """When GEMINI_API_KEY or VOICE_LIVE_MODEL is blank, WS emits voice_not_configured JSON and closes cleanly."""
    from app.main import create_app

    api_key = f"dlv_voice_nocfg_{uuid4().hex[:8]}"
    tenant_hash = hash_tms_key(api_key)
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    engine, factory = _make_nullpool_factory()
    try:
        async with factory() as session:
            _, conv, _ = await _seed_voice_fixture(session, api_key=api_key)
            conv_id = conv.id

        settings = _make_settings(
            OPS_API_TOKEN="ops-tok",
            GEMINI_API_KEY="",
            VOICE_LIVE_MODEL="",
        )
        app = create_app(
            tms_client_factory=_build_tms_factory(fake_tms, engine),
            settings_override=settings,
        )
        _override_db_factory(app, factory)

        with TestClient(app) as client:
            with client.websocket_connect(
                f"/ws/voice/{conv_id}",
                headers={"Authorization": "Bearer ops-tok"},
            ) as ws:
                payload = ws.receive_json()
                assert payload["type"] == "error"
                assert payload["code"] == "voice_not_configured"
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_text()

        async with factory() as session:
            refreshed = await session.get(Conversation, conv_id)
            assert refreshed is not None
            assert refreshed.voice_seconds == 0
            assert refreshed.estimated_cost_inr == Decimal("0.0000")

            events = (
                await session.execute(
                    select(TimelineEvent).where(TimelineEvent.conversation_id == conv_id)
                )
            ).scalars().all()
            assert not any(e.event_type == "voice_call_started" for e in events)
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_voice_tool_confirm_writes_tms_idempotently_and_logs_cost(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """VoiceToolExecutor executes two-turn confirm, writes TMS idempotently, masks transcripts, and computes cost."""
    from app.voice.gemini_live import VoiceToolExecutor, persist_voice_session_end

    api_key = f"dlv_voice_tool_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "city": "Pune",
            "pincode": "411045",
            "status": "open",
        },
    )

    # Pick a fixed Thursday UTC instant so +1 day (Friday) is valid non-Sunday IST.
    fixed_now = datetime(2026, 12, 24, 6, 0, 0, tzinfo=UTC)
    target_date = (fixed_now.astimezone(IST).date() + timedelta(days=1)).isoformat()

    settings = _make_settings(VOICE_INR_PER_MIN=6.0)
    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=settings,
            clock=lambda: fixed_now,
        )

        # Calling confirm before propose must fail safely.
        early = await executor.confirm_and_write_tms()
        assert early["ok"] is False

        # Step 1: check pincode via tool.
        pin_res = await executor.check_pincode("411045")
        assert pin_res["ok"] is True
        assert pin_res["serviceable"] is True

        # Step 2: propose reattempt.
        prop_res = await executor.propose_outcome(
            action="reattempt",
            date=target_date,
            slot="morning",
        )
        assert prop_res["ok"] is True
        assert prop_res["awaiting_confirmation"] is True
        await db_session.refresh(conv)
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value

        # Step 3: confirm and write TMS synchronously.
        executor.note_agent_speech()
        executor.note_customer_turn("yes")
        confirm_res = await executor.confirm_and_write_tms()
        assert confirm_res["ok"] is True
        assert confirm_res["action"] == "reattempt"
        assert confirm_res["status"] == ConversationState.RESOLVED.value

        # Calling confirm a second time is rejected because pending_action is cleared.
        second = await executor.confirm_and_write_tms()
        assert second["ok"] is False

        # Verify TMS received exactly 1 reattempt write with an Idempotency-Key.
        writes = [
            r
            for r in fake_tms.get_request_log(api_key)
            if r["method"] == "POST" and "/reattempt" in r["path"]
        ]
        assert len(writes) == 1
        assert writes[0]["idempotency_key"]

        # Verify voice cost & masked transcript persistence (90s @ ₹6/min = ₹9.0000).
        await persist_voice_session_end(
            db_session,
            shipment=shipment,
            conversation=conv,
            settings=settings,
            elapsed_seconds=90.0,
            transcripts=[
                ("customer", "Call me at +919876543210, deliver tomorrow morning.", fixed_now),
                ("agent", "Confirmed for Friday morning.", fixed_now + timedelta(seconds=5)),
            ],
            reason="hangup",
        )
    finally:
        await tms_client.aclose()

    await db_session.refresh(conv)
    assert conv.voice_seconds == 90
    assert conv.estimated_cost_inr == Decimal("9.0000")
    assert conv.final_action == "reattempt"
    assert conv.state == ConversationState.RESOLVED.value

    msgs = (
        await db_session.execute(
            select(Message)
            .where(Message.conversation_id == conv.id, Message.channel == "voice")
            .order_by(Message.created_at.asc())
        )
    ).scalars().all()
    assert len(msgs) == 2
    assert "9876543210" not in msgs[0].body_masked
    assert "9876543210" not in msgs[0].body_raw

    events = (
        await db_session.execute(
            select(TimelineEvent).where(TimelineEvent.conversation_id == conv.id)
        )
    ).scalars().all()
    event_types = {e.event_type for e in events}
    assert {"pincode_checked", "confirmation_requested", "outcome_confirmed", "voice_call_ended"}.issubset(
        event_types
    )
    assert any(e.actor == TimelineActor.VOICE_AGENT.value for e in events)


async def test_voice_tool_opt_out_and_sunday_rejection(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Voice tool rejects Sunday re-attempt dates and masks address fields; opt_out writes TMS & blocks."""
    from app.voice.gemini_live import VoiceToolExecutor

    api_key = f"dlv_voice_guard_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand_name": "boAt",
            "reason_code": "ADDRESS_ISSUE",
            "city": "Pune",
            "pincode": "411045",
            "status": "open",
        },
    )

    # Saturday 2026-12-26 -> +1 day (2026-12-27) is Sunday IST!
    sat_now = datetime(2026, 12, 26, 6, 0, 0, tzinfo=UTC)
    sunday_date = "2026-12-27"
    settings = _make_settings()
    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=settings,
            clock=lambda: sat_now,
        )

        # Sunday must be rejected.
        sun_res = await executor.propose_outcome(action="reattempt", date=sunday_date, slot="evening")
        assert sun_res["ok"] is False
        assert "sunday" in sun_res["error"].lower()

        # Address update proposal must mask line1/landmark in timeline_events.payload_masked.
        addr_res = await executor.propose_outcome(
            action="address_update",
            pincode="411045",
            city="Pune",
            line1="Flat 99, Secret Lane",
            landmark="Behind Secret Temple",
        )
        assert addr_res["ok"] is True

        events = (
            await db_session.execute(
                select(TimelineEvent).where(
                    TimelineEvent.conversation_id == conv.id,
                    TimelineEvent.event_type == "confirmation_requested",
                )
            )
        ).scalars().all()
        assert len(events) == 1
        assert "Secret Lane" not in str(events[0].payload_masked)
        assert "Secret Temple" not in str(events[0].payload_masked)

        # Opt-out must cancel pending_action, call POST /opt-out, and write OptOut row.
        opt_res = await executor.opt_out_customer()
        assert opt_res["ok"] is True
        assert opt_res["state"] == ConversationState.OPTED_OUT.value

        opt_writes = [
            r
            for r in fake_tms.get_request_log(api_key)
            if r["method"] == "POST" and "/opt-out" in r["path"]
        ]
        assert len(opt_writes) == 1
    finally:
        await tms_client.aclose()

    await db_session.refresh(conv)
    assert conv.opted_out is True
    assert conv.pending_action is None
    assert conv.state == ConversationState.OPTED_OUT.value

    opt_row = (
        await db_session.execute(
            select(OptOut).where(
                OptOut.tms_key_hash == shipment.tms_key_hash,
                OptOut.phone_hash == shipment.customer_phone_hash,
            )
        )
    ).scalar_one_or_none()
    assert opt_row is not None


async def test_voice_dialer_abc_and_pstn_stub() -> None:
    """VoiceDialer ABC is implemented by GeminiLiveWebDialer and stubbed by PstnSipDialer."""
    from app.voice.dialer import GeminiLiveWebDialer, PstnSipDialer, VoiceDialer

    conv_id = uuid4()
    web_dialer = GeminiLiveWebDialer(settings=_make_settings(GEMINI_API_KEY="", VOICE_LIVE_MODEL=""))
    assert isinstance(web_dialer, VoiceDialer)
    meta = await web_dialer.start_call(conv_id)
    assert meta["mode"] == "gemini_live_web"
    assert meta["ws_path"] == f"/ws/voice/{conv_id}"
    assert meta["sample_rate_in"] == 16000
    assert meta["sample_rate_out"] == 24000
    assert meta["configured"] is False

    configured_dialer = GeminiLiveWebDialer(
        settings=_make_settings(GEMINI_API_KEY="test-key", VOICE_LIVE_MODEL="env-configured-model")
    )
    meta_cfg = await configured_dialer.start_call(conv_id)
    assert meta_cfg["configured"] is True

    pstn = PstnSipDialer()
    assert isinstance(pstn, VoiceDialer)
    with pytest.raises(NotImplementedError, match="PSTN adapter out of pilot scope"):
        await pstn.start_call(conv_id)


async def test_voice_ws_live_bridge_streams_audio_tools_and_cost() -> None:
    """End-to-end WS bridge forwards 16kHz PCM, streams 24kHz PCM, executes tools, and persists cost."""
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app.main import create_app

    api_key = f"dlv_voice_live_{uuid4().hex[:8]}"
    tenant_hash = hash_tms_key(api_key)
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    engine, factory = _make_nullpool_factory()
    received_inputs: list[dict[str, Any]] = []
    tool_responses_sent: list[Any] = []
    captured_models: list[str] = []

    class _FakeLiveSession:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()

        async def send_realtime_input(self, **kwargs: Any) -> None:
            received_inputs.append(kwargs)
            if "audio" in kwargs:
                # Emit one 24kHz PCM chunk + output transcript + check_pincode tool call.
                part = SimpleNamespace(inline_data=SimpleNamespace(data=b"\x01\x02\x03\x04"))
                sc = SimpleNamespace(
                    model_turn=SimpleNamespace(parts=[part]),
                    input_transcription=SimpleNamespace(text="Check pin 411045"),
                    output_transcription=SimpleNamespace(text="Checking pincode now."),
                    interrupted=False,
                )
                fc = SimpleNamespace(id="call-1", name="check_pincode", args={"pincode": "411045"})
                tc = SimpleNamespace(function_calls=[fc])
                await self._queue.put(SimpleNamespace(server_content=sc, tool_call=tc, go_away=None))
            if kwargs.get("audio_stream_end"):
                await self._queue.put(None)

        async def send_tool_response(self, *, function_responses: Any) -> None:
            tool_responses_sent.extend(function_responses)

        async def receive(self) -> AsyncGenerator[Any, None]:
            while True:
                item = await self._queue.get()
                if item is None:
                    break
                yield item

    @asynccontextmanager
    async def _fake_voice_factory(*, model: str, config: Any) -> AsyncGenerator[_FakeLiveSession, None]:
        captured_models.append(model)
        yield _FakeLiveSession()

    try:
        async with factory() as session:
            shipment, conv, _ = await _seed_voice_fixture(session, api_key=api_key)
            conv_id = conv.id
            awb = shipment.awb

        settings = _make_settings(
            OPS_API_TOKEN="ops-live",
            GEMINI_API_KEY="fake-gemini-key",
            VOICE_LIVE_MODEL="env-voice-model-v1",
            VOICE_INR_PER_MIN=6.0,
        )
        app = create_app(
            tms_client_factory=_build_tms_factory(fake_tms, engine),
            settings_override=settings,
        )
        app.state.voice_session_factory = _fake_voice_factory
        _override_db_factory(app, factory)

        with TestClient(app) as client:
            with client.websocket_connect(
                f"/ws/voice/{conv_id}",
                headers={"Authorization": "Bearer ops-live"},
            ) as ws:
                status_conn = ws.receive_json()
                assert status_conn["type"] == "status"
                assert status_conn["status"] == "connecting"
                status_ready = ws.receive_json()
                assert status_ready["status"] == "connected"

                ws.send_bytes(b"\x00\x01" * 160)
                in_tx = ws.receive_json()
                assert in_tx == {"type": "transcript", "role": "customer", "text": "Check pin 411045"}
                # What the customer said is checked for a STOP before the agent's audio plays.
                audio_out = ws.receive_bytes()
                assert audio_out == b"\x01\x02\x03\x04"

                out_tx = ws.receive_json()
                assert out_tx == {"type": "transcript", "role": "agent", "text": "Checking pincode now."}
                tool_ev = ws.receive_json()
                assert tool_ev["type"] == "tool"
                assert tool_ev["name"] == "check_pincode"
                assert tool_ev["result"]["serviceable"] is True

                ws.send_json({"type": "hangup"})
                # Wait for server to finish persisting session end and close cleanly.
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_text()

        assert captured_models == ["env-voice-model-v1"]
        assert any("audio" in item for item in received_inputs)
        assert len(tool_responses_sent) == 1
        assert tool_responses_sent[0].name == "check_pincode"

        async with factory() as session:
            refreshed = await session.get(Conversation, conv_id)
            assert refreshed is not None
            assert refreshed.voice_seconds >= 1
            assert refreshed.estimated_cost_inr > Decimal("0.0000")

            msgs = (
                await session.execute(
                    select(Message).where(Message.conversation_id == conv_id, Message.channel == "voice")
                )
            ).scalars().all()
            assert len(msgs) == 2

            event_types = {
                e.event_type
                for e in (
                    await session.execute(
                        select(TimelineEvent).where(TimelineEvent.conversation_id == conv_id)
                    )
                ).scalars().all()
            }
            assert {"voice_call_started", "pincode_checked", "voice_call_ended"}.issubset(event_types)
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_voice_ws_text_frame_redacts_pii_before_sending_to_gemini_live() -> None:
    """Option A regression: WS text frames must redact phone/street/landmark before Gemini Live."""
    import asyncio
    from contextlib import asynccontextmanager

    from app.main import create_app

    api_key = f"dlv_voice_txt_{uuid4().hex[:8]}"
    tenant_hash = hash_tms_key(api_key)
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    engine, factory = _make_nullpool_factory()
    sent_texts: list[str] = []

    class _FakeTextLiveSession:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[Any] = asyncio.Queue()

        async def send_realtime_input(self, **kwargs: Any) -> None:
            if "text" in kwargs:
                sent_texts.append(kwargs["text"])
            if kwargs.get("audio_stream_end"):
                await self._queue.put(None)

        async def receive(self) -> AsyncGenerator[Any, None]:
            while True:
                item = await self._queue.get()
                if item is None:
                    break
                yield item

    @asynccontextmanager
    async def _fake_voice_factory(*, model: str, config: Any) -> AsyncGenerator[_FakeTextLiveSession, None]:
        yield _FakeTextLiveSession()

    try:
        async with factory() as session:
            _, conv, _ = await _seed_voice_fixture(session, api_key=api_key)
            conv_id = conv.id

        settings = _make_settings(
            OPS_API_TOKEN="ops-txt",
            GEMINI_API_KEY="fake-gemini-key",
            VOICE_LIVE_MODEL="env-voice-model-v1",
        )
        app = create_app(
            tms_client_factory=_build_tms_factory(fake_tms, engine),
            settings_override=settings,
        )
        app.state.voice_session_factory = _fake_voice_factory
        _override_db_factory(app, factory)

        raw_msg = "My address is Flat 302, Shanti Apartments, near SBI ATM, 560038, phone 9876543210"
        with TestClient(app) as client:
            with client.websocket_connect(
                f"/ws/voice/{conv_id}",
                headers={"Authorization": "Bearer ops-txt"},
            ) as ws:
                assert ws.receive_json()["status"] == "connecting"
                assert ws.receive_json()["status"] == "connected"
                ws.send_json({"type": "text", "text": raw_msg})
                ws.send_json({"type": "hangup"})
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_text()

        assert len(sent_texts) == 2  # the greeting cue, then the customer's text
        sent = sent_texts[1]
        assert "560038" in sent
        for secret in ("flat 302", "shanti apartments", "sbi atm", "9876543210"):
            assert secret not in sent.lower(), f"Unredacted PII leaked to Gemini Live: {secret!r}"

        async with factory() as session:
            msgs = (
                await session.execute(
                    select(Message).where(Message.conversation_id == conv_id, Message.channel == "voice")
                )
            ).scalars().all()
            assert len(msgs) == 1
            for secret in ("flat 302", "shanti apartments", "sbi atm", "9876543210"):
                assert secret not in msgs[0].body_raw.lower()
                assert secret not in msgs[0].body_masked.lower()
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_voice_propose_address_without_line1_does_not_await_confirmation(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """propose_outcome(address_update) without line1 verifies pincode without staging confirmation."""
    from app.voice.gemini_live import VoiceToolExecutor

    api_key = f"dlv_voice_addr_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(
        db_session,
        api_key=api_key,
        state=ConversationState.VOICE_ESCALATED.value,
    )
    settings = _make_settings()
    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=settings,
        )
        res = await executor.propose_outcome(action="address_update", pincode="560038")
        assert res["ok"] is True
        assert res["pincode_verified"] is True
        assert res["requires_chat_for_address"] is True
        assert res["pincode"] == "560038"
    finally:
        await tms_client.aclose()

    await db_session.refresh(conv)
    assert conv.state != ConversationState.AWAITING_CONFIRMATION.value
    assert conv.state == ConversationState.VOICE_ESCALATED.value
    assert conv.pending_action is None


async def test_voice_execute_tool_call_rolls_back_on_db_error_and_persist_succeeds(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """SQL error inside execute_tool_call rolls back aborted transaction so session persist succeeds."""
    from unittest.mock import patch

    from sqlalchemy.exc import SQLAlchemyError

    from app.voice.gemini_live import VoiceToolExecutor, persist_voice_session_end

    api_key = f"dlv_voice_rb_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    settings = _make_settings(VOICE_INR_PER_MIN=6.0)
    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=settings,
        )

        async def _boom_commit() -> None:
            # Put session in a real SQLAlchemy error path and verify rollback runs cleanly.
            raise SQLAlchemyError("simulated db write error")

        rollback_calls = 0
        orig_rollback = db_session.rollback

        async def _spy_rollback() -> None:
            nonlocal rollback_calls
            rollback_calls += 1
            await orig_rollback()

        with (
            patch.object(db_session, "commit", side_effect=_boom_commit),
            patch.object(db_session, "rollback", side_effect=_spy_rollback),
        ):
            res = await executor.execute_tool_call("check_pincode", {"pincode": "560038"})

        assert res == {"ok": False, "error": "tool_execution_error"}
        assert rollback_calls == 1

        # Transaction must be healthy so persist_voice_session_end commits cleanly.
        await persist_voice_session_end(
            db_session,
            shipment=shipment,
            conversation=conv,
            settings=settings,
            elapsed_seconds=30.0,
            transcripts=[("agent", "Call ended cleanly.", datetime.now(UTC))],
            reason="error_recovered",
        )
    finally:
        await tms_client.aclose()

    await db_session.refresh(conv)
    assert conv.voice_seconds == 30
    assert conv.estimated_cost_inr == Decimal("3.0000")


def test_format_live_error_detail_surfaces_http_status_and_redacts_secrets() -> None:
    """InvalidStatus exposes HTTP status and api_version without leaking API keys or PII."""
    from types import SimpleNamespace

    from app.voice.gemini_live import _format_live_error_detail

    fake_exc = Exception("handshake failed")
    fake_exc.response = SimpleNamespace(  # type: ignore[attr-defined]
        status_code=404,
        reason_phrase="Not Found",
        body=b"bad key AIzaSecretKey123 phone 9876543210",
    )
    log_detail, user_msg = _format_live_error_detail(
        fake_exc,
        api_key="AIzaSecretKey123",
        api_version="v1beta",
    )
    assert "http_status=404" in log_detail
    assert "api_version=v1beta" in log_detail
    assert "AIzaSecretKey123" not in log_detail
    assert "9876543210" not in log_detail
    assert "HTTP 404" in user_msg
    assert "v1beta" in user_msg


async def test_voice_ws_continues_across_multiple_turns(
    db_engine: AsyncEngine,
) -> None:
    """_downstream loops across multiple live_session.receive() turns instead of closing after turn 1."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace

    from app.main import create_app

    engine, factory = _make_nullpool_factory()
    api_key = f"dlv_voice_mt_{uuid4().hex[:8]}"
    tenant_hash = hash_tms_key(api_key)
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    settings = _make_settings(
        GEMINI_API_KEY="fake-gemini-key",
        VOICE_LIVE_MODEL="gemini-live-test",
    )

    try:
        async with factory() as session:
            shipment, conv, _ = await _seed_voice_fixture(session, api_key=api_key)
            conv_id = conv.id

        turns = [
            [
                SimpleNamespace(
                    server_content=SimpleNamespace(
                        model_turn=None,
                        input_transcription=SimpleNamespace(text="Hello"),
                        output_transcription=SimpleNamespace(text="Namaste!"),
                        interrupted=False,
                    ),
                    tool_call=None,
                    go_away=None,
                )
            ],
            [
                SimpleNamespace(
                    server_content=SimpleNamespace(
                        model_turn=None,
                        input_transcription=SimpleNamespace(text="Tomorrow morning"),
                        output_transcription=SimpleNamespace(text="Sure, confirming tomorrow morning."),
                        interrupted=False,
                    ),
                    tool_call=None,
                    go_away=None,
                )
            ],
            [],
        ]

        class _MultiTurnSession:
            def __init__(self) -> None:
                self._turn_idx = 0

            async def receive(self) -> AsyncGenerator[Any, None]:
                if self._turn_idx < len(turns):
                    batch = turns[self._turn_idx]
                    self._turn_idx += 1
                    for item in batch:
                        yield item

            async def send_realtime_input(self, **kwargs: Any) -> None:
                pass

            async def send_tool_response(self, **kwargs: Any) -> None:
                pass

        @asynccontextmanager
        async def _fake_factory(model: str, config: Any) -> AsyncGenerator[Any, None]:
            yield _MultiTurnSession()

        app = create_app(
            tms_client_factory=_build_tms_factory(fake_tms, db_engine),
            settings_override=settings,
        )
        _override_db_factory(app, factory)
        app.state.voice_session_factory = _fake_factory

        received_agent: list[str] = []
        with TestClient(app) as client:
            with client.websocket_connect(f"/ws/voice/{conv_id}") as ws:
                while True:
                    try:
                        frame = ws.receive_json()
                    except WebSocketDisconnect:
                        break
                    if frame.get("type") == "transcript" and frame.get("role") == "agent":
                        received_agent.append(frame["text"])

        assert received_agent == [
            "Namaste!",
            "Sure, confirming tomorrow morning.",
        ]
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


