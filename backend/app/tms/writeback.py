"""Idempotent TMS write-back executor backed by PostgreSQL ledger and timeline audit."""

import hashlib
import json
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import scrub_pii
from app.agent.validators import resolve_reattempt_date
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


# A later write of either kind replaces the earlier one on the TMS, so "the write that still
# stands" has to be looked up across both.
_DELIVERY_PLAN_ACTIONS = ("reattempt", "rto")
# The other actions are left out: a paid order no longer looks like the switch we sent.
_REPLACEABLE_ELSEWHERE = ("reattempt", "address_update")


def _key_prefix(tms_key_hash: str, awb: str, ndr_id: str, action: str) -> str:
    """Everything in an Idempotency-Key before the payload digest."""
    prefix = f"{tms_key_hash}:{awb}:{ndr_id}:{action}:"
    if len(prefix) + hashlib.sha256().digest_size * 2 <= _MAX_IDEMPOTENCY_KEY_LEN:
        return prefix
    # Preserve the tenant prefix and full payload digest even for extreme AWB/NDR IDs.
    prefix_digest = hashlib.sha256(f"{awb}:{ndr_id}:{action}".encode("utf-8")).hexdigest()[:32]
    return f"{tms_key_hash}:{prefix_digest}:{action[:32]}:"


def compute_idempotency_key(
    tms_key_hash: str,
    awb: str,
    ndr_id: str,
    action: str,
    payload: dict[str, Any],
    revision: int = 0,
) -> str:
    """Compute a deterministic, tenant-scoped Idempotency-Key bounded to 255 chars.

    ``revision`` is the number of earlier successful writes this one can replace. Without it,
    going A -> B -> A would replay the first A's response while B still stands.
    """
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
    suffix = f":r{revision}" if revision else ""
    return f"{_key_prefix(tms_key_hash, awb, ndr_id, action)}{digest}{suffix}"


async def successful_writes(
    session: AsyncSession, shipment: Shipment, *actions: str
) -> list[IdempotencyLedger]:
    """Return this NDR's successful writes of the given actions, oldest first."""
    return list(
        (
            await session.execute(
                select(IdempotencyLedger)
                .where(
                    IdempotencyLedger.tms_key_hash == shipment.tms_key_hash,
                    IdempotencyLedger.awb == shipment.awb,
                    IdempotencyLedger.status == IdempotencyStatus.SUCCEEDED.value,
                    or_(
                        *(
                            IdempotencyLedger.idempotency_key.startswith(
                                _key_prefix(
                                    shipment.tms_key_hash, shipment.awb, shipment.ndr_id, action
                                ),
                                autoescape=True,
                            )
                            for action in actions
                        )
                    ),
                )
                # A row isn't touched again after it succeeded.
                .order_by(IdempotencyLedger.updated_at)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )


def _still_stands(
    latest: IdempotencyLedger, action: str, prefix: str, first_key: str
) -> bool:
    """True if the latest successful write already did exactly what is asked for now."""
    if latest.action != action:
        return False
    if action == "rto":
        return True  # The reason is free text, and a second return changes nothing.
    # Digests, because the stored payload is masked and two addresses would look the same.
    return latest.idempotency_key[len(prefix) :].split(":")[0] == first_key[len(prefix) :]


def _was_replaced(remote: TmsShipment, action: str, payload: dict[str, Any]) -> bool:
    """True if the TMS shows this write was undone or overwritten and it can still be sent again.

    Any other status (out for delivery, delivered) proves nothing, and sending again then could
    book the same parcel twice.
    """
    if remote.status.strip().upper() not in ("NDR", "REATTEMPT_SCHEDULED"):
        return False
    return not _reconcile_shipment_write(remote, action, payload)[0]


async def was_changed_elsewhere(
    client: TmsClient, awb: str, action: str, payload: dict[str, Any]
) -> bool:
    """Ask the TMS whether a write we have on record no longer stands, for example moved by the brand."""
    if action not in _REPLACEABLE_ELSEWHERE:
        return False
    try:
        return _was_replaced(await client.get_shipment(awb), action, payload)
    except TmsError as exc:
        # Unreadable: our own record is the best there is, and nothing is sent blind.
        logger.warning("tms_standing_check_failed awb=%s action=%s error=%s", awb, action, exc.safe_detail)
        return False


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


def _same_text(expected: Any, actual: Any) -> bool:
    return str(expected or "").strip() == str(actual or "").strip()


def _reconcile_shipment_write(
    shipment: TmsShipment,
    action: str,
    payload: dict[str, Any],
) -> tuple[bool, dict[str, Any]]:
    """Decide from CURRENT remote state whether a write with no response took effect.

    The TMS never echoes an Idempotency-Key, and its timeline keeps superseded entries
    (A -> B -> A), so a timeline match could confirm a booking that no longer stands.
    Anything short of a full match stays unknown and goes to ops.
    """
    status = shipment.status.strip().upper()

    if action == "reattempt":
        booked = shipment.next_attempt or {}
        # Status is checked too: a later RTO may leave a stale next_attempt behind.
        if (
            status == "REATTEMPT_SCHEDULED"
            and _same_text(payload["date"], booked.get("date"))
            and _same_text(payload["slot"], booked.get("slot"))
        ):
            return True, {"date": booked["date"], "slot": booked["slot"]}

    elif action == "address_update":
        # Status is not checked: after a re-attempt it stays REATTEMPT_SCHEDULED.
        required = _same_text(payload["line1"], shipment.address_line1) and _same_text(
            payload["pincode"], shipment.pincode
        )
        optional = all(
            _same_text(payload[field], actual)
            for field, actual in (("landmark", shipment.landmark), ("city", shipment.city))
            if payload.get(field)
        )
        if required and optional:
            return True, {"pincode": shipment.pincode, "city": shipment.city}

    elif action == "prepaid":
        if shipment.payment_mode.strip().upper() == "PREPAID_PENDING":
            return True, {"mode": "prepaid"}

    elif action == "rto":
        if status == "RTO_CONFIRMED":
            return True, {"reason": payload.get("reason", "customer_requested")}

    elif action == "opt_out":
        if shipment.opted_out:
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
    *,
    overwritten: bool = False,
) -> TmsWriteResult:
    """Execute a tenant-isolated, ledger-backed idempotent TMS write with reconciliation.

    ``overwritten`` means the TMS shows a return or another booking, so no earlier write of ours
    still stands.
    """
    # Capture plain scalars before any commit so AsyncSession never triggers lazy loads.
    shipment_id = shipment.id
    tms_key_hash = shipment.tms_key_hash
    awb = shipment.awb
    ndr_id = shipment.ndr_id

    if client.tms_key_hash != tms_key_hash:
        raise ValueError("Tenant mismatch between TmsClient and Shipment")

    # The count can't change before this write succeeds, so every retry gets the same key.
    first_key = compute_idempotency_key(tms_key_hash, awb, ndr_id, action, payload)
    replaceable = _DELIVERY_PLAN_ACTIONS if action in _DELIVERY_PLAN_ACTIONS else (action,)
    earlier = await successful_writes(session, shipment, *replaceable)
    if earlier and not overwritten and _still_stands(
        earlier[-1], action, _key_prefix(tms_key_hash, awb, ndr_id, action), first_key
    ):
        standing = earlier[-1]
        result = _build_cached_result(
            standing, awb=awb, action=action, idempotency_key=standing.idempotency_key
        )
        await session.commit()
        # Read now, not before the call: an older read could miss a booking made a moment ago.
        if not await was_changed_elsewhere(client, awb, action, payload):
            return result
    # Counting returns too: a booking whose answer was lost, then a return, then the same booking
    # must not reuse the first key, or the TMS replays "booked" while the return stands.
    revision = len(earlier)
    idempotency_key = compute_idempotency_key(
        tms_key_hash, awb, ndr_id, action, payload, revision=revision
    )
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
                remote_shipment, action, payload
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

    # A reused key only replays the first answer, so the shipment has to show what stands now.
    replaced = False
    if prior_attempts and not overwritten and action in _REPLACEABLE_ELSEWHERE:
        try:
            remote = await client.get_shipment(awb)
        except TmsError as exc:
            remote = None
            logger.warning("tms_replay_check_failed awb=%s action=%s error=%s", awb, action, exc.safe_detail)
        returning = remote is not None and remote.status.strip().upper() == "RTO_CONFIRMED"
        if remote is None or returning:
            ledger = await _lock_ledger_row(
                session, idempotency_key=idempotency_key, tms_key_hash=tms_key_hash
            )
            if ledger.status != IdempotencyStatus.SUCCEEDED.value:
                ledger.status = IdempotencyStatus.UNKNOWN_TIMEOUT.value
            await session.commit()
            raise TmsWriteUnknownOutcomeError(
                f"TMS replayed {action} on {awb}, but it could not be confirmed",
                idempotency_key=idempotency_key,
                awb=awb,
                action=action,
                status_code=status_code,
                attempts=prior_attempts + max(http_attempts, 1),
            )
        replaced = _was_replaced(remote, action, payload)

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
    if replaced:
        # The old key is settled now, so this second pass is a new write with a new key.
        return await execute_idempotent_write(
            session, client, shipment, conversation_id, action, endpoint, payload, overwritten=True
        )
    return result


class TmsRetryRefused(Exception):
    """An ops retry that must not be sent, or whose result the TMS does not show."""

    def __init__(self, detail: str, *, tms_unreadable: bool = False) -> None:
        super().__init__(detail)
        self.detail = detail
        self.tms_unreadable = tms_unreadable


async def execute_reattempt_over_return(
    session: AsyncSession,
    client: TmsClient,
    shipment: Shipment,
    conversation_id: UUID | None,
    endpoint: str,
    payload: dict[str, Any],
) -> TmsWriteResult:
    """Book over a return, and succeed only once the TMS shows the booking.

    If an earlier booking of the same values lost its answer, the first try reuses its key and
    the TMS only replays it. That settles the old key, so the second try is a new write.
    """
    for _ in range(2):
        result = await execute_idempotent_write(
            session, client, shipment, conversation_id, "reattempt", endpoint, payload, overwritten=True
        )
        try:
            remote = await client.get_shipment(shipment.awb)
        except TmsError as exc:
            raise TmsRetryRefused(
                "Sent, but the TMS could not be read to confirm it; check again shortly",
                tms_unreadable=True,
            ) from exc
        if _reconcile_shipment_write(remote, "reattempt", payload)[0]:
            return result
    raise TmsRetryRefused("The TMS still does not show this booking; check the shipment")


async def unsettled_writes(session: AsyncSession, shipment: Shipment) -> list[IdempotencyLedger]:
    """Writes with an unknown outcome that still matter, newest first.

    One that a later successful write replaced can never be retried, so it is left out.
    """
    rows = (
        await session.execute(
            select(IdempotencyLedger)
            .where(
                IdempotencyLedger.tms_key_hash == shipment.tms_key_hash,
                IdempotencyLedger.awb == shipment.awb,
                IdempotencyLedger.status.in_(
                    (IdempotencyStatus.UNKNOWN_TIMEOUT.value, IdempotencyStatus.PENDING.value)
                ),
            )
            .order_by(IdempotencyLedger.updated_at.desc())
        )
    ).scalars().all()
    if not rows:
        return []
    done = await successful_writes(session, shipment, "reattempt", "address_update", "prepaid", "rto")

    def replaced(row: IdempotencyLedger) -> bool:
        if row.action == "opt_out":
            return False
        rivals = _DELIVERY_PLAN_ACTIONS if row.action in _DELIVERY_PLAN_ACTIONS else (row.action, "rto")
        return any(w.action in rivals and w.updated_at > row.created_at for w in done)

    return [row for row in rows if not replaced(row)]


async def _refusal_reason(
    session: AsyncSession,
    shipment: Shipment,
    remote: TmsShipment,
    ledger_created_at: datetime,
    action: str,
    payload: dict[str, Any],
) -> str | None:
    """Why sending this old write now could undo something newer."""
    if action != "rto" and remote.status.strip().upper() == "RTO_CONFIRMED":
        return "The shipment is now being returned, so this change was not sent"
    rivals = ("reattempt", "address_update", "prepaid", "rto") if action == "rto" else (action, "rto")
    if any(w.updated_at > ledger_created_at for w in await successful_writes(session, shipment, *rivals)):
        if action == "rto":
            return "The order has changed since; book the return from the form if it is still wanted"
        return "A newer change has been written since, so this one was not sent"
    if action == "reattempt":
        _, expired = resolve_reattempt_date(None, payload["date"], now_utc=datetime.now(UTC))
        if expired:
            return "That re-attempt date is no longer allowed; make a new booking"
    return None


async def retry_or_reconcile_write(
    session: AsyncSession,
    client: TmsClient,
    shipment: Shipment,
    conversation_id: UUID | None,
    idempotency_key: str,
    endpoint: str,
    payload: dict[str, Any],
) -> tuple[TmsWriteResult, bool, bool]:
    """Check current TMS state first, then retry an unknown write with the exact same key.

    Returns ``(result, reconciled, retried)`` where:
    - ``reconciled=True, retried=False`` means GET confirmed the write landed (or already succeeded), zero POSTs sent.
    - ``reconciled=False, retried=True`` means the write was retried with the original ``idempotency_key`` and succeeded.
    """
    shipment_id = shipment.id
    tms_key_hash = shipment.tms_key_hash
    awb = shipment.awb

    if client.tms_key_hash != tms_key_hash:
        raise ValueError("Tenant mismatch between TmsClient and Shipment")

    ledger = await _lock_ledger_row(
        session,
        idempotency_key=idempotency_key,
        tms_key_hash=tms_key_hash,
    )
    if ledger.awb != awb:
        raise ValueError("AWB mismatch on idempotency ledger retry")

    action = ledger.action
    if ledger.status == IdempotencyStatus.SUCCEEDED.value:
        cached = _build_cached_result(
            ledger, awb=awb, action=action, idempotency_key=idempotency_key
        )
        await session.commit()
        return cached, True, False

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
    created_at = ledger.created_at
    # Release DB row lock before external TMS GET and optional POST.
    await session.commit()

    # Step 1: check current remote state before sending another POST.
    try:
        remote_shipment = await client.get_shipment(awb)
        reconciled, reconciled_details = _reconcile_shipment_write(
            remote_shipment, action, payload
        )
    except TmsError as recon_exc:
        logger.warning(
            "tms_retry_reconcile_get_error awb=%s action=%s tms_key_hash=%s error=%s",
            awb,
            action,
            tms_key_hash,
            recon_exc.safe_detail,
        )
        # A STOP goes out even when the TMS cannot be read. Nothing else is sent blind.
        if action != "opt_out":
            raise TmsRetryRefused(
                "Could not read the shipment from the TMS, so nothing was sent",
                tms_unreadable=True,
            ) from recon_exc
        remote_shipment = None
        reconciled = False
        reconciled_details = {}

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
            return cached, True, False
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
        return reconciled_result, True, False

    if action != "opt_out" and remote_shipment is not None:
        reason = await _refusal_reason(session, shipment, remote_shipment, created_at, action, payload)
        await session.commit()
        if reason:
            raise TmsRetryRefused(reason)

    # Step 2: retry POST using the exact same idempotency_key.
    masked_payload = mask_write_payload(payload)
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
        return cached, True, False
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
            "attempt": ledger.attempts,
            "retry": True,
            "payload": masked_payload,
        },
    )
    await session.commit()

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
        if ledger.status == IdempotencyStatus.SUCCEEDED.value:
            cached = _build_cached_result(
                ledger, awb=awb, action=action, idempotency_key=idempotency_key
            )
            await session.commit()
            return cached, True, False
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
                "retry": True,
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
        if ledger.status == IdempotencyStatus.SUCCEEDED.value:
            cached = _build_cached_result(
                ledger, awb=awb, action=action, idempotency_key=idempotency_key
            )
            await session.commit()
            return cached, True, False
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
                "retry": True,
            },
        )
        await session.commit()
        raise TmsWriteUnknownOutcomeError(
            f"TMS write still has unknown outcome for {action} on {awb}",
            idempotency_key=idempotency_key,
            awb=awb,
            action=action,
            status_code=exc.status_code,
            attempts=recorded_attempts,
        ) from exc

    # A reused key replays the first response, so only the shipment shows what stands now.
    if action != "opt_out":
        try:
            stands, _ = _reconcile_shipment_write(await client.get_shipment(awb), action, payload)
        except TmsError as exc:
            raise TmsRetryRefused(
                "Sent, but the TMS could not be read to confirm it; check again shortly",
                tms_unreadable=True,
            ) from exc
        if not stands:
            raise TmsRetryRefused(
                "The TMS does not show these values; check the shipment and make a new booking"
            )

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
        return cached, True, False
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
            "retried": True,
            "attempts": ledger.attempts,
        },
    )
    await session.commit()
    return result, False, True
