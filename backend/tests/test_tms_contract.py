"""Parsing tests against the live TMS response shapes (invented values)."""

from collections.abc import AsyncGenerator, Callable
from decimal import Decimal
from typing import Any

import httpx
import pytest
import pytest_asyncio
from pydantic import ValidationError

from app.api.webhook_routes import ndr_event_from_shipment
from app.tms.client import TmsClient, TmsContractError
from app.tms.schemas import TmsNdrPage, TmsShipment

_NAME = "Kavya Testperson"
_PHONE = "9000000123"
_LINE1 = "7, Invented Street"


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "ndr_id": "NDRT0001",
        "awb": "DLVT0001",
        "brand": "Plum",
        "reason_code": "CUSTOMER_REFUSED",
        "courier_remark": "Customer refused",
        "attempt_no": 2,
        "attempted_at": "2026-12-25T10:00:00.000Z",
        "payment_mode": "COD",
        "cod_amount": 450,
        "customer": {"name": _NAME, "phone": _PHONE, "preferred_language": "ta"},
        "address": {"line1": _LINE1, "city": "Chennai", "pincode": "600001"},
        "items": [
            {"sku": "SKU1", "name": "Face Wash", "qty": 1},
            {"sku": "SKU2", "name": "Lip Balm", "qty": 3},
        ],
    }
    row.update(overrides)
    return row


def _page(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"data": list(rows), "page": 1, "per_page": 50, "total": len(rows), "next_page": None}


class _NoLimit:
    async def acquire(self, _key: str) -> None:
        return None

    async def set_backoff(self, _key: str, _seconds: float) -> None:
        return None


@pytest_asyncio.fixture
async def client_for() -> AsyncGenerator[Callable[[Any], TmsClient], None]:
    """Build TmsClients whose every request returns the given JSON body."""
    opened: list[httpx.AsyncClient] = []

    def _build(body: Any) -> TmsClient:
        http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, json=body))
        )
        opened.append(http_client)
        return TmsClient(
            "http://tms.test", "contract-key", _NoLimit(), http_client=http_client, max_retries=0
        )

    yield _build
    for http_client in opened:
        await http_client.aclose()


def test_feed_row_maps_nested_customer_address_and_items() -> None:
    event = TmsNdrPage.model_validate(_page(_row())).items[0]

    assert event.brand_name == "Plum"
    assert event.reason_code == "CUSTOMER_REFUSED"
    assert event.customer_name == _NAME
    assert event.customer_phone == _PHONE
    assert event.preferred_language == "ta"
    assert event.address_line1 == _LINE1
    assert event.city == "Chennai"
    assert event.pincode == "600001"
    assert event.cod_amount == Decimal("450")
    assert event.item_summary == "Face Wash, Lip Balm x3"
    assert event.status == "open"


def test_feed_row_with_null_language_parses() -> None:
    row = _row(customer={"name": _NAME, "phone": _PHONE, "preferred_language": None})
    event = TmsNdrPage.model_validate(_page(row)).items[0]
    assert event.preferred_language is None
    assert event.customer_phone == _PHONE


@pytest.mark.parametrize("body", [{"items": [_row()], "page": 1}, {"page": 1}, {"data": None}])
def test_feed_without_data_list_is_rejected(body: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        TmsNdrPage.model_validate(body)


def test_shipment_maps_address_and_next_attempt() -> None:
    shipment = TmsShipment.model_validate(
        {
            "awb": "DLVT0001",
            "brand": "Plum",
            "status": "REATTEMPT_SCHEDULED",
            "payment_mode": "COD",
            "cod_amount": 450,
            "address": {
                "line1": _LINE1,
                "landmark": "Blue Gate",
                "city": "Chennai",
                "pincode": "600001",
            },
            "next_attempt": {"date": "2026-12-26", "slot": "morning"},
            "opted_out": False,
            "timeline": [],
        }
    )
    assert shipment.address_line1 == _LINE1
    assert shipment.landmark == "Blue Gate"
    assert shipment.city == "Chennai"
    assert shipment.pincode == "600001"
    assert shipment.next_attempt == {"date": "2026-12-26", "slot": "morning"}


async def test_client_raises_contract_error_instead_of_ingesting_nothing(
    client_for: Callable[[Any], TmsClient],
) -> None:
    client = client_for({"items": [_row()], "page": 1, "next_page": None})
    with pytest.raises(TmsContractError):
        await client.list_open_ndrs()
    with pytest.raises(TmsContractError):
        await client.get_ndr_by_awb("DLVT0001")


async def test_contract_error_never_carries_customer_data(
    client_for: Callable[[Any], TmsClient],
) -> None:
    bad_row = _row()
    del bad_row["reason_code"]
    with pytest.raises(TmsContractError) as feed_error:
        await client_for(_page(bad_row)).list_open_ndrs()
    with pytest.raises(TmsContractError) as shipment_error:
        await client_for({"awb": "DLVT0001", "address": {"line1": _LINE1}}).get_shipment(
            "DLVT0001"
        )

    for caught in (feed_error, shipment_error):
        assert caught.value.__cause__ is None
        assert caught.value.__suppress_context__ is True
        for secret in (_NAME, _PHONE, _LINE1):
            assert secret not in str(caught.value)


def _shipment_with_timeline(*timeline: dict[str, Any], **overrides: Any) -> TmsShipment:
    return TmsShipment.model_validate(
        {
            "awb": "DLVT0002",
            "brand": "Plum",
            "status": "NDR",
            "payment_mode": "COD",
            "cod_amount": 450,
            "address": {"line1": _LINE1, "city": "Chennai", "pincode": "600001"},
            "next_attempt": None,
            "opted_out": False,
            "timeline": list(timeline),
            **overrides,
        }
    )


def test_shipment_fallback_takes_reason_from_last_delivery_failure() -> None:
    event = ndr_event_from_shipment(
        _shipment_with_timeline(
            {"at": "2026-12-23T09:00:00.000Z", "event": "DELIVERY_FAILED", "detail": "DOOR_LOCKED"},
            {
                "at": "2026-12-24T09:00:00.000Z",
                "event": "DELIVERY_FAILED",
                "detail": "CUSTOMER_REFUSED",
            },
            {
                "at": "2026-12-24T10:00:00.000Z",
                "event": "PAYMENT_LINK_SENT",
                "detail": "https://pay.example/x",
            },
        )
    )
    assert event.reason_code == "CUSTOMER_REFUSED"
    assert event.address_line1 == _LINE1
    assert event.pincode == "600001"


def test_shipment_fallback_prefers_explicit_reason_and_warns_when_none(
    caplog: pytest.LogCaptureFixture,
) -> None:
    failed = {"at": "2026-12-24T09:00:00.000Z", "event": "DELIVERY_FAILED", "detail": "DOOR_LOCKED"}
    explicit = _shipment_with_timeline(failed, reason_code="WRONG_ADDRESS")
    assert ndr_event_from_shipment(explicit).reason_code == "WRONG_ADDRESS"
    assert not caplog.records

    unknown = ndr_event_from_shipment(_shipment_with_timeline())
    assert unknown.reason_code == "CUSTOMER_NOT_REACHABLE"
    assert "shipment_fallback_reason_unknown" in caplog.text
