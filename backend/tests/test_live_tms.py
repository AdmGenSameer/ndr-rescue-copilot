"""Contract tests against the real TMS sandbox: ``pytest -m live_tms`` (off by default).

Creates its own sandbox tenant, so it never uses a configured key or its rate limit.
Makes about 20 requests, below the 30 a minute the TMS allows.
"""

from collections.abc import AsyncGenerator, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.language import Language
from app.agent.templates import render_template
from app.api.webhook_routes import ingest_shipment_from_ndr
from app.core.config import Settings
from app.core.crypto import hash_phone, hash_tms_key
from app.models.schema import Shipment
from app.models.seed import seed_default_brands
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient
from app.tms.feed import NdrFeedPoller
from app.tms.schemas import TmsNdrEvent
from app.tms.writeback import _reconcile_shipment_write, execute_idempotent_write
from tests.test_api_eval import _make_async_client, _make_settings, _override_db

pytestmark = pytest.mark.live_tms

_BASE_URL = Settings.model_fields["TMS_BASE_URL"].default
_CASES = {
    "CUSTOMER_NOT_REACHABLE": "hi",
    "ADDRESS_ISSUE": "ta",
    "FUTURE_DELIVERY_REQUESTED": "hinglish",
    "CUSTOMER_REFUSED": "en",
    "COD_NOT_READY": "en",
}


class _NoLimit:
    """The fresh tenant's whole budget belongs to this module."""

    async def acquire(self, _key: str) -> None:
        return None

    async def set_backoff(self, _key: str, _seconds: float) -> None:
        return None


def _post(client: httpx.Client, path: str, body: dict[str, Any]) -> dict[str, Any]:
    for _ in range(5):  # the sandbox returns random 5xx
        response = client.post(path, json=body)
        if response.status_code < 500:
            break
    response.raise_for_status()
    return response.json()


@pytest.fixture(scope="module")
def live() -> Iterator[tuple[str, dict[str, TmsNdrEvent]]]:
    """A fresh tenant key plus one new NDR per reason code."""
    with httpx.Client(base_url=_BASE_URL, timeout=20) as http_client:
        key = _post(http_client, "/v1/sandbox/tenants", {"name": "contract-test"})["api_key"]
        http_client.headers["Authorization"] = f"Bearer {key}"
        created = {
            reason: TmsNdrEvent.model_validate(
                _post(
                    http_client,
                    "/v1/sandbox/ndr",
                    {"reason_code": reason, "language": language, "customer_name": "Test Person"},
                )
            )
            for reason, language in _CASES.items()
        }
        yield key, created


@pytest_asyncio.fixture
async def client(live: Any) -> AsyncGenerator[TmsClient, None]:
    async with TmsClient(_BASE_URL, live[0], _NoLimit(), base_backoff=0.2) as tms_client:
        yield tms_client


async def test_first_page_parses_fifty_rows(client: TmsClient) -> None:
    page = await client.list_ndr_page(1)
    assert len(page.items) == 50
    assert page.total is not None and page.total > 2000
    assert all(row.customer_phone and row.address_line1 and row.pincode for row in page.items)


async def test_poller_finds_new_ndrs_with_reason_language_and_phone(
    client: TmsClient, live: Any
) -> None:
    async def none_known(_events: list[TmsNdrEvent]) -> set[str]:
        return set()

    poller = NdrFeedPoller(
        client, pages_per_cycle=2, min_gap_seconds=0, full_sweep_seconds=1800
    )
    assert await poller.read_cycle(none_known) == 2
    for reason, language in _CASES.items():
        event = poller.held[live[1][reason].ndr_id]
        assert event.reason_code == reason
        assert event.preferred_language == language
        assert event.customer_phone and len(event.customer_phone) == 10
        assert event.brand_name != "Unknown"
        # Newly created NDRs are the most recent, so they are opened first.
        assert event.ndr_id in {e.ndr_id for e in poller.newest_first()[: len(_CASES)]}


async def test_refused_ndr_opens_in_english_through_the_eval_hook(
    live: Any, db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    from app.main import create_app

    await seed_default_brands(db_session)
    await db_session.commit()
    key, created = live
    event = created["CUSTOMER_REFUSED"]
    app = create_app(
        tms_client_factory=lambda api_key: TmsClient(_BASE_URL, api_key, _NoLimit()),
        settings_override=_make_settings(TMS_BASE_URL=_BASE_URL),
    )
    _override_db(app, db_session)
    async with _make_async_client(app) as http_client:
        response = await http_client.post(
            "/api/eval/conversations", json={"awb": event.awb, "tms_api_key": key}
        )
    assert response.status_code == 200, response.text
    expected = render_template(
        "opener_customer_refused",
        Language.EN,
        brand_name=event.brand_name,
        awb=event.awb,
        cod_amount=f"{event.cod_amount:.2f}" if event.cod_amount is not None else "",
    )
    assert [m["text"] for m in response.json()["messages"]] == [expected]
    stored = (
        await db_session.execute(
            select(Shipment.customer_phone_hash).where(Shipment.awb == event.awb)
        )
    ).scalar_one()
    assert stored != hash_phone(event.customer_phone or "")


async def test_ingest_write_and_reconcile_against_live_state(
    client: TmsClient, live: Any, db_session: AsyncSession
) -> None:
    await seed_default_brands(db_session)
    event = live[1]["CUSTOMER_NOT_REACHABLE"]
    shipment, created = await ingest_shipment_from_ndr(
        db_session, event, hash_tms_key(live[0]), source="poll"
    )
    assert created
    conv, replies = await Orchestrator(_make_settings()).start_conversation(
        db_session, shipment, channel="whatsapp_web"
    )
    assert replies and conv.language == "hi"

    day = datetime.now(UTC).astimezone(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=1)
    if day.weekday() == 6:
        day += timedelta(days=1)
    payload = {"date": day.isoformat(), "slot": "morning", "note": ""}
    result = await execute_idempotent_write(
        db_session,
        client,
        shipment,
        conv.id,
        "reattempt",
        f"/v1/shipments/{event.awb}/reattempt",
        payload,
    )
    assert result.ok
    after = await client.get_shipment(event.awb)
    assert after.next_attempt == {"date": payload["date"], "slot": "morning"}
    assert _reconcile_shipment_write(after, "reattempt", payload)[0] is True
    evening = {**payload, "slot": "evening"}
    assert _reconcile_shipment_write(after, "reattempt", evening)[0] is False
