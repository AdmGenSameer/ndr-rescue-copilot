"""Reusable in-process fake flaky TMS matching the Dellivery sandbox API contract."""

from collections import deque
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
import math
import re
import time
from typing import Any, Literal
from uuid import uuid4

import httpx
from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

_PINCODE_RE = re.compile(r"^\d{6}$")
_TIMEOUT_SENTINEL_HEADER = "X-Fake-Simulate-Timeout"


def _iso_ms(moment: datetime) -> str:
    """Format like the live TMS: ISO UTC with milliseconds and a trailing Z."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _wire_amount(raw: Any) -> int | float:
    """The live TMS sends ``cod_amount`` as a JSON number, not a string."""
    amount = float(raw)
    return int(amount) if amount.is_integer() else amount


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code, content={"error": {"code": code, "message": message}}
    )


def _wire_address(record: dict[str, Any]) -> dict[str, Any]:
    address = {"line1": record["address_line1"]}
    # ``landmark`` is absent (not null) until an address update sets one.
    if record["landmark"]:
        address["landmark"] = record["landmark"]
    address["city"] = record["city"]
    address["pincode"] = record["pincode"]
    return address


def _wire_ndr_row(record: dict[str, Any], *, with_status: bool = False) -> dict[str, Any]:
    """One row of ``GET /v1/ndr`` (also the bare body of ``POST /v1/sandbox/ndr``).

    The address stays as first reported after an address update (checked live).
    UNVERIFIED: that payment_mode also stays as first reported after a prepaid switch.
    """
    row = {
        "ndr_id": record["ndr_id"],
        "awb": record["awb"],
        "brand": record["brand_name"],
        "reason_code": record["reason_code"],
        "courier_remark": record["courier_remark"],
        "attempt_no": record["attempt_no"],
        "attempted_at": record["attempted_at"],
        "payment_mode": record["ndr_payment_mode"],
        "cod_amount": record["cod_amount"],
        "customer": {
            "name": record["customer_name"],
            "phone": record["customer_phone"],
            "preferred_language": record["preferred_language"],
        },
        "address": deepcopy(record["ndr_address"]),
        "items": deepcopy(record["items"]),
    }
    if with_status:
        row["status"] = record["ndr_status"]
    return row


def _wire_shipment(record: dict[str, Any]) -> dict[str, Any]:
    """Body of ``GET /v1/shipments/{awb}``: no customer block and no top-level reason."""
    body = {
        "awb": record["awb"],
        "brand": record["brand_name"],
        "status": record["status"],
        "payment_mode": record["payment_mode"],
        "cod_amount": record["cod_amount"],
        "address": _wire_address(record),
        "next_attempt": deepcopy(record["next_attempt"]),
        "opted_out": record["opted_out"],
        "timeline": deepcopy(record["timeline"]),
    }
    if record["payment_link"]:
        body["payment_link"] = record["payment_link"]
    return body


def _wire_write_response(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "awb": record["awb"],
        "status": record["status"],
        "next_attempt": deepcopy(record["next_attempt"]),
        "address": _wire_address(record),
        "payment_mode": record["payment_mode"],
        "payment_link": record["payment_link"],
        "opted_out": record["opted_out"],
    }


@dataclass
class _TenantState:
    api_key: str
    name: str = "sandbox-tenant"
    shipments: dict[str, dict[str, Any]] = field(default_factory=dict)
    idempotency_cache: dict[tuple[str, str, str], tuple[int, dict[str, Any]]] = field(
        default_factory=dict
    )
    request_timestamps: deque[float] = field(default_factory=deque)
    webhooks: list[str] = field(default_factory=list)


class _SimulatedTimeoutTransport(httpx.AsyncBaseTransport):
    """Wraps ASGITransport to turn lost-write sentinels into real httpx.ReadTimeout."""

    def __init__(self, inner: httpx.ASGITransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        if response.headers.get(_TIMEOUT_SENTINEL_HEADER) == "1":
            await response.aclose()
            raise httpx.ReadTimeout(
                "Simulated lost response after write committed",
                request=request,
            )
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


class FakeTmsServer:
    """In-process FastAPI double for the flaky, rate-limited Dellivery TMS sandbox.

    HTTP bodies copy the shapes observed on the live sandbox on 2026-12-25. The
    ``seed_*`` / ``get_*`` helpers use a flat record instead, for tests only.

    Supports:
    - Multi-tenant isolation keyed by ``Authorization: Bearer <api_key>``
    - Sliding-window per-tenant rate limit (default 30 RPM, ``429`` + ``Retry-After``)
    - Injectable pre-write ``5xx`` failures (``fail_next_5xx``)
    - Injectable lost-response-after-write (``lose_next_write_response``), mutating
      state and caching ``Idempotency-Key`` before raising ``httpx.ReadTimeout``
      (via ``fake.transport()``) or returning ``504`` (via direct ``ASGITransport``)
    - Exact ``Idempotency-Key`` dedup (and duplicate mutation when header is omitted)
    """

    def __init__(
        self,
        rpm_limit: int = 30,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if rpm_limit <= 0:
            raise ValueError("rpm_limit must be positive")
        self.rpm_limit = rpm_limit
        self._clock = clock or time.monotonic
        self._tenants: dict[str, _TenantState] = {}
        self._pincodes: dict[str, dict[str, Any]] = {}
        self._fail_5xx_queue: deque[tuple[int, bool]] = deque()
        self._lost_write_queue: deque[Literal["timeout", "504"]] = deque()
        self._request_log: list[dict[str, Any]] = []
        self.app = self._build_app()

    def transport(self) -> httpx.AsyncBaseTransport:
        """Return an httpx transport that raises ReadTimeout on lost write responses."""
        return _SimulatedTimeoutTransport(httpx.ASGITransport(app=self.app))

    def register_tenant(self, api_key: str, name: str = "sandbox-tenant") -> None:
        """Register a tenant API key idempotently."""
        if api_key not in self._tenants:
            self._tenants[api_key] = _TenantState(api_key=api_key, name=name)

    def seed_shipment(self, api_key: str, shipment: dict[str, Any]) -> None:
        """Seed or overwrite a shipment from flat fields; ``status`` is the NDR's open/closed."""
        tenant = self._require_registered(api_key)
        awb = shipment["awb"]
        reason_code = shipment.get("reason_code", "CUSTOMER_NOT_REACHABLE")
        attempted_at = shipment.get("attempted_at") or _iso_ms(
            datetime.now(UTC) - timedelta(hours=1)
        )
        payment_mode = shipment.get("payment_mode", "COD")
        record: dict[str, Any] = {
            "awb": awb,
            "ndr_id": shipment.get("ndr_id", f"NDR-{uuid4().hex[:8].upper()}"),
            "ndr_status": shipment.get("status", "open"),
            "ndr_payment_mode": payment_mode,
            "ndr_address": {
                "line1": shipment.get("address_line1"),
                "city": shipment.get("city"),
                "pincode": shipment.get("pincode"),
            },
            "brand_name": shipment.get("brand_name", "Unknown"),
            "reason_code": reason_code,
            "attempt_no": shipment.get("attempt_no", 1),
            "attempted_at": attempted_at,
            "payment_mode": payment_mode,
            "payment_link": None,
            "cod_amount": _wire_amount(shipment.get("cod_amount", 0)),
            "courier_remark": shipment.get("courier_remark"),
            "customer_name": shipment.get("customer_name"),
            "customer_phone": shipment.get("customer_phone"),
            "city": shipment.get("city"),
            "pincode": shipment.get("pincode"),
            "address_line1": shipment.get("address_line1"),
            "landmark": None,
            "preferred_language": shipment.get("preferred_language"),
            "items": deepcopy(
                shipment.get("items", [{"sku": "SKU0001", "name": "Test Item", "qty": 1}])
            ),
            "status": "NDR",
            "opted_out": False,
            "next_attempt": None,
            "timeline": [
                {"at": attempted_at, "event": "DELIVERY_FAILED", "detail": reason_code}
            ],
        }
        tenant.shipments[awb] = record

    def seed_pincode(self, pincode: str, serviceable: bool = True) -> None:
        """Seed pincode serviceability."""
        self._pincodes[pincode] = {
            "pincode": pincode,
            "valid": True,
            "serviceable": serviceable,
        }

    def fail_next_5xx(
        self, count: int = 1, status_code: int = 500, *, writes_only: bool = False
    ) -> None:
        """Queue ``count`` pre-execution 5xx failures; ``writes_only`` lets reads through."""
        if status_code < 500 or status_code >= 600:
            raise ValueError("status_code must be a 5xx error")
        for _ in range(max(0, count)):
            self._fail_5xx_queue.append((status_code, writes_only))

    def lose_next_write_response(
        self,
        count: int = 1,
        *,
        mode: Literal["timeout", "504"] = "timeout",
    ) -> None:
        """Queue ``count`` lost responses after mutating and caching write state."""
        for _ in range(max(0, count)):
            self._lost_write_queue.append(mode)

    def get_shipment_state(self, api_key: str, awb: str) -> dict[str, Any] | None:
        """Return a deep copy of a tenant's shipment state for test assertions."""
        tenant = self._tenants.get(api_key)
        if tenant is None or awb not in tenant.shipments:
            return None
        return deepcopy(tenant.shipments[awb])

    def get_timeline(self, api_key: str, awb: str) -> list[dict[str, Any]]:
        """Return a deep copy of a shipment's timeline entries."""
        state = self.get_shipment_state(api_key, awb)
        if state is None:
            return []
        return list(state.get("timeline", []))

    def get_write_events(self, api_key: str, awb: str) -> list[dict[str, Any]]:
        """Return timeline entries created by write-backs (not the original failure)."""
        return [e for e in self.get_timeline(api_key, awb) if e["event"] != "DELIVERY_FAILED"]

    def get_request_log(self, api_key: str | None = None) -> list[dict[str, Any]]:
        """Return recorded requests (optionally filtered by tenant key)."""
        if api_key is None:
            return list(self._request_log)
        return [entry for entry in self._request_log if entry["api_key"] == api_key]

    def _require_registered(self, api_key: str) -> _TenantState:
        tenant = self._tenants.get(api_key)
        if tenant is None:
            raise KeyError(f"Tenant not registered: {api_key!r}")
        return tenant

    def _authenticate(self, authorization: str | None) -> _TenantState:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing Bearer token")
        token = authorization.removeprefix("Bearer ").strip()
        tenant = self._tenants.get(token)
        if tenant is None:
            raise HTTPException(status_code=401, detail="Invalid API key")
        return tenant

    def _check_rate_limit(self, tenant: _TenantState) -> JSONResponse | None:
        now = self._clock()
        cutoff = now - 60.0
        while tenant.request_timestamps and tenant.request_timestamps[0] <= cutoff:
            tenant.request_timestamps.popleft()

        if len(tenant.request_timestamps) >= self.rpm_limit:
            retry_after = max(1, math.ceil(60.0 - (now - tenant.request_timestamps[0])))
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded"},
                headers={"Retry-After": str(retry_after)},
            )

        tenant.request_timestamps.append(now)
        return None

    def _maybe_fail_5xx(self, method: str) -> JSONResponse | None:
        if self._fail_5xx_queue and (method == "POST" or not self._fail_5xx_queue[0][1]):
            code, _ = self._fail_5xx_queue.popleft()
            return JSONResponse(
                status_code=code,
                content={"detail": f"Injected transient server error ({code})"},
            )
        return None

    def _maybe_lose_write_response(self) -> JSONResponse | None:
        if not self._lost_write_queue:
            return None
        mode = self._lost_write_queue.popleft()
        headers = {_TIMEOUT_SENTINEL_HEADER: "1"} if mode == "timeout" else {}
        return JSONResponse(
            status_code=504,
            content={"detail": "Simulated lost response after write committed"},
            headers=headers,
        )

    def _preflight(
        self,
        request: Request,
        authorization: str | None,
    ) -> tuple[_TenantState | None, JSONResponse | None]:
        tenant = self._authenticate(authorization)
        self._request_log.append(
            {
                "api_key": tenant.api_key,
                "method": request.method,
                "path": request.url.path,
                "query": request.url.query,
                "idempotency_key": request.headers.get("Idempotency-Key"),
            }
        )
        limited = self._check_rate_limit(tenant)
        if limited is not None:
            return None, limited
        server_err = self._maybe_fail_5xx(request.method)
        if server_err is not None:
            return None, server_err
        return tenant, None

    def _handle_write(
        self,
        request: Request,
        authorization: str | None,
        awb: str,
        event: str,
        idempotency_key: str | None,
        mutate_fn: Callable[[dict[str, Any]], str],
        rejection: JSONResponse | None = None,
    ) -> JSONResponse:
        tenant, error = self._preflight(request, authorization)
        if error is not None:
            return error
        assert tenant is not None

        shipment = tenant.shipments.get(awb)
        if shipment is None:
            return _error(404, "NOT_FOUND", "No such shipment")

        cache_key = (request.method, request.url.path, idempotency_key) if idempotency_key else None
        if cache_key is not None and cache_key in tenant.idempotency_cache:
            lost = self._maybe_lose_write_response()
            if lost is not None:
                return lost
            # The first response is replayed unchanged, even if state has moved on since.
            cached_status, cached_body = tenant.idempotency_cache[cache_key]
            return JSONResponse(
                status_code=cached_status,
                content=deepcopy(cached_body),
                headers={"idempotent-replay": "true"},
            )

        if rejection is not None:
            return rejection

        detail = mutate_fn(shipment)
        shipment["timeline"].append(
            {"at": _iso_ms(datetime.now(UTC)), "event": event, "detail": detail}
        )
        body = _wire_write_response(shipment)
        if cache_key is not None:
            tenant.idempotency_cache[cache_key] = (200, deepcopy(body))

        lost = self._maybe_lose_write_response()
        if lost is not None:
            return lost
        return JSONResponse(status_code=200, content=body)

    def _build_app(self) -> FastAPI:
        app = FastAPI(title="Fake Dellivery TMS")

        @app.post("/v1/sandbox/tenants")
        async def create_tenant(payload: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
            name = str(payload.get("name", "sandbox-tenant"))
            api_key = f"fake_{uuid4().hex}"
            self.register_tenant(api_key, name=name)
            return {"name": name, "api_key": api_key}

        @app.get("/v1/ndr")
        async def list_ndr(
            request: Request,
            authorization: str | None = Header(default=None),
            status: str | None = Query(default=None),
            awb: str | None = Query(default=None),
            page: int = Query(default=1, ge=1),
            per_page: int = Query(default=50, ge=1),
        ) -> JSONResponse:
            tenant, error = self._preflight(request, authorization)
            if error is not None:
                return error
            assert tenant is not None

            per_page = min(per_page, 50)  # The live TMS silently caps the page size.
            items = list(tenant.shipments.values())
            if awb is not None:
                # Live behaviour: ?awb= ignores the status filter.
                items = [s for s in items if s["awb"] == awb]
            elif status is not None:
                items = [s for s in items if s["ndr_status"] == status]

            total = len(items)
            start = (page - 1) * per_page
            end = start + per_page
            slice_items = [
                _wire_ndr_row(s, with_status=awb is not None) for s in items[start:end]
            ]
            next_page = page + 1 if end < total else None

            return JSONResponse(
                status_code=200,
                content={
                    "data": slice_items,
                    "page": page,
                    "per_page": per_page,
                    "total": total,
                    "next_page": next_page,
                },
            )

        @app.get("/v1/shipments/{awb}")
        async def get_shipment(
            awb: str,
            request: Request,
            authorization: str | None = Header(default=None),
        ) -> JSONResponse:
            tenant, error = self._preflight(request, authorization)
            if error is not None:
                return error
            assert tenant is not None

            shipment = tenant.shipments.get(awb)
            if shipment is None:
                return _error(404, "NOT_FOUND", "No such shipment")
            return JSONResponse(status_code=200, content=_wire_shipment(shipment))

        @app.post("/v1/shipments/{awb}/reattempt")
        async def reattempt(
            awb: str,
            request: Request,
            payload: dict[str, Any] = Body(...),
            authorization: str | None = Header(default=None),
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        ) -> JSONResponse:
            def _apply(shipment: dict[str, Any]) -> str:
                when = {"date": payload.get("date"), "slot": payload.get("slot")}
                shipment["next_attempt"] = when
                shipment["status"] = "REATTEMPT_SCHEDULED"
                shipment["ndr_status"] = "closed"
                note = payload.get("note")
                return f"{when['date']} {when['slot']}" + (f": {note}" if note else "")

            rejection = None
            if date.fromisoformat(str(payload.get("date"))).weekday() == 6:
                rejection = _error(422, "SUNDAY", "No deliveries on Sunday")
            return self._handle_write(
                request, authorization, awb, "REATTEMPT_SCHEDULED", idempotency_key, _apply, rejection
            )

        @app.post("/v1/shipments/{awb}/address")
        async def update_address(
            awb: str,
            request: Request,
            payload: dict[str, Any] = Body(...),
            authorization: str | None = Header(default=None),
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        ) -> JSONResponse:
            def _apply(shipment: dict[str, Any]) -> str:
                shipment["address_line1"] = payload.get("line1")
                if payload.get("landmark"):
                    shipment["landmark"] = payload["landmark"]
                if payload.get("city"):
                    shipment["city"] = payload["city"]
                if payload.get("pincode"):
                    shipment["pincode"] = payload["pincode"]
                # An address-only update leaves the status alone and the NDR open.
                return f"{payload.get('line1')}, {payload.get('pincode')}"

            rejection = None
            if not self._pincodes.get(str(payload.get("pincode")), {"serviceable": True})["serviceable"]:
                rejection = _error(422, "NOT_SERVICEABLE", "Pincode is not serviceable")
            return self._handle_write(
                request, authorization, awb, "ADDRESS_UPDATED", idempotency_key, _apply, rejection
            )

        @app.post("/v1/shipments/{awb}/payment-mode")
        async def update_payment_mode(
            awb: str,
            request: Request,
            payload: dict[str, Any] = Body(...),
            authorization: str | None = Header(default=None),
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        ) -> JSONResponse:
            def _apply(shipment: dict[str, Any]) -> str:
                link = f"https://pay.dellivery.example/{shipment['awb']}"
                shipment["payment_mode"] = "PREPAID_PENDING"
                shipment["payment_link"] = link
                return link

            return self._handle_write(
                request, authorization, awb, "PAYMENT_LINK_SENT", idempotency_key, _apply
            )

        @app.post("/v1/shipments/{awb}/rto")
        async def mark_rto(
            awb: str,
            request: Request,
            payload: dict[str, Any] = Body(default_factory=dict),
            authorization: str | None = Header(default=None),
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        ) -> JSONResponse:
            def _apply(shipment: dict[str, Any]) -> str:
                shipment["status"] = "RTO_CONFIRMED"
                shipment["ndr_status"] = "closed"
                return str(payload.get("reason", ""))

            return self._handle_write(
                request, authorization, awb, "RTO_CONFIRMED", idempotency_key, _apply
            )

        @app.post("/v1/shipments/{awb}/opt-out")
        async def opt_out(
            awb: str,
            request: Request,
            authorization: str | None = Header(default=None),
            idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        ) -> JSONResponse:
            def _apply(shipment: dict[str, Any]) -> str:
                shipment["opted_out"] = True
                return ""

            return self._handle_write(
                request, authorization, awb, "CUSTOMER_OPTED_OUT", idempotency_key, _apply
            )

        @app.get("/v1/pincodes/{pincode}")
        async def check_pincode(
            pincode: str,
            request: Request,
            authorization: str | None = Header(default=None),
        ) -> JSONResponse:
            _, error = self._preflight(request, authorization)
            if error is not None:
                return error

            if not _PINCODE_RE.match(pincode):
                return _error(404, "NOT_FOUND", "No such route")

            if pincode in self._pincodes:
                return JSONResponse(status_code=200, content=deepcopy(self._pincodes[pincode]))

            return JSONResponse(
                status_code=200,
                content={
                    "pincode": pincode,
                    "valid": True,
                    "serviceable": True,
                },
            )

        @app.post("/v1/webhooks")
        async def register_webhook(
            request: Request,
            payload: dict[str, Any] = Body(...),
            authorization: str | None = Header(default=None),
        ) -> JSONResponse:
            tenant, error = self._preflight(request, authorization)
            if error is not None:
                return error
            assert tenant is not None

            # The live TMS takes only ``url``; a ``secret`` or ``headers`` field is ignored.
            url = str(payload.get("url", ""))
            tenant.webhooks.append(url)
            return JSONResponse(status_code=200, content={"url": url})

        @app.post("/v1/sandbox/ndr")
        async def create_sandbox_ndr(
            request: Request,
            payload: dict[str, Any] = Body(default_factory=dict),
            authorization: str | None = Header(default=None),
        ) -> JSONResponse:
            tenant, error = self._preflight(request, authorization)
            if error is not None:
                return error
            assert tenant is not None

            suffix = uuid4().hex[:8].upper()
            awb = str(payload.get("awb") or f"SBX{suffix}")
            ndr_id = f"NDR-{suffix}"
            shipment = {
                "awb": awb,
                "ndr_id": ndr_id,
                "brand_name": payload.get("brand_name", "boAt"),
                "reason_code": payload.get("reason_code", "CUSTOMER_NOT_REACHABLE"),
                "attempt_no": int(payload.get("attempt_no", 1)),
                "payment_mode": "COD",
                "cod_amount": (payload.get("cod_amount", "799.00")),
                "customer_name": payload.get("customer_name"),
                "city": payload.get("city", "Bengaluru"),
                "pincode": payload.get("pincode", "560001"),
                "preferred_language": payload.get("language"),
                "status": "open",
                "customer_phone": "9000000001",
                "address_line1": "1, Test Lane",
            }
            self.seed_shipment(tenant.api_key, shipment)
            return JSONResponse(
                status_code=201, content=_wire_ndr_row(tenant.shipments[awb])
            )

        return app
