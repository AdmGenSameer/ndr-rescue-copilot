"""TDD tests for Task 7: FastAPI surface, auth boundary, exact /api/eval/* hooks, and WS hub."""

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.websockets import WebSocketDisconnect

from app.core.config import Settings
from app.core.crypto import hash_tms_key
from app.core.db import get_db
from app.models.schema import (
    BrandConfig,
    Conversation,
    ConversationState,
    Message,
    Shipment,
    TimelineEvent,
)
from app.models.seed import seed_default_brands
from app.tms.client import TmsClient
from app.tms.rate_limiter import PostgresRateLimiter
from tests.fake_tms import FakeTmsServer

_TEST_ENC_KEY = "test-encryption-key-for-api-eval-suite"
_BASE_URL = "https://tms.fake.local"


def _make_settings(**overrides: Any) -> Settings:
    defaults: dict[str, Any] = {
        "DATA_ENCRYPTION_KEY": _TEST_ENC_KEY,
        "TMS_BASE_URL": _BASE_URL,
        "TMS_API_KEY": "",
        "TMS_WEBHOOK_SECRET": "",
        "TMS_RATE_LIMIT_RPM": 28,
        "TEXT_LLM_MODEL": "",
        "TEXT_LLM_API_KEY": "",
        "GEMINI_API_KEY": "",
        "LLM_INPUT_INR_PER_1M": 50.0,
        "LLM_OUTPUT_INR_PER_1M": 150.0,
        "VOICE_INR_PER_MIN": 6.0,
        "ENABLE_EVAL_HOOKS": True,
        "OPS_API_TOKEN": "",
        "REMINDER_AFTER_SECONDS": 1800,
        "VOICE_AFTER_SECONDS": 3600,
    }
    defaults.update(overrides)
    return Settings(**defaults)


def _function_model_returning(
    payload: dict[str, Any] | list[dict[str, Any]],
    *,
    input_tokens: int = 800,
    output_tokens: int = 200,
) -> FunctionModel:
    payloads = payload if isinstance(payload, list) else [payload]
    call_idx = 0

    def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        nonlocal call_idx
        current = payloads[min(call_idx, len(payloads) - 1)]
        call_idx += 1
        usage = RequestUsage(input_tokens=input_tokens, output_tokens=output_tokens)
        if info.output_tools:
            return ModelResponse(
                parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=current)],
                usage=usage,
            )
        return ModelResponse(parts=[TextPart(json.dumps(current))], usage=usage)

    return FunctionModel(_fn, model_name="fake-api-eval-model")


def _build_tms_factory(
    fake_tms: FakeTmsServer,
    db_engine: AsyncEngine,
) -> Any:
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
        # Ensure per-call test AsyncClient closes cleanly when TmsClient closes.
        client._owns_client = True
        return client

    return _factory


def _override_db(app: Any, db_session: AsyncSession) -> None:
    async def _get_test_db() -> AsyncGenerator[AsyncSession, None]:
        yield db_session

    app.dependency_overrides[get_db] = _get_test_db


def _make_async_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
    )


async def test_eval_hooks_return_404_when_flag_disabled(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    fake_tms = FakeTmsServer()
    settings = _make_settings(ENABLE_EVAL_HOOKS=False, OPS_API_TOKEN="ops-secret-123")
    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)

    async with _make_async_client(app) as client:
        resp1 = await client.post(
            "/api/eval/conversations",
            json={"awb": "AWB-DISABLED-1", "tms_api_key": "dlv_eval_disabled"},
        )
        resp2 = await client.post(
            f"/api/eval/conversations/{uuid4()}/messages",
            json={"text": "hello"},
        )
        assert resp1.status_code == 404
        assert resp2.status_code == 404


async def test_eval_hooks_exact_contract_and_sync_writeback(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()

    tenant_key = "dlv_eval_sync_key_1"
    awb = f"AWB-EVAL-{uuid4().hex[:8].upper()}"
    fake_tms = FakeTmsServer()
    fake_tms.register_tenant(tenant_key, name="eval-tenant")
    fake_tms.seed_shipment(
        tenant_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{awb}",
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "cod_amount": "1299.00",
            "customer_name": "Arjun Mehta",
            "customer_phone": "+919876543210",
            "city": "Bengaluru",
            "pincode": "560001",
            "address_line1": "Flat 4B, MG Road Towers",
            "preferred_language": "en",
            "status": "open",
        },
    )

    from app.agent.validators import IST

    today_ist = datetime.now(IST).date()
    safe_offset = 2 if (today_ist + timedelta(days=1)).weekday() == 6 else 1

    llm_model = _function_model_returning(
        [
            {
                "reply_text": "Sure, confirming reattempt.",
                "detected_language": "en",
                "intent": "propose_reattempt",
                "reattempt": {"day_offset": safe_offset, "date": None, "slot": "morning"},
                "address": {"line1": None, "landmark": None, "city": None, "pincode": None},
                "rto_reason": None,
                "needs_confirmation": True,
            },
            {
                "reply_text": "Confirmed.",
                "detected_language": "en",
                "intent": "confirm_pending",
                "reattempt": {"day_offset": None, "date": None, "slot": None},
                "address": {"line1": None, "landmark": None, "city": None, "pincode": None},
                "rto_reason": None,
                "needs_confirmation": False,
            },
        ]
    )
    settings = _make_settings(ENABLE_EVAL_HOOKS=True, OPS_API_TOKEN="ops-token-should-not-block")
    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        llm_model_override=llm_model,
        settings_override=settings,
    )
    _override_db(app, db_session)

    async with _make_async_client(app) as client:
        # Step 1: start eval conversation without OPS_API_TOKEN.
        start_resp = await client.post(
            "/api/eval/conversations",
            json={"awb": awb, "tms_api_key": tenant_key},
        )
        assert start_resp.status_code == 200
        start_data = start_resp.json()
        assert set(start_data.keys()) == {"conversation_id", "messages"}
        assert isinstance(start_data["conversation_id"], str)
        assert isinstance(start_data["messages"], list)
        assert len(start_data["messages"]) >= 1
        assert all(set(m.keys()) == {"text"} for m in start_data["messages"])

        conv_id = start_data["conversation_id"]

        # Step 2: propose reattempt -> two-turn confirmation (no TMS write yet).
        turn1 = await client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Please redeliver tomorrow morning"},
        )
        assert turn1.status_code == 200
        turn1_data = turn1.json()
        assert set(turn1_data.keys()) == {"messages"}
        assert len(turn1_data["messages"]) == 1
        assert set(turn1_data["messages"][0].keys()) == {"text"}
        assert fake_tms.get_shipment_state(tenant_key, awb)["status"] == "NDR"

        # Step 3: confirm -> TMS write-back MUST be committed synchronously before returning!
        turn2 = await client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "Yes, please confirm"},
        )
        assert turn2.status_code == 200
        turn2_data = turn2.json()
        assert set(turn2_data.keys()) == {"messages"}
        assert len(turn2_data["messages"]) == 1
        assert set(turn2_data["messages"][0].keys()) == {"text"}

        tms_state = fake_tms.get_shipment_state(tenant_key, awb)
        assert tms_state["status"] == "REATTEMPT_SCHEDULED"
        assert tms_state["next_attempt"] is not None
        assert tms_state["next_attempt"]["slot"] == "morning"
        assert len(fake_tms.get_write_events(tenant_key, awb)) == 1


async def test_eval_hooks_never_leak_api_key_or_pii_in_response(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()

    tenant_key = "dlv_super_secret_eval_key_999"
    raw_phone = "+919811223344"
    raw_name = "Kavita Deshmukh"
    raw_addr = "12B Sunshine Residency, Indiranagar"
    awb = f"AWB-PII-{uuid4().hex[:8].upper()}"

    fake_tms = FakeTmsServer()
    fake_tms.register_tenant(tenant_key)
    fake_tms.seed_shipment(
        tenant_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{awb}",
            "brand_name": "Plum",
            "reason_code": "ADDRESS_INCOMPLETE",
            "customer_name": raw_name,
            "customer_phone": raw_phone,
            "city": "Bengaluru",
            "pincode": "560038",
            "address_line1": raw_addr,
            "preferred_language": "en",
            "status": "open",
        },
    )

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        llm_model_override=_function_model_returning(
            {
                "reply_text": "Could you share your updated pincode?",
                "detected_language": "en",
                "intent": "clarify",
                "reattempt": {"day_offset": None, "date": None, "slot": None},
                "address": {"line1": None, "landmark": None, "city": None, "pincode": None},
                "rto_reason": None,
                "needs_confirmation": False,
            }
        ),
        settings_override=_make_settings(ENABLE_EVAL_HOOKS=True),
    )
    _override_db(app, db_session)

    async with _make_async_client(app) as client:
        resp = await client.post(
            "/api/eval/conversations",
            json={"awb": awb, "tms_api_key": tenant_key},
        )
        assert resp.status_code == 200
        body = resp.text
        assert tenant_key not in body
        assert raw_phone not in body
        assert "9811223344" not in body
        assert raw_name not in body
        assert raw_addr not in body
        assert "customer_pii_enc" not in body
        assert "tms_key_ref" not in body


async def test_ops_auth_protects_ops_routes_without_blocking_eval_or_webhook_or_chat(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()

    ops_token = "strong-ops-token-xyz"
    webhook_secret = "wh-secret-456"
    tenant_key = "dlv_auth_test_key"
    awb = f"AWB-AUTH-{uuid4().hex[:8].upper()}"

    fake_tms = FakeTmsServer()
    fake_tms.register_tenant(tenant_key)
    fake_tms.seed_shipment(
        tenant_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{awb}",
            "brand_name": "Snitch",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_name": "Rohan Verma",
            "customer_phone": "+919822334455",
            "city": "Pune",
            "pincode": "411001",
            "preferred_language": "en",
            "status": "open",
        },
    )

    settings = _make_settings(
        OPS_API_TOKEN=ops_token,
        TMS_API_KEY=tenant_key,
        TMS_WEBHOOK_SECRET=webhook_secret,
        ENABLE_EVAL_HOOKS=True,
    )
    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)

    async with _make_async_client(app) as client:
        # Health is public.
        assert (await client.get("/api/health")).status_code == 200

        # Ops routes require auth.
        for path in (
            "/api/conversations",
            f"/api/conversations/{uuid4()}",
            f"/api/shipments/{awb}/timeline",
            "/api/brands",
            "/api/brands/boAt",
            "/api/metrics",
            "/api/eval-report",
        ):
            r = await client.get(path)
            assert r.status_code == 401, f"Expected 401 on {path}, got {r.status_code}"

        # Wrong bearer token -> 401.
        assert (
            await client.get(
                "/api/conversations",
                headers={"Authorization": "Bearer wrong-token"},
            )
        ).status_code == 401

        # Correct bearer token -> 200.
        assert (
            await client.get(
                "/api/conversations",
                headers={"Authorization": f"Bearer {ops_token}"},
            )
        ).status_code == 200

        # Eval works without OPS_API_TOKEN.
        eval_resp = await client.post(
            "/api/eval/conversations",
            json={"awb": awb, "tms_api_key": tenant_key},
        )
        assert eval_resp.status_code == 200
        eval_conv_id = eval_resp.json()["conversation_id"]

        # Customer chat GET is UUID-scoped without OPS_API_TOKEN.
        chat_resp = await client.get(f"/api/chat/{eval_conv_id}")
        assert chat_resp.status_code == 200
        chat_data = chat_resp.json()
        assert chat_data["awb"] == awb
        assert "customer_pii_enc" not in chat_data
        assert "tms_key_ref" not in chat_data

        # Webhook checks X-Webhook-Secret, not OPS_API_TOKEN.
        wh_awb = f"AWB-WH-{uuid4().hex[:8].upper()}"
        wh_payload = {
            "event": "ndr.created",
            "data": {
                "ndr_id": f"NDR-{wh_awb}",
                "awb": wh_awb,
                "brand_name": "Snitch",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "city": "Pune",
                "pincode": "411001",
            },
        }
        assert (await client.post("/api/webhooks/tms", json=wh_payload)).status_code == 401
        wh_ok = await client.post(
            "/api/webhooks/tms",
            json=wh_payload,
            headers={"X-Webhook-Secret": webhook_secret},
        )
        assert wh_ok.status_code == 200
        assert wh_ok.json()["deduped"] is False

        # Login with wrong token -> 401; right token -> sets HttpOnly cookie -> ops works.
        assert (
            await client.post("/api/auth/login", json={"token": "bad"})
        ).status_code == 401
        login_resp = await client.post("/api/auth/login", json={"token": ops_token})
        assert login_resp.status_code == 200
        assert login_resp.json() == {"ok": True}
        set_cookie = login_resp.headers.get("set-cookie", "").lower()
        assert "httponly" in set_cookie
        assert "samesite=lax" in set_cookie
        assert ops_token not in set_cookie

        cookie_ops = await client.get("/api/conversations")
        assert cookie_ops.status_code == 200

        logout_resp = await client.post("/api/auth/logout")
        assert logout_resp.status_code == 200
        assert (await client.get("/api/conversations")).status_code == 401


async def test_webhook_and_poll_dedup_on_same_ndr_id(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.api.webhook_routes import ingest_shipment_from_ndr
    from app.main import create_app
    from app.tms.schemas import TmsNdrEvent

    await seed_default_brands(db_session)
    await db_session.commit()

    tenant_key = "dlv_dedup_key"
    tenant_hash = hash_tms_key(tenant_key)
    awb = f"AWB-DEDUP-{uuid4().hex[:8].upper()}"
    ndr_id = f"NDR-{awb}"

    fake_tms = FakeTmsServer()
    settings = _make_settings(TMS_API_KEY=tenant_key, TMS_WEBHOOK_SECRET="")
    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)

    payload = {
        "ndr_id": ndr_id,
        "awb": awb,
        "brand_name": "Wakefit",
        "reason_code": "DOOR_LOCKED",
        "cod_amount": "2499.00",
        "customer_name": "Neha Iyer",
        "customer_phone": "+919800112233",
        "city": "Chennai",
        "pincode": "600001",
    }

    async with _make_async_client(app) as client:
        r1 = await client.post("/api/webhooks/tms", json=payload)
        assert r1.status_code == 200
        assert r1.json()["deduped"] is False

        # Duplicate webhook retry -> deduped!
        r2 = await client.post("/api/webhooks/tms", json=payload)
        assert r2.status_code == 200
        assert r2.json()["deduped"] is True

    # Simulated poll ingesting same ndr_id -> also deduped!
    event = TmsNdrEvent.model_validate(payload)
    shipment, created = await ingest_shipment_from_ndr(
        db_session,
        event,
        tenant_hash,
        source="poll",
        encryption_key=_TEST_ENC_KEY,
    )
    assert created is False
    assert shipment.awb == awb

    shipments = (
        await db_session.execute(
            select(Shipment).where(
                Shipment.tms_key_hash == tenant_hash,
                Shipment.ndr_id == ndr_id,
            )
        )
    ).scalars().all()
    assert len(shipments) == 1

    convs = (
        await db_session.execute(
            select(Conversation).where(Conversation.shipment_id == shipments[0].id)
        )
    ).scalars().all()
    assert len(convs) == 1


async def test_ops_takeover_reply_release_and_opt_out_block(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()

    tenant_key = "dlv_ops_flow_key"
    awb = f"AWB-OPS-{uuid4().hex[:8].upper()}"
    fake_tms = FakeTmsServer()
    fake_tms.register_tenant(tenant_key)
    fake_tms.seed_shipment(
        tenant_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{awb}",
            "brand_name": "Mamaearth",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_name": "Sonia Patel",
            "customer_phone": "+919844556677",
            "city": "Mumbai",
            "pincode": "400001",
            "preferred_language": "en",
            "status": "open",
        },
    )

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=_make_settings(ENABLE_EVAL_HOOKS=True, OPS_API_TOKEN="ops-tok"),
    )
    _override_db(app, db_session)
    auth_headers = {"Authorization": "Bearer ops-tok"}

    async with _make_async_client(app) as client:
        start = await client.post(
            "/api/eval/conversations",
            json={"awb": awb, "tms_api_key": tenant_key},
        )
        conv_id = start.json()["conversation_id"]

        # Takeover
        tk = await client.post(
            f"/api/conversations/{conv_id}/takeover",
            json={"actor": "ops-lead"},
            headers=auth_headers,
        )
        assert tk.status_code == 200
        assert tk.json()["state"] == ConversationState.HUMAN_TAKEOVER.value

        # Manual ops reply with phone number -> raw kept for UI toggle, masked scrubbed!
        rep = await client.post(
            f"/api/conversations/{conv_id}/reply",
            json={"text": "Hi, call me at 9844556677 if needed"},
            headers=auth_headers,
        )
        assert rep.status_code == 200

        detail = await client.get(f"/api/conversations/{conv_id}", headers=auth_headers)
        assert detail.status_code == 200
        d = detail.json()
        assert d["taken_over_by"] == "ops-lead"
        assert "customer_pii_enc" not in d["shipment"]
        assert "tms_key_ref" not in d["shipment"]
        ops_msgs = [m for m in d["messages"] if m["channel"] == "ops"]
        assert len(ops_msgs) == 1
        assert "9844556677" in ops_msgs[0]["body_raw"]
        assert "9844556677" not in ops_msgs[0]["body_masked"]

        # Release back to AWAITING_REPLY.
        rel = await client.post(
            f"/api/conversations/{conv_id}/release",
            headers=auth_headers,
        )
        assert rel.status_code == 200
        assert rel.json()["state"] == ConversationState.AWAITING_REPLY.value

        # Customer sends STOP -> opted out.
        stop_resp = await client.post(
            f"/api/eval/conversations/{conv_id}/messages",
            json={"text": "STOP"},
        )
        assert stop_resp.status_code == 200

        # Ops manual reply and release MUST be refused once opted out!
        blocked_reply = await client.post(
            f"/api/conversations/{conv_id}/reply",
            json={"text": "Can we retry?"},
            headers=auth_headers,
        )
        assert blocked_reply.status_code == 409

        blocked_release = await client.post(
            f"/api/conversations/{conv_id}/release",
            headers=auth_headers,
        )
        assert blocked_release.status_code == 409

        # Timeline endpoint returns append-only events.
        tl = await client.get(f"/api/shipments/{awb}/timeline", headers=auth_headers)
        assert tl.status_code == 200
        event_types = {e["event_type"] for e in tl.json()["events"]}
        assert {"human_takeover", "human_release", "opt_out"}.issubset(event_types)


async def test_brands_get_put_and_metrics_median_and_cost(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    now = datetime.now(UTC)
    t_hash = hash_tms_key("dlv_metrics_key")

    # Seed 3 non-eval conversations with resolve durations 60s, 180s, 300s (median = 180s)
    # and 1 eval conversation with huge duration 9999s (excluded by default).
    durations = [60, 180, 300, 9999]
    actions = ["reattempt", "address_update", "rto", "reattempt"]
    states = [
        ConversationState.RESOLVED.value,
        ConversationState.RESOLVED.value,
        ConversationState.RTO_CONFIRMED.value,
        ConversationState.RESOLVED.value,
    ]
    costs = [Decimal("2.5000"), Decimal("4.5000"), Decimal("1.0000"), Decimal("99.0000")]
    langs = ["en", "hi", "en", "ta"]

    for idx, (dur, act, st, cost, lang) in enumerate(zip(durations, actions, states, costs, langs)):
        awb = f"AWB-MET-{idx}-{uuid4().hex[:6].upper()}"
        ship = Shipment(
            tms_key_hash=t_hash,
            awb=awb,
            ndr_id=f"NDR-{awb}",
            brand_name="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE" if idx < 2 else "REFUSED_DELIVERY",
            source="poll",
        )
        db_session.add(ship)
        await db_session.flush()
        db_session.add(
            Conversation(
                shipment_id=ship.id,
                tms_key_hash=t_hash,
                awb=awb,
                state=st,
                channel="eval" if idx == 3 else "whatsapp_web",
                language=lang,
                final_action=act,
                is_eval=(idx == 3),
                opted_out=False,
                estimated_cost_inr=cost,
                created_at=now - timedelta(seconds=dur),
                resolved_at=now,
            )
        )
    await db_session.commit()

    report_path = tmp_path / "latest_report.json"
    report_path.write_text(json.dumps({"total_rows": 300, "accuracy": 0.94}), encoding="utf-8")
    monkeypatch.setenv("EVAL_REPORT_PATH", str(report_path))

    app = create_app(
        tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine),
        settings_override=_make_settings(OPS_API_TOKEN="ops-m"),
    )
    _override_db(app, db_session)
    headers = {"Authorization": "Bearer ops-m"}

    async with _make_async_client(app) as client:
        # Brand GET & PUT validation
        b_get = await client.get("/api/brands/boAt", headers=headers)
        assert b_get.status_code == 200
        assert b_get.json()["brand_name"] == "boAt"

        bad_put = await client.put(
            "/api/brands/boAt",
            json={"allowed_actions": [], "languages": ["en"]},
            headers=headers,
        )
        assert bad_put.status_code == 422

        bad_lang = await client.put(
            "/api/brands/boAt",
            json={"allowed_actions": ["reattempt"], "languages": ["fr"]},
            headers=headers,
        )
        assert bad_lang.status_code == 422

        ok_put = await client.put(
            "/api/brands/boAt",
            json={
                "tone": "energetic_concise",
                "allowed_actions": ["reattempt", "prepaid"],
                "languages": ["en", "hinglish"],
                "escalation_contact": "vip-boat@dellivery.example",
            },
            headers=headers,
        )
        assert ok_put.status_code == 200
        assert ok_put.json()["tone"] == "energetic_concise"
        assert ok_put.json()["allowed_actions"] == ["reattempt", "prepaid"]

        # Metrics exclude eval by default.
        m_resp = await client.get("/api/metrics", headers=headers)
        assert m_resp.status_code == 200
        m = m_resp.json()
        assert m["contacted"] == 3
        assert m["resolved"] == 3
        assert m["rescued_count"] == 2
        assert m["rto_confirmed"] == 1
        assert abs(m["median_time_to_resolve_seconds"] - 180.0) < 1.0
        # Average cost / rescue = total spend (2.5 + 4.5 + 1.0) / 2 rescues = 4.0 INR
        assert abs(m["avg_cost_inr_per_rescue"] - 4.0) < 0.01
        assert "by_language" in m
        assert "by_reason_code" in m
        settings = app.state.settings
        assert m["rates_configured"] is bool(
            settings.LLM_INPUT_INR_PER_1M > 0 and settings.LLM_OUTPUT_INR_PER_1M > 0
        )

        # Eval report endpoint reads EVAL_REPORT_PATH.
        rep = await client.get("/api/eval-report", headers=headers)
        assert rep.status_code == 200
        assert rep.json()["total_rows"] == 300


def test_ws_ops_rejects_unauth_when_token_set_and_accepts_cookie() -> None:
    from app.main import create_app

    ops_token = "ws-secret-token-789"
    app = create_app(
        settings_override=_make_settings(OPS_API_TOKEN=ops_token),
    )

    with TestClient(app) as client:
        # Unauthenticated WS rejected with 1008.
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/ws/ops"):
                pass
        assert exc_info.value.code == 1008

        # Query string token MUST NOT bypass WS auth!
        with pytest.raises(WebSocketDisconnect) as exc_info_qs:
            with client.websocket_connect(f"/ws/ops?token={ops_token}"):
                pass
        assert exc_info_qs.value.code == 1008

        # Login sets HttpOnly cookie -> WS accepted.
        login = client.post("/api/auth/login", json={"token": ops_token})
        assert login.status_code == 200
        with client.websocket_connect("/ws/ops") as ws:
            ws.send_text("ping")
            data = ws.receive_json()
            assert data == {"event": "pong"}


async def test_chat_spawn_requires_ops_auth_when_token_set(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()

    ops_token = "ops-spawn-secret-123"
    tenant_key = "dlv_spawn_tenant_key"
    fake_tms = FakeTmsServer()
    fake_tms.register_tenant(tenant_key, name="spawn-tenant")

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=_make_settings(
            OPS_API_TOKEN=ops_token,
            TMS_API_KEY=tenant_key,
        ),
    )
    _override_db(app, db_session)

    async with _make_async_client(app) as client:
        unauth = await client.post(
            "/api/chat/spawn",
            json={"reason_code": "DOOR_LOCKED", "language": "hi"},
        )
        assert unauth.status_code == 401

        authed = await client.post(
            "/api/chat/spawn",
            json={
                "reason_code": "DOOR_LOCKED",
                "language": "hi",
                "customer_name": "Priya Nair",
            },
            headers={"Authorization": f"Bearer {ops_token}"},
        )
        assert authed.status_code == 200
        data = authed.json()
        assert data["reason_code"] == "DOOR_LOCKED"
        assert isinstance(data["conversation_id"], str)
        assert isinstance(data["messages"], list)
        assert len(data["messages"]) >= 1
        assert tenant_key not in authed.text

        sandbox_calls = [
            req for req in fake_tms.get_request_log(tenant_key)
            if req["method"] == "POST" and req["path"] == "/v1/sandbox/ndr"
        ]
        assert len(sandbox_calls) == 1


async def test_voice_escalate_returns_409_on_opted_out_and_resolved_without_broadcast(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    t_hash = hash_tms_key("dlv_voice_esc_key")

    blocked_states = [
        ("OPTED_OUT", True),
        ("RESOLVED", False),
        ("HUMAN_TAKEOVER", False),
        ("CLOSED_POLITE", False),
        ("RTO_CONFIRMED", False),
    ]
    conv_ids: dict[str, str] = {}
    for state_name, opted_out in blocked_states:
        awb = f"AWB-VE-{state_name[:4]}-{uuid4().hex[:5].upper()}"
        ship = Shipment(
            tms_key_hash=t_hash,
            awb=awb,
            ndr_id=f"NDR-{awb}",
            brand_name="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            source="poll",
        )
        db_session.add(ship)
        await db_session.flush()
        conv = Conversation(
            shipment_id=ship.id,
            tms_key_hash=t_hash,
            awb=awb,
            state=state_name,
            channel="whatsapp_web",
            language="en",
            opted_out=opted_out,
        )
        db_session.add(conv)
        await db_session.flush()
        conv_ids[state_name] = str(conv.id)

    # One eligible AWAITING_REPLY conversation to confirm broadcast fires only on transition.
    ok_awb = f"AWB-VE-OK-{uuid4().hex[:5].upper()}"
    ok_ship = Shipment(
        tms_key_hash=t_hash,
        awb=ok_awb,
        ndr_id=f"NDR-{ok_awb}",
        brand_name="boAt",
        reason_code="CUSTOMER_NOT_REACHABLE",
        source="poll",
    )
    db_session.add(ok_ship)
    await db_session.flush()
    ok_conv = Conversation(
        shipment_id=ok_ship.id,
        tms_key_hash=t_hash,
        awb=ok_awb,
        state=ConversationState.AWAITING_REPLY.value,
        channel="whatsapp_web",
        language="en",
        opted_out=False,
    )
    db_session.add(ok_conv)
    await db_session.flush()
    ok_conv_id = str(ok_conv.id)
    await db_session.commit()

    app = create_app(
        tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine),
        settings_override=_make_settings(OPS_API_TOKEN="ops-ve"),
    )
    _override_db(app, db_session)

    broadcast_events: list[dict[str, Any]] = []

    class _SpyWsManager:
        async def broadcast(self, event: dict[str, Any]) -> None:
            broadcast_events.append(event)

    app.state.ws_manager = _SpyWsManager()
    headers = {"Authorization": "Bearer ops-ve"}

    async with _make_async_client(app) as client:
        for state_name, _ in blocked_states:
            resp = await client.post(
                f"/api/conversations/{conv_ids[state_name]}/voice-escalate",
                headers=headers,
            )
            assert resp.status_code == 409, f"Expected 409 for {state_name}, got {resp.status_code}"
        assert broadcast_events == []

        ok_resp = await client.post(
            f"/api/conversations/{ok_conv_id}/voice-escalate",
            headers=headers,
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["state"] == ConversationState.VOICE_ESCALATED.value
        assert len(broadcast_events) == 1
        assert broadcast_events[0]["action"] == "voice_escalate"

        # Calling again when already VOICE_ESCALATED must not emit a duplicate broadcast.
        repeat_resp = await client.post(
            f"/api/conversations/{ok_conv_id}/voice-escalate",
            headers=headers,
        )
        assert repeat_resp.status_code == 200
        assert len(broadcast_events) == 1


async def test_shipment_timeline_returns_409_when_multiple_tenants_share_awb_without_filter(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    shared_awb = f"AWB-SHARED-{uuid4().hex[:6].upper()}"
    hash_a = hash_tms_key("dlv_tenant_alpha")
    hash_b = hash_tms_key("dlv_tenant_beta")

    for t_hash, label in ((hash_a, "alpha"), (hash_b, "beta")):
        ship = Shipment(
            tms_key_hash=t_hash,
            awb=shared_awb,
            ndr_id=f"NDR-{label}-{shared_awb}",
            brand_name="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            source="poll",
        )
        db_session.add(ship)
        await db_session.flush()
        db_session.add(
            TimelineEvent(
                shipment_id=ship.id,
                tms_key_hash=t_hash,
                awb=shared_awb,
                actor="system",
                event_type=f"event_{label}",
                payload_masked={"tenant": label},
            )
        )

    single_awb = f"AWB-SINGLE-{uuid4().hex[:6].upper()}"
    single_ship = Shipment(
        tms_key_hash=hash_a,
        awb=single_awb,
        ndr_id=f"NDR-single-{single_awb}",
        brand_name="boAt",
        reason_code="DOOR_LOCKED",
        source="poll",
    )
    db_session.add(single_ship)
    await db_session.flush()
    db_session.add(
        TimelineEvent(
            shipment_id=single_ship.id,
            tms_key_hash=hash_a,
            awb=single_awb,
            actor="system",
            event_type="event_single",
            payload_masked={"tenant": "alpha"},
        )
    )
    await db_session.commit()

    app = create_app(
        tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine),
        settings_override=_make_settings(OPS_API_TOKEN="ops-tl"),
    )
    _override_db(app, db_session)
    headers = {"Authorization": "Bearer ops-tl"}

    async with _make_async_client(app) as client:
        # Shared AWB without filter -> 409 Conflict (never mix tenants!).
        conflict = await client.get(
            f"/api/shipments/{shared_awb}/timeline",
            headers=headers,
        )
        assert conflict.status_code == 409
        assert "tms_key_hash" in conflict.json()["detail"]

        # Shared AWB with filter -> strictly that tenant's timeline.
        tl_a = await client.get(
            f"/api/shipments/{shared_awb}/timeline?tms_key_hash={hash_a}",
            headers=headers,
        )
        assert tl_a.status_code == 200
        events_a = tl_a.json()["events"]
        assert len(events_a) == 1
        assert events_a[0]["event_type"] == "event_alpha"

        tl_b = await client.get(
            f"/api/shipments/{shared_awb}/timeline?tms_key_hash={hash_b}",
            headers=headers,
        )
        assert tl_b.status_code == 200
        events_b = tl_b.json()["events"]
        assert len(events_b) == 1
        assert events_b[0]["event_type"] == "event_beta"

        # Single-tenant AWB without filter -> works cleanly.
        tl_single = await client.get(
            f"/api/shipments/{single_awb}/timeline",
            headers=headers,
        )
        assert tl_single.status_code == 200
        assert len(tl_single.json()["events"]) == 1
        assert tl_single.json()["events"][0]["event_type"] == "event_single"

        # Unknown AWB without filter -> empty list.
        tl_none = await client.get(
            f"/api/shipments/AWB-MISSING-{uuid4().hex[:6]}/timeline",
            headers=headers,
        )
        assert tl_none.status_code == 200
        assert tl_none.json()["events"] == []


async def test_spa_fallback_never_masks_api_404_or_path_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app

    static_dir = tmp_path / "static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html><body>SPA OK</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
    outside_secret = tmp_path / "secret.txt"
    outside_secret.write_text("top-secret", encoding="utf-8")

    monkeypatch.setenv("STATIC_DIR", str(static_dir))
    app = create_app(settings_override=_make_settings(ENABLE_EVAL_HOOKS=False))

    async with _make_async_client(app) as client:
        # Unknown /api/* route MUST return JSON 404, never index.html.
        api_404 = await client.get("/api/does-not-exist")
        assert api_404.status_code == 404
        assert api_404.headers["content-type"].startswith("application/json")
        assert "SPA OK" not in api_404.text

        # Unknown /ws/* route MUST also return JSON 404.
        ws_404 = await client.get("/ws/does-not-exist")
        assert ws_404.status_code == 404
        assert ws_404.headers["content-type"].startswith("application/json")

        # SPA routes serve index.html.
        for path in ("/", "/chat", "/chat/abc-123", "/brands", "/eval"):
            resp = await client.get(path)
            assert resp.status_code == 200
            assert "SPA OK" in resp.text

        # Static asset served directly.
        asset = await client.get("/assets/app.js")
        assert asset.status_code == 200
        assert "console.log('ok');" in asset.text

        # Path traversal attempt never returns files outside STATIC_DIR.
        traversal = await client.get("/..%2Fsecret.txt")
        assert "top-secret" not in traversal.text


async def test_chat_spawn_isolates_demo_phone_after_prior_stop(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()

    tenant_key = "dlv_spawn_iso_key"
    fake_tms = FakeTmsServer()
    fake_tms.register_tenant(tenant_key)

    settings = _make_settings(TMS_API_KEY=tenant_key, OPS_API_TOKEN="")
    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)

    async with _make_async_client(app) as client:
        s1 = await client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"})
        assert s1.status_code == 200
        d1 = s1.json()
        assert d1["state"] == "AWAITING_REPLY"
        assert len(d1["messages"]) == 1

        # Opt out inside Demo #1
        stop_resp = await client.post(f"/api/chat/{d1['conversation_id']}/messages", json={"text": "STOP"})
        assert stop_resp.status_code == 200
        assert stop_resp.json()["opted_out"] is True

        # Demo #2 from the same sandbox endpoint MUST start fresh and NOT inherit Demo #1's STOP
        s2 = await client.post("/api/chat/spawn", json={"reason_code": "CUSTOMER_NOT_REACHABLE", "language": "en"})
        assert s2.status_code == 200
        d2 = s2.json()
        assert d2["state"] == "AWAITING_REPLY"
        assert len(d2["messages"]) == 1


@pytest.mark.asyncio
async def test_ops_login_can_be_switched_off(
    db_engine: AsyncEngine, db_session: AsyncSession
) -> None:
    """OPS_LOGIN_REQUIRED=false opens the console even with a token set; true still guards it."""
    from app.main import create_app

    for required, expected_status in ((True, 401), (False, 200)):
        app = create_app(
            tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine),
            settings_override=_make_settings(
                OPS_API_TOKEN="ops-switch", OPS_LOGIN_REQUIRED=required
            ),
        )
        _override_db(app, db_session)
        async with _make_async_client(app) as client:
            session = await client.get("/api/auth/session")
            assert session.json() == {"login_required": required}
            for path in ("/api/conversations", "/api/metrics", "/api/brands"):
                assert (await client.get(path)).status_code == expected_status, path
