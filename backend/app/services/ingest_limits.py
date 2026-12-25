"""Limits on how many customer conversations ingestion may have open at once."""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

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


async def count_open_conversations(session: AsyncSession, tms_key_hash: str) -> int:
    """Count this tenant's real conversations the automation is still working on.

    Silent customers end in ``VOICE_ESCALATED``. Counting those would fill the cap for
    good and stop ingestion, so inactive states are left out.
    """
    return (
        await session.execute(
            select(func.count(Conversation.id)).where(
                Conversation.tms_key_hash == tms_key_hash,
                Conversation.is_eval.is_(False),
                Conversation.opted_out.is_(False),
                Conversation.state.not_in(INACTIVE_STATES),
            )
        )
    ).scalar_one()
