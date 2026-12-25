"""Resilient async HTTP client for the Dellivery TMS sandbox API."""

import asyncio
from collections.abc import Awaitable, Callable
import logging
import random
import time
from typing import Any, TypeVar
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ValidationError

from app.core.crypto import hash_tms_key
from app.core.logging import scrub_pii
from app.tms.rate_limiter import PostgresRateLimiter, parse_retry_after
from app.tms.schemas import (
    TmsNdrEvent,
    TmsNdrPage,
    TmsPincodeResult,
    TmsShipment,
    TmsWriteResult,
)

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = frozenset({408, 429})
_MIN_ROWS_FOR_CONTRACT_ERROR = 5

_ModelT = TypeVar("_ModelT", bound=BaseModel)


class TmsError(Exception):
    """Base error raised by TmsClient without leaking raw credentials or PII."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        method: str | None = None,
        path: str | None = None,
        attempts: int = 0,
    ) -> None:
        safe_message = scrub_pii(message)
        super().__init__(safe_message)
        self.safe_detail = safe_message
        self.status_code = status_code
        self.method = method
        self.path = path
        self.attempts = attempts


class TmsPermanentError(TmsError):
    """Terminal 4xx client error (excluding 408 and 429) that must not be retried."""


class TmsRetryableError(TmsError):
    """Transient error (408, 429, 5xx, timeout, transport) after exhausting retries."""


class TmsRateLimitError(TmsRetryableError):
    """Rate-limit (429) failure after retries or when Retry-After exceeds budget."""


class TmsContractError(TmsError):
    """A 2xx response whose body does not match the shape we expect from the TMS."""


def _describe_problems(exc: ValidationError) -> str:
    """List field locations and error types only, because values may be PII."""
    return ", ".join(
        f"{'.'.join(str(part) for part in err['loc'])}: {err['type']}"
        for err in exc.errors(include_input=False, include_context=False)[:5]
    )


def _parse_response(model: type[_ModelT], data: dict[str, Any], path: str) -> _ModelT:
    """Validate a TMS body, raising ``TmsContractError`` when the shape is wrong."""
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = _describe_problems(exc)
    logger.error("tms_response_shape_error path=%s problems=%s", path, problems)
    raise TmsContractError(
        f"TMS response from {path} did not match the expected shape ({problems})", path=path
    ) from None


def _default_jitter(base_delay: float) -> float:
    return random.uniform(0.0, base_delay * 0.3)


def validate_api_path(path: str) -> str:
    """Validate that a TMS endpoint path is a same-origin relative API path."""
    if not path or not path.startswith("/") or path.startswith("//") or "://" in path:
        raise ValueError(f"Expected same-origin relative API path, got {path!r}")
    return path


class TmsClient:
    """Tenant-scoped async TMS client with shared Postgres rate limiting and retries.

    Retry semantics:
    - ``max_retries`` specifies retries after the initial attempt (``max_retries + 1``
      total attempts).
    - Reads (``GET``) and idempotent writes (``POST`` with ``Idempotency-Key``) retry
      on ``408``, ``429``, ``5xx``, ``httpx.TimeoutException``, and ``httpx.TransportError``.
    - Non-idempotent ``POST`` calls without an ``Idempotency-Key`` (``register_webhook``)
      execute once without blind retries.
    - Terminal ``4xx`` errors (all ``4xx`` except ``408`` and ``429``) fail immediately.
    - ``api_key`` and raw response payloads are never written to logs.
    """

    def __init__(
        self,
        base_url: str,
        api_key: str,
        rate_limiter: PostgresRateLimiter,
        http_client: httpx.AsyncClient | None = None,
        max_retries: int = 4,
        *,
        timeout: float = 15.0,
        base_backoff: float = 0.5,
        max_backoff: float = 16.0,
        max_elapsed_seconds: float | None = 120.0,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        if not base_url or not base_url.strip():
            raise ValueError("base_url must not be empty")
        if not api_key or not api_key.strip():
            raise ValueError("api_key must not be empty")
        if max_retries < 0:
            raise ValueError("max_retries must be non-negative")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if base_backoff < 0 or max_backoff < 0:
            raise ValueError("backoff values must be non-negative")
        if max_elapsed_seconds is not None and max_elapsed_seconds <= 0:
            raise ValueError("max_elapsed_seconds must be positive when set")

        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.tms_key_hash = hash_tms_key(api_key)
        self.rate_limiter = rate_limiter
        self.max_retries = max_retries
        self.base_backoff = base_backoff
        self.max_backoff = max_backoff
        self.max_elapsed_seconds = max_elapsed_seconds
        self._sleep = sleep or asyncio.sleep
        self._jitter = jitter or _default_jitter

        if http_client is not None:
            self._client = http_client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=httpx.Timeout(timeout, connect=min(5.0, timeout)),
            )
            self._owns_client = True

    def __repr__(self) -> str:
        return (
            f"TmsClient(base_url={self.base_url!r}, "
            f"tms_key_hash={self.tms_key_hash!r}, "
            f"max_retries={self.max_retries})"
        )

    async def __aenter__(self) -> "TmsClient":
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying httpx.AsyncClient only if this TmsClient created it."""
        if self._owns_client:
            await self._client.aclose()

    def _compute_backoff(self, attempt: int) -> float:
        raw = min(self.base_backoff * (2**attempt), self.max_backoff)
        extra = max(0.0, self._jitter(raw))
        return min(raw + extra, self.max_backoff) if self.max_backoff > 0 else 0.0

    def _remaining_budget(self, started_at: float) -> float | None:
        if self.max_elapsed_seconds is None:
            return None
        return self.max_elapsed_seconds - (time.monotonic() - started_at)

    def _headers(self, idempotency_key: str | None = None) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_data: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        retry_safe: bool = True,
    ) -> tuple[dict[str, Any], int, int]:
        """Execute a rate-limited, retried TMS HTTP request and return (json, status, attempts)."""
        validated_path = validate_api_path(path)
        url = f"{self.base_url}{validated_path}"
        upper_method = method.upper()
        max_attempts = (self.max_retries + 1) if retry_safe else 1
        started_at = time.monotonic()

        for attempt in range(max_attempts):
            attempt_num = attempt + 1
            await self.rate_limiter.acquire(self.tms_key_hash)
            req_started = time.monotonic()

            try:
                response = await self._client.request(
                    upper_method,
                    url,
                    params=params,
                    json=json_data,
                    headers=self._headers(idempotency_key),
                )
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                duration_ms = round((time.monotonic() - req_started) * 1000, 1)
                err_name = type(exc).__name__
                logger.warning(
                    "tms_request_transport_error method=%s path=%s tms_key_hash=%s attempt=%d/%d error=%s duration_ms=%s",
                    upper_method,
                    validated_path,
                    self.tms_key_hash,
                    attempt_num,
                    max_attempts,
                    err_name,
                    duration_ms,
                )
                if not retry_safe or attempt == max_attempts - 1:
                    raise TmsRetryableError(
                        f"TMS transport error ({err_name}) on {upper_method} {validated_path}",
                        method=upper_method,
                        path=validated_path,
                        attempts=attempt_num,
                    ) from exc

                delay = self._compute_backoff(attempt)
                remaining = self._remaining_budget(started_at)
                if remaining is not None and (remaining <= 0 or delay > remaining):
                    raise TmsRetryableError(
                        f"TMS retry budget exceeded after {err_name} on {upper_method} {validated_path}",
                        method=upper_method,
                        path=validated_path,
                        attempts=attempt_num,
                    ) from exc

                await self._sleep(delay)
                continue

            status_code = response.status_code
            duration_ms = round((time.monotonic() - req_started) * 1000, 1)

            if 200 <= status_code < 300:
                if status_code == 204 or not response.content:
                    logger.info(
                        "tms_request_ok method=%s path=%s tms_key_hash=%s status=%d attempt=%d duration_ms=%s",
                        upper_method,
                        validated_path,
                        self.tms_key_hash,
                        status_code,
                        attempt_num,
                        duration_ms,
                    )
                    return {}, status_code, attempt_num

                try:
                    data = response.json()
                except ValueError as exc:
                    logger.warning(
                        "tms_request_invalid_json method=%s path=%s tms_key_hash=%s status=%d attempt=%d/%d duration_ms=%s",
                        upper_method,
                        validated_path,
                        self.tms_key_hash,
                        status_code,
                        attempt_num,
                        max_attempts,
                        duration_ms,
                    )
                    if not retry_safe or attempt == max_attempts - 1:
                        raise TmsRetryableError(
                            f"TMS returned invalid JSON ({status_code}) on {upper_method} {validated_path}",
                            status_code=status_code,
                            method=upper_method,
                            path=validated_path,
                            attempts=attempt_num,
                        ) from exc
                    delay = self._compute_backoff(attempt)
                    remaining = self._remaining_budget(started_at)
                    if remaining is not None and (remaining <= 0 or delay > remaining):
                        raise TmsRetryableError(
                            f"TMS retry budget exceeded after invalid JSON on {upper_method} {validated_path}",
                            status_code=status_code,
                            method=upper_method,
                            path=validated_path,
                            attempts=attempt_num,
                        ) from exc
                    await self._sleep(delay)
                    continue

                if not isinstance(data, dict):
                    raise TmsRetryableError(
                        f"TMS returned non-object JSON payload on {upper_method} {validated_path}",
                        status_code=status_code,
                        method=upper_method,
                        path=validated_path,
                        attempts=attempt_num,
                    )

                logger.info(
                    "tms_request_ok method=%s path=%s tms_key_hash=%s status=%d attempt=%d duration_ms=%s",
                    upper_method,
                    validated_path,
                    self.tms_key_hash,
                    status_code,
                    attempt_num,
                    duration_ms,
                )
                return data, status_code, attempt_num

            if status_code == 429:
                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                wait_seconds = (
                    retry_after if retry_after is not None else self._compute_backoff(attempt)
                )
                logger.warning(
                    "tms_request_rate_limited method=%s path=%s tms_key_hash=%s attempt=%d/%d retry_after_s=%s duration_ms=%s",
                    upper_method,
                    validated_path,
                    self.tms_key_hash,
                    attempt_num,
                    max_attempts,
                    round(wait_seconds, 3),
                    duration_ms,
                )
                # Always propagate upstream backoff so sibling workers respect the limit.
                if wait_seconds > 0.0:
                    await self.rate_limiter.set_backoff(self.tms_key_hash, wait_seconds)

                if not retry_safe or attempt == max_attempts - 1:
                    raise TmsRateLimitError(
                        f"TMS rate limit exceeded (429) on {upper_method} {validated_path}",
                        status_code=status_code,
                        method=upper_method,
                        path=validated_path,
                        attempts=attempt_num,
                    )

                remaining = self._remaining_budget(started_at)
                if remaining is not None and (remaining <= 0 or wait_seconds > remaining):
                    raise TmsRateLimitError(
                        f"TMS Retry-After ({round(wait_seconds, 2)}s) exceeds remaining budget on {upper_method} {validated_path}",
                        status_code=status_code,
                        method=upper_method,
                        path=validated_path,
                        attempts=attempt_num,
                    )
                # Next iteration sleeps once via rate_limiter.acquire() using backoff_until.
                continue

            if status_code in _RETRYABLE_STATUS_CODES or status_code >= 500:
                delay = self._compute_backoff(attempt)
                logger.warning(
                    "tms_request_retryable_status method=%s path=%s tms_key_hash=%s status=%d attempt=%d/%d backoff_s=%s duration_ms=%s",
                    upper_method,
                    validated_path,
                    self.tms_key_hash,
                    status_code,
                    attempt_num,
                    max_attempts,
                    round(delay, 3),
                    duration_ms,
                )
                if not retry_safe or attempt == max_attempts - 1:
                    raise TmsRetryableError(
                        f"TMS returned HTTP {status_code} on {upper_method} {validated_path}",
                        status_code=status_code,
                        method=upper_method,
                        path=validated_path,
                        attempts=attempt_num,
                    )

                remaining = self._remaining_budget(started_at)
                if remaining is not None and (remaining <= 0 or delay > remaining):
                    raise TmsRetryableError(
                        f"TMS retry budget exceeded after HTTP {status_code} on {upper_method} {validated_path}",
                        status_code=status_code,
                        method=upper_method,
                        path=validated_path,
                        attempts=attempt_num,
                    )

                await self._sleep(delay)
                continue

            logger.error(
                "tms_request_permanent_error method=%s path=%s tms_key_hash=%s status=%d attempt=%d duration_ms=%s",
                upper_method,
                validated_path,
                self.tms_key_hash,
                status_code,
                attempt_num,
                duration_ms,
            )
            raise TmsPermanentError(
                f"TMS returned HTTP {status_code} on {upper_method} {validated_path}",
                status_code=status_code,
                method=upper_method,
                path=validated_path,
                attempts=attempt_num,
            )

        raise TmsRetryableError(
            f"TMS request exhausted retries on {upper_method} {validated_path}",
            method=upper_method,
            path=validated_path,
            attempts=max_attempts,
        )

    async def list_ndr_page(self, page: int, per_page: int = 50) -> TmsNdrPage:
        """Fetch one page of open NDRs, skipping malformed rows.

        A missing list, or several rows that are all malformed, still raises
        ``TmsContractError``: that is a changed contract, not one bad record. A few bad
        rows alone on the last page must not raise, or they would block every poll.
        """
        if page <= 0 or per_page <= 0:
            raise ValueError("page and per_page must be positive")

        data, _, _ = await self._request_json(
            "GET",
            "/v1/ndr",
            params={"status": "open", "page": page, "per_page": per_page},
        )
        rows = data.get("data")
        if isinstance(rows, list):
            valid: list[Any] = []
            problems = ""
            for row in rows:
                try:
                    TmsNdrEvent.model_validate(row)
                except ValidationError as exc:
                    problems = _describe_problems(exc)
                else:
                    valid.append(row)
            all_bad = not valid and len(rows) >= _MIN_ROWS_FOR_CONTRACT_ERROR
            if len(valid) < len(rows) and not all_bad:
                logger.error(
                    "tms_ndr_rows_skipped tms_key_hash=%s page=%d skipped=%d last_problems=%s",
                    self.tms_key_hash,
                    page,
                    len(rows) - len(valid),
                    problems,
                )
                data = {**data, "data": valid}
        return _parse_response(TmsNdrPage, data, "/v1/ndr")

    async def list_open_ndrs(self, per_page: int = 50) -> list[TmsNdrEvent]:
        """Paginate through all open NDR events until ``next_page`` is ``None``."""
        if per_page <= 0:
            raise ValueError("per_page must be positive")

        events: list[TmsNdrEvent] = []
        page = 1
        seen_pages: set[int] = set()

        while page not in seen_pages:
            seen_pages.add(page)
            data, _, _ = await self._request_json(
                "GET",
                "/v1/ndr",
                params={"status": "open", "page": page, "per_page": per_page},
            )
            parsed = _parse_response(TmsNdrPage, data, "/v1/ndr")
            events.extend(parsed.items)
            logger.info(
                "tms_ndr_page_fetched tms_key_hash=%s page=%d count=%d next_page=%s",
                self.tms_key_hash,
                page,
                len(parsed.items),
                parsed.next_page,
            )
            if parsed.next_page is None:
                break
            page = parsed.next_page

        return events

    async def get_ndr_by_awb(self, awb: str) -> TmsNdrEvent | None:
        """Fetch an NDR event matching ``awb`` for this tenant, or ``None``."""
        if not awb or not awb.strip():
            raise ValueError("awb must not be empty")

        data, _, _ = await self._request_json(
            "GET",
            "/v1/ndr",
            params={"awb": awb, "page": 1, "per_page": 50},
        )
        parsed = _parse_response(TmsNdrPage, data, "/v1/ndr")
        for item in parsed.items:
            if item.awb == awb:
                return item
        return None

    async def get_shipment(self, awb: str) -> TmsShipment:
        """Fetch current shipment state and timeline from ``GET /v1/shipments/{awb}``."""
        if not awb or not awb.strip():
            raise ValueError("awb must not be empty")

        encoded_awb = quote(awb, safe="")
        data, _, _ = await self._request_json("GET", f"/v1/shipments/{encoded_awb}")
        return _parse_response(TmsShipment, data, "/v1/shipments/{awb}")

    async def check_pincode(self, pincode: str) -> TmsPincodeResult:
        """Verify pincode serviceability via ``GET /v1/pincodes/{pincode}``."""
        if not pincode or not pincode.strip():
            raise ValueError("pincode must not be empty")

        encoded_pin = quote(pincode, safe="")
        data, _, _ = await self._request_json("GET", f"/v1/pincodes/{encoded_pin}")
        return _parse_response(TmsPincodeResult, data, "/v1/pincodes/{pincode}")

    async def register_webhook(self, url: str) -> dict[str, Any]:
        """Register a webhook callback URL via ``POST /v1/webhooks`` (single attempt)."""
        if not url or not url.strip():
            raise ValueError("webhook url must not be empty")

        data, _, _ = await self._request_json(
            "POST",
            "/v1/webhooks",
            json_data={"url": url},
            retry_safe=False,
        )
        return data

    async def create_sandbox_ndr(
        self,
        *,
        reason_code: str,
        language: str,
        customer_name: str,
        brand_name: str | None = None,
        city: str | None = None,
        pincode: str | None = None,
        cod_amount: str | None = None,
    ) -> dict[str, Any]:
        """Create a sandbox NDR via ``POST /v1/sandbox/ndr`` (single attempt)."""
        payload: dict[str, Any] = {
            "reason_code": reason_code,
            "language": language,
            "customer_name": customer_name,
        }
        if brand_name is not None:
            payload["brand_name"] = brand_name
        if city is not None:
            payload["city"] = city
        if pincode is not None:
            payload["pincode"] = pincode
        if cod_amount is not None:
            payload["cod_amount"] = cod_amount

        data, _, _ = await self._request_json(
            "POST",
            "/v1/sandbox/ndr",
            json_data=payload,
            retry_safe=False,
        )
        return data

    async def _write_with_meta(
        self,
        method_path: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> tuple[TmsWriteResult, int, int]:
        """Execute an idempotent POST write and return (result, status_code, attempts)."""
        if not idempotency_key or not idempotency_key.strip():
            raise ValueError("idempotency_key must not be empty")

        data, status_code, attempts = await self._request_json(
            "POST",
            method_path,
            json_data=payload,
            idempotency_key=idempotency_key,
            retry_safe=True,
        )
        result = TmsWriteResult.model_validate(data) if data else TmsWriteResult(ok=True)
        if not result.idempotency_key:
            result = result.model_copy(update={"idempotency_key": idempotency_key})
        return result, status_code, attempts

    async def write(
        self,
        method_path: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> TmsWriteResult:
        """Execute an idempotent TMS write POST with the supplied ``Idempotency-Key``."""
        result, _, _ = await self._write_with_meta(method_path, payload, idempotency_key)
        return result
