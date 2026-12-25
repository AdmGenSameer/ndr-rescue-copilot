"""Webhook subscription, secret path, ingest cap and spawn race (tasks 1.8 and 1.9)."""

from collections.abc import AsyncGenerator
import logging
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.webhook_routes import ingest_shipment_from_ndr, webhook_path_token
from app.core.crypto import hash_phone, hash_tms_key
from app.models.schema import Conversation, Shipment
from app.models.seed import seed_default_brands
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient, TmsRetryableError
from app.tms.schemas import TmsNdrEvent
from app.worker import main, register_webhook_once
from tests.fake_tms import FakeTmsServer
from tests.test_api_eval import (
    _build_tms_factory,
    _make_async_client,
    _make_settings,
    _override_db,
)

_KEY = "dlv_webhook_sub_key"
_TENANT = hash_tms_key(_KEY)
_SECRET = "a-long-webhook-secret-value"
_SHARED_PHONE = "9000000001"


def _payload(awb: str) -> dict[str, Any]:
    return {
        "ndr_id": f"NDR-{awb}",
        "awb": awb,
        "brand": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "attempt_no": 1,
        "payment_mode": "COD",
        "cod_amount": 450,
        "customer": {"name": "Test Person", "phone": "9000000777", "preferred_language": "en"},
        "address": {"line1": "House 5", "city": "Pune", "pincode": "411021"},
        "items": [],
    }


@pytest_asyncio.fixture
async def make_client(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> AsyncGenerator[Any, None]:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()
    opened: list[httpx.AsyncClient] = []

    def _make(fake: FakeTmsServer | None = None, **overrides: Any) -> httpx.AsyncClient:
        fake = fake or FakeTmsServer(rpm_limit=1000)
        fake.register_tenant(_KEY)
        settings = _make_settings(TMS_API_KEY=_KEY, **overrides)
        app = create_app(
            tms_client_factory=_build_tms_factory(fake, db_engine), settings_override=settings
        )
        _override_db(app, db_session)
        client = _make_async_client(app)
        opened.append(client)
        return client

    yield _make
    for client in opened:
        await client.aclose()


async def _shipment_count(session: AsyncSession) -> int:
    return (
        await session.execute(
            select(func.count(Shipment.id)).where(Shipment.tms_key_hash == _TENANT)
        )
    ).scalar_one()


async def test_secret_path_accepts_delivery_without_header_and_is_not_logged(
    make_client: Any, caplog: pytest.LogCaptureFixture
) -> None:
    client = make_client(TMS_WEBHOOK_SECRET=_SECRET)
    token = webhook_path_token(_SECRET)
    assert _SECRET not in token
    with caplog.at_level(logging.INFO):
        ok = await client.post(f"/api/webhooks/tms/{token}", json=_payload("AWBW1"))
        wrong = await client.post("/api/webhooks/tms/not-the-token", json=_payload("AWBW2"))
        no_header = await client.post("/api/webhooks/tms", json=_payload("AWBW3"))
    assert ok.status_code == 200 and ok.json()["conversation_id"]
    assert wrong.status_code == 404
    assert no_header.status_code == 401
    app_logs = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("app"))
    assert "/api/webhooks/tms/" in app_logs
    assert token not in app_logs


async def test_secret_path_is_closed_when_no_secret_is_set(make_client: Any) -> None:
    client = make_client(TMS_WEBHOOK_SECRET="")
    resp = await client.post(
        f"/api/webhooks/tms/{webhook_path_token('')}", json=_payload("AWBW1")
    )
    assert resp.status_code == 404


async def test_unrecognised_payload_logs_key_names_only(
    make_client: Any, caplog: pytest.LogCaptureFixture
) -> None:
    client = make_client()
    with caplog.at_level(logging.WARNING):
        resp = await client.post(
            "/api/webhooks/tms", json={"event": "ndr.created", "record": _payload("AWBW1")}
        )
    assert resp.status_code == 422
    assert "keys=event,record" in caplog.text
    assert "Test Person" not in caplog.text and "9000000777" not in caplog.text


async def test_webhook_over_the_open_cap_leaves_the_ndr_for_polling(
    make_client: Any, db_session: AsyncSession
) -> None:
    client = make_client(MAX_OPEN_CONVERSATIONS=1)
    first = await client.post("/api/webhooks/tms", json=_payload("AWBW1"))
    assert first.json()["conversation_id"]
    held = await client.post("/api/webhooks/tms", json=_payload("AWBW2"))
    assert held.status_code == 200
    assert held.json() == {"ok": True, "deduped": False, "held": True, "awb": "AWBW2"}
    # A row without a conversation would make the poll treat it as already handled.
    assert await _shipment_count(db_session) == 1
    again = await client.post("/api/webhooks/tms", json=_payload("AWBW1"))
    assert again.json()["deduped"] is True


async def test_spawn_reuses_conversation_opened_first_by_the_webhook(
    make_client: Any, db_session: AsyncSession
) -> None:
    fake = FakeTmsServer(rpm_limit=1000)
    client = make_client(fake)
    original = TmsClient.create_sandbox_ndr

    async def create_then_deliver(self: TmsClient, **kwargs: Any) -> dict[str, Any]:
        row = await original(self, **kwargs)
        event = TmsNdrEvent.model_validate(row)
        shipment, _ = await ingest_shipment_from_ndr(
            db_session, event, _TENANT, source="webhook"
        )
        await Orchestrator(_make_settings()).start_conversation(
            db_session, shipment, channel="whatsapp_web"
        )
        return row

    with patch.object(TmsClient, "create_sandbox_ndr", create_then_deliver):
        resp = await client.post("/api/chat/spawn", json={"language": "en"})
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["messages"]) == 1

    convs = (
        await db_session.execute(select(Conversation).where(Conversation.tms_key_hash == _TENANT))
    ).scalars().all()
    assert [str(c.id) for c in convs] == [body["conversation_id"]]
    phone_hash = (
        await db_session.execute(
            select(Shipment.customer_phone_hash).where(Shipment.awb == body["awb"])
        )
    ).scalar_one()
    assert phone_hash != hash_phone(_SHARED_PHONE)


async def test_registration_uses_the_secret_path() -> None:
    client = AsyncMock()
    settings = _make_settings(
        TMS_WEBHOOK_PUBLIC_URL="https://ndr.example.com/", TMS_WEBHOOK_SECRET=_SECRET
    )
    assert await register_webhook_once(client, settings) is True
    client.register_webhook.assert_awaited_once_with(
        f"https://ndr.example.com/api/webhooks/tms/{webhook_path_token(_SECRET)}"
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"TMS_WEBHOOK_PUBLIC_URL": ""},
        {"TMS_WEBHOOK_PUBLIC_URL": "https://ndr.example.com", "TMS_WEBHOOK_SECRET": ""},
        {"TMS_WEBHOOK_PUBLIC_URL": "https://ndr.example.com", "TMS_WEBHOOK_SECRET": "short"},
        {"TMS_WEBHOOK_PUBLIC_URL": "http://ndr.example.com", "TMS_WEBHOOK_SECRET": _SECRET},
    ],
)
async def test_registration_is_skipped_unless_safely_configured(overrides: dict[str, str]) -> None:
    client = AsyncMock()
    assert await register_webhook_once(client, _make_settings(**overrides)) is True
    client.register_webhook.assert_not_awaited()


async def test_worker_retries_registration_until_it_succeeds() -> None:
    register = AsyncMock(side_effect=[TmsRetryableError("down"), {"url": "x"}])
    settings = _make_settings(
        TMS_API_KEY=_KEY,
        TMS_WEBHOOK_PUBLIC_URL="https://ndr.example.com",
        TMS_WEBHOOK_SECRET=_SECRET,
    )
    with (
        patch("app.worker.configure_logging"),
        patch("app.worker.get_settings", return_value=settings),
        patch("app.worker.get_session_factory", return_value=AsyncMock()),
        patch("app.worker.poll_once", AsyncMock(return_value=0)),
        patch("app.worker.run_timers_once", AsyncMock(return_value=(0, 0))),
        patch("app.worker._wait_for_shutdown", AsyncMock(side_effect=[False, False, True])),
        patch.object(TmsClient, "register_webhook", register),
    ):
        await main()
    assert register.await_count == 2
