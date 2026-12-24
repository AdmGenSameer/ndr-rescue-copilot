"""TMS integration package: resilient client, write-back ledger, schemas, and rate limiter."""

from app.tms.client import (
    TmsClient,
    TmsError,
    TmsPermanentError,
    TmsRateLimitError,
    TmsRetryableError,
)
from app.tms.rate_limiter import PostgresRateLimiter, parse_retry_after
from app.tms.schemas import (
    TmsNdrEvent,
    TmsNdrPage,
    TmsPincodeResult,
    TmsShipment,
    TmsWriteResult,
)
from app.tms.writeback import (
    TmsWritePermanentError,
    TmsWriteUnknownOutcomeError,
    compute_idempotency_key,
    execute_idempotent_write,
    mask_write_payload,
)

__all__ = [
    "PostgresRateLimiter",
    "TmsClient",
    "TmsError",
    "TmsNdrEvent",
    "TmsNdrPage",
    "TmsPermanentError",
    "TmsPincodeResult",
    "TmsRateLimitError",
    "TmsRetryableError",
    "TmsShipment",
    "TmsWritePermanentError",
    "TmsWriteResult",
    "TmsWriteUnknownOutcomeError",
    "compute_idempotency_key",
    "execute_idempotent_write",
    "mask_write_payload",
    "parse_retry_after",
]
