"""Idempotent TMS write-back executor backed by PostgreSQL ledger and timeline audit."""

import hashlib
import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import scrub_pii
from app.models.schema import (
    IdempotencyLedger,
    IdempotencyStatus,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.tms.client import TmsClient, TmsError, TmsPermanentError, TmsRetryableError
from app.tms.schemas import TmsShipment, TmsWriteResult

logger = logging.getLogger(__name__)

_MAX_IDEMPOTENCY_KEY_LEN = 255

_SENSITIVE_PAYLOAD_KEYS = frozenset(
    {
        "line1",
        "line2",
        "address_line1",
        "address_line2",
        "address",
        "customer_address",
        "street",
        "landmark",
        "customer_name",
        "full_name",
        "name",
        "customer_phone",
        "phone",
        "mobile",
        "contact_number",
        "email",
        "note",
    }
)

_SAFE_RESULT_ENVELOPE_KEYS = frozenset(
    {"ok", "awb", "action", "status", "idempotency_key", "deduped"}
)

_ACTION_ALIASES: dict[str, frozenset[str]] = {
    "reattempt": frozenset({"reattempt", "reattempt_scheduled"}),
    "address_update": frozenset({"address_update", "address", "address_updated"}),
    "address": frozenset({"address_update", "address", "address_updated"}),
    "prepaid": frozenset({"prepaid", "payment_mode", "payment-mode", "payment_link_sent"}),
    "payment_mode": frozenset({"prepaid", "payment_mode", "payment-mode", "payment_link_sent"}),
    "payment-mode": frozenset({"prepaid", "payment_mode", "payment-mode", "payment_link_sent"}),
    "rto": frozenset({"rto", "rto_confirmed"}),
    "opt_out": frozenset({"opt_out", "opt-out", "opted_out"}),
    "opt-out": frozenset({"opt_out", "opt-out", "opted_out"}),
}


class TmsWritePermanentError(TmsError):
    """Raised when a TMS write permanently fails (4xx) or ledger is FAILED_PERMANENT."""

    def __init__(
        self,
        message: str,
        *,
        idempotency_key: str,
        awb: str,
        action: str,
        status_code: int | None = None,
        attempts: int = 0,
    ) -> None:
        super().__init__(message, status_code=status_code, attempts=attempts)
        self.idempotency_key = idempotency_key
        self.awb = awb
        self.action = action


class TmsWriteUnknownOutcomeError(TmsError):
    """Raised when a TMS write exhausts retries and cannot be confirmed via GET."""

    def __init__(
        self,
        message: str,
        *,
        idempotency_key: str,
        awb: str,
        action: str,
        status_code: int | None = None,
        attempts: int = 0,
    ) -> None:
        super().__init__(message, status_code=status_code, attempts=attempts)
        self.idempotency_key = idempotency_key
        self.awb = awb
        self.action = action


def compute_idempotency_key(
    tms_key_hash: str,
    awb: str,
    ndr_id: str,
    action: str,
    payload: dict[str, Any],
) -> str:
    """Compute a deterministic, tenant-scoped Idempotency-Key bounded to 255 chars."""
    if not tms_key_hash or not tms_key_hash.strip():
        raise ValueError("tms_key_hash must not be empty")
    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    key = f"{tms_key_hash}:{awb}:{ndr_id}:{action}:{digest}"
    if len(key) <= _MAX_IDEMPOTENCY_KEY_LEN:
        return key

    # Preserve tenant prefix and full payload digest even for extreme AWB/NDR IDs.
    prefix_digest = hashlib.sha256(f"{awb}:{ndr_id}:{action}".encode("utf-8")).hexdigest()[:32]
    safe_action = action[:32]
    return f"{tms_key_hash}:{prefix_digest}:{safe_action}:{digest}"


def _mask_value(key: str | None, value: Any) -> Any:
    if key is not None and key.lower() in _SENSITIVE_PAYLOAD_KEYS:
        if value is None or value == "":
            return value
        return "[REDACTED]"
    if isinstance(value, dict):
        return {k: _mask_value(str(k), v) for k, v in value.items()}
    if isinstance(value, list):
        return [_mask_value(None, item) for item in value]
    if isinstance(value, str):
        return scrub_pii(value)
    return value


def mask_write_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a PII-safe copy of a write payload for audit logs and ledger storage."""
    return {str(k): _mask_value(str(k), v) for k, v in payload.items()}


def _mask_write_result_dict(result_dict: dict[str, Any]) -> dict[str, Any]:
    masked: dict[str, Any] = {}
    for key, value in result_dict.items():
        key_str = str(key)
        if key_str in _SAFE_RESULT_ENVELOPE_KEYS:
            masked[key_str] = value
        else:
            masked[key_str] = _mask_value(key_str, value)
    return masked


def _canonical_action_aliases(action: str) -> frozenset[str]:
    lowered = action.strip().lower()
    if lowered in _ACTION_ALIASES:
        return _ACTION_ALIASES[lowered]
    return frozenset({lowered})


def _reconcile_shipment_write(
    shipment: TmsShipment,
    action: str,
    payload: dict[str, Any],
    idempotency_key: str,
) -> tuple[bool, dict[str, Any]]:
    """Inspect remote shipment state/timeline to confirm whether a timed-out write landed."""
    timeline_entries = [entry for entry in shipment.timeline if isinstance(entry, dict)]
    timeline_tracks_keys = any(bool(entry.get("idempotency_key")) for entry in timeline_entries)

    # 1. Conclusive match: TMS echoed the exact Idempotency-Key in its timeline.
    for entry in timeline_entries:
        if entry.get("idempotency_key") == idempotency_key:
            details = entry.get("details")
            return True, dict(details) if isinstance(details, dict) else {}

    aliases = _canonical_action_aliases(action)
    lowered = action.strip().lower()
    address_aliases = _canonical_action_aliases("address_update")
    prior_other_address_key = any(
        str(entry.get("action") or entry.get("type") or entry.get("event") or "")
        .strip()
        .lower()
        in address_aliases
        and entry.get("idempotency_key") not in (None, "", idempotency_key)
        for entry in timeline_entries
    )

    # 2. Semantic timeline match (when an upstream TMS does not echo Idempotency-Key).
    for entry in timeline_entries:
        entry_key = entry.get("idempotency_key")
        if entry_key not in (None, "", idempotency_key):
            continue
        event_name = str(
            entry.get("action") or entry.get("type") or entry.get("event") or ""
        ).strip().lower()
        if event_name not in aliases:
            continue
        details = entry.get("details") if isinstance(entry.get("details"), dict) else entry
        if lowered == "reattempt":
            expected_date = payload.get("date")
            expected_slot = payload.get("slot")
            if expected_date and details.get("date") != expected_date:
                continue
            if expected_slot and details.get("slot") != expected_slot:
                continue
            return True, {"date": details.get("date"), "slot": details.get("slot")}
        if lowered in {"address_update", "address"}:
            expected_pin = payload.get("pincode")
            expected_city = payload.get("city")
            expected_line1 = payload.get("line1")
            expected_landmark = payload.get("landmark")
            entry_line1 = details.get("line1") or details.get("address_line1")
            entry_landmark = details.get("landmark")
            if expected_pin and details.get("pincode") != expected_pin:
                continue
            if expected_city and details.get("city") is not None and details.get("city") != expected_city:
                continue
            if expected_line1 is not None and entry_line1 is not None and entry_line1 != expected_line1:
                continue
            if expected_landmark is not None and entry_landmark is not None and entry_landmark != expected_landmark:
                continue
            if prior_other_address_key:
                # Never match purely on pincode when a prior keyed address update exists.
                if not entry_line1:
                    continue
                if expected_line1 is not None and entry_line1 != expected_line1:
                    continue
                if expected_landmark is not None and entry_landmark != expected_landmark:
                    continue
            return True, {"pincode": details.get("pincode"), "city": details.get("city")}
        if lowered in {"prepaid", "payment_mode", "payment-mode"}:
            expected_mode = str(payload.get("mode", "prepaid")).lower()
            actual_mode = str(details.get("mode", "")).lower()
            if actual_mode and actual_mode != expected_mode:
                continue
            return True, {"mode": expected_mode}
        return True, {}

    # If the TMS tracks Idempotency-Keys on its timeline, do not fall back to shipment state.
    if timeline_tracks_keys:
        return False, {}

    # 3. Unambiguous remote shipment state fallback (only when TMS does not track keys).
    if lowered == "reattempt" and shipment.scheduled_reattempt:
        expected_date = payload.get("date")
        expected_slot = payload.get("slot")
        if (
            (not expected_date or shipment.scheduled_reattempt.get("date") == expected_date)
            and (not expected_slot or shipment.scheduled_reattempt.get("slot") == expected_slot)
        ):
            return True, {
                "date": shipment.scheduled_reattempt.get("date"),
                "slot": shipment.scheduled_reattempt.get("slot"),
            }

    if lowered in {"address_update", "address"}:
        expected_pin = payload.get("pincode")
        expected_line1 = payload.get("line1")
        expected_landmark = payload.get("landmark")
        if (
            shipment.status.lower() == "address_updated"
            and (not expected_pin or shipment.pincode == expected_pin)
            and (
                expected_line1 is None
                or shipment.address_line1 is None
                or shipment.address_line1 == expected_line1
            )
            and (
                expected_landmark is None
                or shipment.landmark is None
                or shipment.landmark == expected_landmark
            )
        ):
            return True, {"pincode": shipment.pincode, "city": shipment.city}

    if lowered in {"prepaid", "payment_mode", "payment-mode"}:
        expected_mode = str(payload.get("mode", "prepaid")).lower()
        if (
            expected_mode == "prepaid"
            and shipment.payment_mode.lower() == "prepaid"
        ):
            return True, {"mode": "prepaid"}

    if lowered == "rto" and shipment.status.lower() == "rto":
        return True, {"reason": payload.get("reason", "customer_requested")}

    if lowered in {"opt_out", "opt-out"} and shipment.opted_out is True:
        return True, {"opted_out": True}

    return False, {}


def _build_cached_result(
    ledger: IdempotencyLedger,
    *,
    awb: str,
    action: str,
    idempotency_key: str,
) -> TmsWriteResult:
    if ledger.response_body:
        cached = TmsWriteResult.model_validate(ledger.response_body)
        return cached.model_copy(update={"deduped": True, "idempotency_key": idempotency_key})
    return TmsWriteResult(
        ok=True,
        awb=awb,
        action=action,
        idempotency_key=idempotency_key,
        deduped=True,
    )


def _append_timeline_event(
    session: AsyncSession,
    *,
    shipment_id: UUID,
    tms_key_hash: str,
    awb: str,
    conversation_id: UUID | None,
    actor: TimelineActor,
    event_type: str,
    payload_masked: dict[str, Any],
) -> None:
    session.add(
        TimelineEvent(
            shipment_id=shipment_id,
            tms_key_hash=tms_key_hash,
            awb=awb,
            conversation_id=conversation_id,
            actor=actor.value,
            event_type=event_type,
            payload_masked=payload_masked,
        )
    )


async def _lock_ledger_row(
    session: AsyncSession,
    *,
    idempotency_key: str,
    tms_key_hash: str,
) -> IdempotencyLedger:
    ledger = (
        await session.execute(
            select(IdempotencyLedger)
            .where(
                IdempotencyLedger.idempotency_key == idempotency_key,
                IdempotencyLedger.tms_key_hash == tms_key_hash,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if ledger is None:
        raise ValueError("Idempotency ledger tenant isolation violation")
    return ledger


async def execute_idempotent_write(
    session: AsyncSession,
    client: TmsClient,
    shipment: Shipment,
    conversation_id: UUID | None,
    action: str,
    endpoint: str,
    payload: dict[str, Any],
) -> TmsWriteResult:
    """Execute a tenant-isolated, ledger-backed idempotent TMS write with reconciliation."""
    # Capture plain scalars before any commit so AsyncSession never triggers lazy loads.
    shipment_id = shipment.id
    tms_key_hash = shipment.tms_key_hash
    awb = shipment.awb
    ndr_id = shipment.ndr_id

    if client.tms_key_hash != tms_key_hash:
        raise ValueError("Tenant mismatch between TmsClient and Shipment")

    idempotency_key = compute_idempotency_key(tms_key_hash, awb, ndr_id, action, payload)
    masked_payload = mask_write_payload(payload)

    # Transaction 1: persist PENDING row before POST, return cache if SUCCEEDED, release lock before HTTP.
    await session.execute(
        insert(IdempotencyLedger)
        .values(
            idempotency_key=idempotency_key,
            tms_key_hash=tms_key_hash,
            awb=awb,
            action=action,
            request_payload=masked_payload,
            status=IdempotencyStatus.PENDING.value,
            attempts=0,
        )
        .on_conflict_do_nothing(index_elements=[IdempotencyLedger.idempotency_key])
    )
    ledger = await _lock_ledger_row(
        session,
        idempotency_key=idempotency_key,
        tms_key_hash=tms_key_hash,
    )

    if ledger.status == IdempotencyStatus.SUCCEEDED.value:
        result = _build_cached_result(
            ledger, awb=awb, action=action, idempotency_key=idempotency_key
        )
        await session.commit()
        return result

    if ledger.status == IdempotencyStatus.FAILED_PERMANENT.value:
        status_code = ledger.response_code
        attempts = ledger.attempts
        await session.commit()
        raise TmsWritePermanentError(
            f"TMS write previously failed permanently for {action} on {awb}",
            idempotency_key=idempotency_key,
            awb=awb,
            action=action,
            status_code=status_code,
            attempts=attempts,
        )

    prior_attempts = ledger.attempts
    ledger.status = IdempotencyStatus.PENDING.value
    ledger.attempts = prior_attempts + 1
    _append_timeline_event(
        session,
        shipment_id=shipment_id,
        tms_key_hash=tms_key_hash,
        awb=awb,
        conversation_id=conversation_id,
        actor=TimelineActor.SYSTEM,
        event_type="tms_write_attempted",
        payload_masked={
            "action": action,
            "endpoint": endpoint,
            "idempotency_key": idempotency_key,
            "attempt": prior_attempts + 1,
            "payload": masked_payload,
        },
    )
    await session.commit()

    # Perform external HTTP write strictly outside DB row locks.
    try:
        result, status_code, http_attempts = await client._write_with_meta(
            endpoint, payload, idempotency_key
        )
    except TmsPermanentError as exc:
        total_attempts = prior_attempts + max(exc.attempts, 1)
        ledger = await _lock_ledger_row(
            session,
            idempotency_key=idempotency_key,
            tms_key_hash=tms_key_hash,
        )
        # Never downgrade a row that a concurrent caller already completed.
        if ledger.status == IdempotencyStatus.SUCCEEDED.value:
            cached = _build_cached_result(
                ledger, awb=awb, action=action, idempotency_key=idempotency_key
            )
            await session.commit()
            return cached
        ledger.status = IdempotencyStatus.FAILED_PERMANENT.value
        ledger.response_code = exc.status_code
        ledger.response_body = {"ok": False, "error": exc.safe_detail}
        ledger.attempts = max(ledger.attempts, total_attempts)
        _append_timeline_event(
            session,
            shipment_id=shipment_id,
            tms_key_hash=tms_key_hash,
            awb=awb,
            conversation_id=conversation_id,
            actor=TimelineActor.TMS,
            event_type="tms_write_failed",
            payload_masked={
                "action": action,
                "idempotency_key": idempotency_key,
                "status": IdempotencyStatus.FAILED_PERMANENT.value,
                "status_code": exc.status_code,
                "error": exc.safe_detail,
                "attempts": ledger.attempts,
            },
        )
        await session.commit()
        raise TmsWritePermanentError(
            exc.safe_detail,
            idempotency_key=idempotency_key,
            awb=awb,
            action=action,
            status_code=exc.status_code,
            attempts=ledger.attempts,
        ) from exc
    except TmsRetryableError as exc:
        total_attempts = prior_attempts + max(exc.attempts, 1)
        ledger = await _lock_ledger_row(
            session,
            idempotency_key=idempotency_key,
            tms_key_hash=tms_key_hash,
        )
        # Never downgrade a row that a concurrent caller already completed.
        if ledger.status == IdempotencyStatus.SUCCEEDED.value:
            cached = _build_cached_result(
                ledger, awb=awb, action=action, idempotency_key=idempotency_key
            )
            await session.commit()
            return cached
        ledger.status = IdempotencyStatus.UNKNOWN_TIMEOUT.value
        ledger.response_code = exc.status_code
        ledger.attempts = max(ledger.attempts, total_attempts)
        recorded_attempts = ledger.attempts
        _append_timeline_event(
            session,
            shipment_id=shipment_id,
            tms_key_hash=tms_key_hash,
            awb=awb,
            conversation_id=conversation_id,
            actor=TimelineActor.TMS,
            event_type="tms_write_failed",
            payload_masked={
                "action": action,
                "idempotency_key": idempotency_key,
                "status": IdempotencyStatus.UNKNOWN_TIMEOUT.value,
                "status_code": exc.status_code,
                "error": exc.safe_detail,
                "attempts": recorded_attempts,
            },
        )
        await session.commit()

        # Reconcile ambiguous write outcome via GET /v1/shipments/{awb} outside DB locks.
        reconciled = False
        reconciled_details: dict[str, Any] = {}
        remote_shipment: TmsShipment | None = None
        try:
            remote_shipment = await client.get_shipment(awb)
            reconciled, reconciled_details = _reconcile_shipment_write(
                remote_shipment, action, payload, idempotency_key
            )
        except TmsError as recon_exc:
            logger.warning(
                "tms_write_reconcile_error awb=%s action=%s tms_key_hash=%s error=%s",
                awb,
                action,
                tms_key_hash,
                recon_exc.safe_detail,
            )

        if reconciled and remote_shipment is not None:
            reconciled_result = TmsWriteResult(
                ok=True,
                awb=awb,
                action=action,
                status=remote_shipment.status,
                idempotency_key=idempotency_key,
                deduped=True,
                data=mask_write_payload(reconciled_details),
            )
            ledger = await _lock_ledger_row(
                session,
                idempotency_key=idempotency_key,
                tms_key_hash=tms_key_hash,
            )
            if ledger.status == IdempotencyStatus.SUCCEEDED.value:
                cached = _build_cached_result(
                    ledger, awb=awb, action=action, idempotency_key=idempotency_key
                )
                await session.commit()
                return cached
            ledger.status = IdempotencyStatus.SUCCEEDED.value
            ledger.response_code = 200
            ledger.response_body = _mask_write_result_dict(
                reconciled_result.model_dump(mode="json")
            )
            _append_timeline_event(
                session,
                shipment_id=shipment_id,
                tms_key_hash=tms_key_hash,
                awb=awb,
                conversation_id=conversation_id,
                actor=TimelineActor.TMS,
                event_type="tms_write_succeeded",
                payload_masked={
                    "action": action,
                    "idempotency_key": idempotency_key,
                    "status": remote_shipment.status,
                    "reconciled": True,
                    "attempts": ledger.attempts,
                },
            )
            await session.commit()
            return reconciled_result

        raise TmsWriteUnknownOutcomeError(
            f"TMS write outcome unknown for {action} on {awb}; could not reconcile via GET",
            idempotency_key=idempotency_key,
            awb=awb,
            action=action,
            status_code=exc.status_code,
            attempts=recorded_attempts,
        ) from exc

    # Success path: record SUCCEEDED with PII-masked response body.
    total_attempts = prior_attempts + max(http_attempts, 1)
    ledger = await _lock_ledger_row(
        session,
        idempotency_key=idempotency_key,
        tms_key_hash=tms_key_hash,
    )
    if ledger.status == IdempotencyStatus.SUCCEEDED.value:
        cached = _build_cached_result(
            ledger, awb=awb, action=action, idempotency_key=idempotency_key
        )
        await session.commit()
        return cached
    ledger.status = IdempotencyStatus.SUCCEEDED.value
    ledger.response_code = status_code
    ledger.response_body = _mask_write_result_dict(result.model_dump(mode="json"))
    ledger.attempts = max(ledger.attempts, total_attempts)
    _append_timeline_event(
        session,
        shipment_id=shipment_id,
        tms_key_hash=tms_key_hash,
        awb=awb,
        conversation_id=conversation_id,
        actor=TimelineActor.TMS,
        event_type="tms_write_succeeded",
        payload_masked={
            "action": action,
            "idempotency_key": idempotency_key,
            "status_code": status_code,
            "status": result.status,
            "deduped": result.deduped,
            "reconciled": False,
            "attempts": ledger.attempts,
        },
    )
    await session.commit()
    return result
