"""Limits on how many customer conversations ingestion may have open at once."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.schema import Conversation, ConversationState

# The automation is finished with these: resolved, blocked, or handed to a person or voice.
INACTIVE_STATES = (
    ConversationState.HUMAN_TAKEOVER.value,
    ConversationState.OPTED_OUT.value,
    ConversationState.CLOSED_POLITE.value,
    ConversationState.RESOLVED.value,
    ConversationState.RTO_CONFIRMED.value,
    ConversationState.VOICE_ESCALATED.value,
)


async def count_open_conversations(
    session: AsyncSession, tms_key_hash: str, settings: Settings
) -> int:
    """Count this tenant's real conversations the automation is still working on.

    Anything counted for ever would fill the cap and stop ingestion for good. So inactive
    states are left out, and so are abandoned chats: a customer who replies after the only
    reminder and then goes quiet has no timer left that would ever change the state.
    """
    quiet_since = datetime.now(UTC) - timedelta(
        seconds=settings.REMINDER_AFTER_SECONDS + settings.VOICE_AFTER_SECONDS
    )
    last_activity = func.greatest(
        Conversation.created_at, Conversation.last_agent_at, Conversation.last_customer_at
    )
    return (
        await session.execute(
            select(func.count(Conversation.id)).where(
                Conversation.tms_key_hash == tms_key_hash,
                Conversation.is_eval.is_(False),
                Conversation.opted_out.is_(False),
                Conversation.state.not_in(INACTIVE_STATES),
                or_(
                    Conversation.next_reminder_at.is_not(None),
                    Conversation.next_voice_at.is_not(None),
                    last_activity > quiet_since,
                ),
            )
        )
    ).scalar_one()
