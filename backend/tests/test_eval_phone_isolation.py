"""Sandbox NDRs all share one phone, so eval opt-outs are isolated per shipment (task 1.6)."""

from collections.abc import AsyncGenerator
from typing import Any

import httpx
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.webhook_routes import ingest_shipment_from_ndr
from app.core.crypto import hash_phone, hash_tms_key
from app.models.schema import OptOut, Shipment
from app.models.seed import seed_default_brands
from app.services.orchestrator import Orchestrator
from app.tms.schemas import TmsNdrEvent
from tests.fake_tms import FakeTmsServer
from tests.test_api_eval import (
    _build_tms_factory,
    _make_async_client,
    _make_settings,
    _override_db,
)

_KEY = "dlv_eval_phone_key"
_TENANT = hash_tms_key(_KEY)
_SHARED_PHONE = "9000000001"


def _record(awb: str) -> dict[str, Any]:
    return {
        "awb": awb,
        "ndr_id": f"NDR-{awb}",
        "brand_name": "boAt",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "customer_name": "Test Person",
        "customer_phone": _SHARED_PHONE,
        "preferred_language": "en",
        "city": "Pune",
        "pincode": "411021",
        "address_line1": "House 5",
    }


@pytest_asyncio.fixture
async def eval_client(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> AsyncGenerator[httpx.AsyncClient, None]:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()
    fake = FakeTmsServer(rpm_limit=1000)
    fake.register_tenant(_KEY)
    for awb in ("AWBA", "AWBB", "AWBC"):
        fake.seed_shipment(_KEY, _record(awb))
    app = create_app(
        tms_client_factory=_build_tms_factory(fake, db_engine),
        settings_override=_make_settings(),
    )
    _override_db(app, db_session)
    async with _make_async_client(app) as client:
        yield client


async def _start(client: httpx.AsyncClient, awb: str) -> tuple[str, list[str]]:
    resp = await client.post("/api/eval/conversations", json={"awb": awb, "tms_api_key": _KEY})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["conversation_id"], [m["text"] for m in body["messages"]]


async def _stop(client: httpx.AsyncClient, conv_id: str) -> None:
    resp = await client.post(f"/api/eval/conversations/{conv_id}/messages", json={"text": "STOP"})
    assert resp.status_code == 200, resp.text


async def _phone_hash(session: AsyncSession, awb: str) -> str | None:
    return (
        await session.execute(
            select(Shipment.customer_phone_hash).where(
                Shipment.tms_key_hash == _TENANT, Shipment.awb == awb
            )
        )
    ).scalar_one()


async def test_stop_is_isolated_per_eval_shipment_and_survives_restart(
    eval_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    conv_a, opener_a = await _start(eval_client, "AWBA")
    assert opener_a
    await _stop(eval_client, conv_a)

    conv_b, opener_b = await _start(eval_client, "AWBB")
    assert opener_b, "STOP on A must not silence B"
    await _stop(eval_client, conv_b)

    stored = (
        await db_session.execute(
            select(func.count()).select_from(OptOut).where(OptOut.tms_key_hash == _TENANT)
        )
    ).scalar_one()
    assert stored == 2, "the second STOP must be stored too"

    assert (await _start(eval_client, "AWBA"))[1] == []
    assert (await _start(eval_client, "AWBB"))[1] == []


async def test_eval_start_never_replaces_a_real_customers_phone_hash(
    eval_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    event = TmsNdrEvent.model_validate({**_record("AWBC"), "status": "open"})
    await ingest_shipment_from_ndr(db_session, event, _TENANT, source="poll")
    await db_session.commit()

    # Twice: a first start that relabelled the row as eval would unprotect the second.
    for _ in range(2):
        await _start(eval_client, "AWBC")
        assert await _phone_hash(db_session, "AWBC") == hash_phone(_SHARED_PHONE)

    source = (
        await db_session.execute(
            select(Shipment.source).where(
                Shipment.tms_key_hash == _TENANT, Shipment.awb == "AWBC"
            )
        )
    ).scalar_one()
    assert source == "poll"


async def test_real_stop_still_blocks_every_shipment_with_that_phone(
    eval_client: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    db_session.add(OptOut(tms_key_hash=_TENANT, phone_hash=hash_phone(_SHARED_PHONE)))
    await db_session.commit()
    orchestrator = Orchestrator(_make_settings())
    for awb in ("AWBR1", "AWBR2"):
        event = TmsNdrEvent.model_validate({**_record(awb), "status": "open"})
        shipment, _ = await ingest_shipment_from_ndr(db_session, event, _TENANT, source="poll")
        conv, replies = await orchestrator.start_conversation(
            db_session, shipment, channel="whatsapp_web"
        )
        assert replies == []
        assert conv.opted_out is True
