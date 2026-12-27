"""Which conversations need a person at the ops desk, and why."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.config import Settings
from app.models.schema import (
    Conversation,
    ConversationState,
    IdempotencyLedger,
    IdempotencyStatus,
    Shipment,
    TimelineEvent,
)
from app.services.ingest_limits import INACTIVE_STATES
from app.tms.writeback import unsettled_writes

_WRITTEN_ACTIONS = ("reattempt", "address_update", "prepaid", "rto")
# Timeline events that mean somebody, or a confirmed outcome, has dealt with an earlier flag.
_HANDLED_EVENTS = ("human_release", "outcome_confirmed", "ops_write_reconciled")


async def _shipments_with_unknown_writes(session: AsyncSession) -> list[Shipment]:
    candidates = (
        await session.execute(
            select(Shipment).where(
                select(IdempotencyLedger.idempotency_key)
                .where(
                    IdempotencyLedger.tms_key_hash == Shipment.tms_key_hash,
                    IdempotencyLedger.awb == Shipment.awb,
                    IdempotencyLedger.status.in_(
                        (IdempotencyStatus.UNKNOWN_TIMEOUT.value, IdempotencyStatus.PENDING.value)
                    ),
                )
                .exists()
            )
        )
    ).scalars().all()
    # A later write can have replaced an unknown one, which only the ledger rules can tell.
    return [shipment for shipment in candidates if await unsettled_writes(session, shipment)]


def _is_silent(settings: Settings) -> ColumnElement[bool]:
    """The customer went quiet and no timer is left that would do anything about it."""
    quiet_since = datetime.now(UTC) - timedelta(
        seconds=settings.REMINDER_AFTER_SECONDS + settings.VOICE_AFTER_SECONDS
    )
    return and_(
        # Eval chats never get timers, so every unfinished one would look silent.
        Conversation.is_eval.is_(False),
        Conversation.opted_out.is_(False),
        or_(
            Conversation.state == ConversationState.VOICE_ESCALATED.value,
            and_(
                Conversation.state.not_in(INACTIVE_STATES),
                func.coalesce(Conversation.final_action, "").not_in(_WRITTEN_ACTIONS),
                Conversation.next_reminder_at.is_(None),
                Conversation.next_voice_at.is_(None),
                Conversation.updated_at <= quiet_since,
            ),
        ),
    )


def _is_flagged() -> ColumnElement[bool]:
    """An event asked for the desk and nothing has settled it since."""
    handled = aliased(TimelineEvent)
    handled_later = (
        select(handled.id)
        .where(
            handled.conversation_id == TimelineEvent.conversation_id,
            or_(
                handled.event_type.in_(_HANDLED_EVENTS),
                # The customer sorted it out in the chat. A STOP settles nothing.
                and_(
                    handled.event_type == "tms_write_succeeded",
                    handled.payload_masked["action"].astext.in_(_WRITTEN_ACTIONS),
                ),
            ),
            handled.created_at >= TimelineEvent.created_at,
        )
        .exists()
    )
    return and_(
        Conversation.opted_out.is_(False),
        select(TimelineEvent.id)
        .where(
            TimelineEvent.conversation_id == Conversation.id,
            or_(
                TimelineEvent.event_type == "needs_attention",
                and_(
                    TimelineEvent.event_type == "guard_triggered",
                    TimelineEvent.payload_masked["kind"].astext == "change_after_return",
                ),
            ),
            or_(
                Conversation.resolved_at.is_(None),
                TimelineEvent.created_at > Conversation.resolved_at,
            ),
            ~handled_later,
        )
        .correlate(Conversation)
        .exists(),
    )


async def attention_conditions(
    session: AsyncSession, settings: Settings
) -> dict[str, ColumnElement[bool]]:
    """Return one SQL condition per reason, most urgent first."""
    unknown = await _shipments_with_unknown_writes(session)
    return {
        "takeover": Conversation.state == ConversationState.HUMAN_TAKEOVER.value,
        "write_unknown": Conversation.shipment_id.in_([shipment.id for shipment in unknown]),
        # After a STOP the desk can't take the chat over, so it could never clear this.
        "write_rejected": and_(
            Conversation.opted_out.is_(False),
            func.coalesce(Conversation.pending_action["status"].astext, "") == "failed_permanent",
        ),
        "flagged": _is_flagged(),
        "silent": _is_silent(settings),
    }
