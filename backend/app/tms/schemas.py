"""Pydantic schemas for Dellivery TMS API responses."""

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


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


class TmsNdrPage(BaseModel):
    """Paginated response envelope from GET /v1/ndr."""

    model_config = ConfigDict(extra="allow")

    items: list[TmsNdrEvent] = Field(default_factory=list)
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
    scheduled_reattempt: dict[str, Any] | None = None
    timeline: list[dict[str, Any]] = Field(default_factory=list)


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
