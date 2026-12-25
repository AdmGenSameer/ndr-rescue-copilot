"""Pydantic schemas for Dellivery TMS API responses."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


# Nested live field -> flat field used across the app.
_NESTED_FIELDS: tuple[tuple[str, str, str], ...] = (
    ("customer", "name", "customer_name"),
    ("customer", "phone", "customer_phone"),
    ("customer", "preferred_language", "preferred_language"),
    ("address", "line1", "address_line1"),
    ("address", "landmark", "landmark"),
    ("address", "city", "city"),
    ("address", "pincode", "pincode"),
)


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _summarize_items(items: Any) -> str | None:
    """Render ``[{sku, name, qty}]`` as e.g. ``"Face Wash, Lip Balm x3"``."""
    if not isinstance(items, list):
        return None
    parts: list[str] = []
    for item in items:
        if not isinstance(item, dict) or _is_blank(item.get("name")):
            continue
        name = str(item["name"]).strip()
        qty = item.get("qty")
        parts.append(f"{name} x{qty}" if isinstance(qty, int) and qty > 1 else name)
    return ", ".join(parts) or None


def _normalize_live_tms_aliases(data: Any) -> Any:
    """Flatten live TMS fields (brand, customer, address, items) onto canonical names.

    An explicit flat value always wins over its nested or aliased counterpart.
    """
    if not isinstance(data, dict):
        return data

    normalized = dict(data)

    def _fill(target: str, value: Any) -> None:
        if _is_blank(normalized.get(target)) and not _is_blank(value):
            normalized[target] = value.strip() if isinstance(value, str) else value

    _fill("brand_name", normalized.get("brand"))
    for parent, child, target in _NESTED_FIELDS:
        nested = normalized.get(parent)
        if isinstance(nested, dict):
            _fill(target, nested.get(child))
    _fill("item_summary", _summarize_items(normalized.get("items")))
    return normalized


class TmsNdrEvent(BaseModel):
    """Single NDR event returned by GET /v1/ndr or POST /v1/sandbox/ndr."""

    model_config = ConfigDict(extra="allow")

    ndr_id: str
    awb: str
    brand_name: str = "Unknown"
    reason_code: str
    attempt_no: int = 1
    attempted_at: datetime | None = None
    payment_mode: str = "COD"
    cod_amount: Decimal | None = None
    courier_remark: str | None = None
    customer_name: str | None = None
    customer_phone: str | None = None
    city: str | None = None
    pincode: str | None = None
    address_line1: str | None = None
    preferred_language: str | None = None
    item_summary: str | None = None
    status: str = "open"

    @model_validator(mode="before")
    @classmethod
    def _map_live_aliases(cls, data: Any) -> Any:
        return _normalize_live_tms_aliases(data)


class TmsNdrPage(BaseModel):
    """Paginated response envelope from GET /v1/ndr.

    ``data`` has no default on purpose: a renamed list key must fail loudly instead
    of looking like an empty feed.
    """

    model_config = ConfigDict(extra="allow")

    items: list[TmsNdrEvent] = Field(validation_alias="data")
    page: int = 1
    per_page: int = 50
    total: int | None = None
    next_page: int | None = None


class TmsShipment(BaseModel):
    """Shipment state and timeline returned by GET /v1/shipments/{awb}."""

    model_config = ConfigDict(extra="allow")

    awb: str
    ndr_id: str | None = None
    status: str
    brand_name: str | None = None
    reason_code: str | None = None
    attempt_no: int = 1
    payment_mode: str = "COD"
    cod_amount: Decimal | None = None
    customer_name: str | None = None
    customer_phone: str | None = None
    city: str | None = None
    pincode: str | None = None
    address_line1: str | None = None
    landmark: str | None = None
    preferred_language: str | None = None
    item_summary: str | None = None
    opted_out: bool = False
    next_attempt: dict[str, Any] | None = None
    scheduled_reattempt: dict[str, Any] | None = None
    timeline: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _map_live_aliases(cls, data: Any) -> Any:
        return _normalize_live_tms_aliases(data)


class TmsPincodeResult(BaseModel):
    """Serviceability response from GET /v1/pincodes/{pincode}."""

    model_config = ConfigDict(extra="allow")

    pincode: str
    serviceable: bool
    cod_available: bool = True
    city: str | None = None
    state: str | None = None
    message: str | None = None


class TmsWriteResult(BaseModel):
    """Normalized result returned by TMS write endpoints."""

    model_config = ConfigDict(extra="allow")

    ok: bool = True
    awb: str | None = None
    action: str | None = None
    status: str | None = None
    idempotency_key: str | None = None
    deduped: bool = False
    data: dict[str, Any] = Field(default_factory=dict)
