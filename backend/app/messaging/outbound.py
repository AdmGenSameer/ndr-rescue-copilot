"""Send stored outbound messages to WhatsApp and Telegram, each one at most once.

The chat code only writes ``messages`` rows. This module finds the ones that belong to a
messaging channel and have not been sent yet, so every reply, reminder and desk message goes
through one place that checks opt-outs.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.templates import TEMPLATES
from app.core.config import Settings
from app.core.crypto import decrypt_secret, encrypt_secret
from app.messaging.providers import (
    WHATSAPP,
    SendResult,
    address_hash,
    enabled_providers,
    outreach_phone,
    send_telegram,
    send_whatsapp,
    whatsapp_template,
)
from app.models.schema import (
    ChannelLink,
    Conversation,
    ConversationState,
    DeliveryStatus,
    Language,
    Message,
    MessageDelivery,
    OptOut,
    Shipment,
    TimelineActor,
    TimelineEvent,
)

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 5
_FIRST_RETRY_SECONDS = 30
_STALE_SENDING = timedelta(minutes=2)
# Free text is allowed for 24 hours after the customer's last message; keep a margin.
_WHATSAPP_WINDOW = timedelta(hours=23, minutes=55)
_MAX_CONVERSATIONS_PER_RUN = 100


@dataclass(frozen=True)
class _Claim:
    delivery_id: UUID
    provider: str
    address: str
    text: str
    template: dict[str, Any] | None


def flag_for_desk(session: AsyncSession, conv: Conversation, shipment_id: UUID, reason: str) -> None:
    """Put the chat on the desk's "Needs attention" list."""
    session.add(
        TimelineEvent(
            shipment_id=shipment_id,
            tms_key_hash=conv.tms_key_hash,
            awb=conv.awb,
            conversation_id=conv.id,
            actor=TimelineActor.SYSTEM.value,
            event_type="needs_attention",
            payload_masked={"kind": reason, "channel": conv.channel},
        )
    )


async def settle_failure(
    session: AsyncSession, conv: Conversation, message: Message, reason: str
) -> None:
    """Flag a message that didn't arrive. Don't chase a customer who never got the first one."""
    flag_for_desk(session, conv, conv.shipment_id, reason)
    if str((message.metadata_json or {}).get("template", "")).startswith("opener_"):
        conv.next_reminder_at = None
        conv.next_voice_at = None


async def _get_or_create_link(
    session: AsyncSession, conv: Conversation, shipment: Shipment, settings: Settings
) -> ChannelLink | None:
    link = await session.get(ChannelLink, conv.id)
    if link is not None:
        # The list of allowed recipients may have been shortened since.
        if link.customer_started or link.last_inbound_at or outreach_phone(settings, shipment):
            return link
        return None
    phone = outreach_phone(settings, shipment) if conv.channel == WHATSAPP else None
    if phone is None:
        return None
    link = ChannelLink(
        conversation_id=conv.id,
        provider=WHATSAPP,
        address_enc=encrypt_secret(phone, settings.DATA_ENCRYPTION_KEY),
        address_hash=address_hash(WHATSAPP, phone),
    )
    session.add(link)
    await session.flush()
    return link


async def _is_opted_out(
    session: AsyncSession, conv: Conversation, shipment: Shipment, link: ChannelLink
) -> bool:
    if conv.opted_out:
        return True
    hashes = [value for value in (shipment.customer_phone_hash, link.address_hash) if value]
    return (
        await session.execute(
            select(OptOut.phone_hash).where(
                OptOut.tms_key_hash == conv.tms_key_hash, OptOut.phone_hash.in_(hashes)
            )
        )
    ).first() is not None


def _payload(
    settings: Settings,
    conv: Conversation,
    shipment: Shipment,
    link: ChannelLink,
    message: Message,
    now: datetime,
) -> tuple[dict[str, Any] | None, str | None]:
    """Return (template or None for free text, reason it can't be sent)."""
    if link.provider != WHATSAPP:
        return None, None
    if link.last_inbound_at and now - link.last_inbound_at < _WHATSAPP_WINDOW:
        return None, None
    key = str((message.metadata_json or {}).get("template", ""))
    if key not in TEMPLATES:
        return None, "window_closed"
    language = Language((message.metadata_json or {}).get("language") or conv.language)
    return (
        whatsapp_template(settings, key, language, shipment.brand_name, shipment.awb),
        None,
    )


async def _claim_next(
    session: AsyncSession, conversation_id: UUID, settings: Settings
) -> _Claim | None:
    """Reserve the oldest unsent message and commit, so no other process can send it too."""
    while True:
        now = datetime.now(UTC)
        conv = (
            await session.execute(
                select(Conversation)
                .where(Conversation.id == conversation_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if conv is None or conv.is_eval or conv.channel not in enabled_providers(settings):
            return None
        shipment = await session.get(Shipment, conv.shipment_id)
        if shipment is None:
            return None
        link = await _get_or_create_link(session, conv, shipment, settings)

        query = (
            select(Message, MessageDelivery)
            .outerjoin(MessageDelivery, MessageDelivery.message_id == Message.id)
            .where(
                Message.conversation_id == conv.id,
                Message.direction == "outbound",
                Message.channel.in_(("chat", "ops")),
                or_(
                    MessageDelivery.id.is_(None),
                    MessageDelivery.status.in_(
                        (DeliveryStatus.PENDING.value, DeliveryStatus.SENDING.value)
                    ),
                ),
            )
            .order_by(Message.created_at, Message.id)
            .limit(1)
            .execution_options(populate_existing=True)
        )
        if link is not None and link.deliver_from is not None:
            query = query.where(Message.created_at >= link.deliver_from)
        row = (await session.execute(query)).first()
        if row is None:
            await session.commit()
            return None
        message, delivery = row

        if delivery is not None and delivery.status == DeliveryStatus.SENDING.value:
            if now - delivery.updated_at < _STALE_SENDING:
                await session.commit()
                return None
            # The process that was sending it died. It may have arrived, so don't repeat it.
            delivery.status = DeliveryStatus.UNKNOWN.value
            delivery.error_code = "interrupted"
            flag_for_desk(session, conv, shipment.id, "message_delivery_unknown")
            await session.commit()
            continue
        if delivery is not None and delivery.next_attempt_at and delivery.next_attempt_at > now:
            # Later messages wait too, so the customer reads them in order.
            await session.commit()
            return None

        if delivery is None:
            delivery = MessageDelivery(
                message_id=message.id,
                conversation_id=conv.id,
                provider=conv.channel,
                status=DeliveryStatus.PENDING.value,
                attempts=0,
            )
            session.add(delivery)

        if link is None:
            delivery.status = DeliveryStatus.FAILED.value
            delivery.error_code = "recipient_not_allowed"
            await settle_failure(session, conv, message, "message_not_delivered")
            await session.commit()
            continue
        # Only the reply that confirms the STOP itself may still go out.
        confirms_stop = (message.metadata_json or {}).get(
            "state"
        ) == ConversationState.OPTED_OUT.value
        if not confirms_stop and await _is_opted_out(session, conv, shipment, link):
            delivery.status = DeliveryStatus.SKIPPED.value
            delivery.error_code = "opted_out"
            await session.commit()
            continue
        template, problem = _payload(settings, conv, shipment, link, message, now)
        if problem is not None:
            delivery.status = DeliveryStatus.FAILED.value
            delivery.error_code = problem
            await settle_failure(session, conv, message, "message_not_delivered")
            await session.commit()
            continue

        delivery.status = DeliveryStatus.SENDING.value
        delivery.attempts += 1
        delivery.next_attempt_at = None
        delivery.updated_at = now
        address = decrypt_secret(link.address_enc, settings.DATA_ENCRYPTION_KEY)
        await session.flush()
        claim = _Claim(delivery.id, link.provider, address, message.body_raw, template)
        await session.commit()
        return claim


async def _record(session: AsyncSession, claim: _Claim, result: SendResult) -> bool:
    """Store the outcome. Returns False when the conversation has to wait before the next one."""
    delivery = await session.get(MessageDelivery, claim.delivery_id, with_for_update=True)
    if delivery is None:
        return False
    now = datetime.now(UTC)
    delivery.updated_at = now
    delivery.error_code = result.error_code
    if result.status == "sent":
        delivery.status = DeliveryStatus.SENT.value
        delivery.external_id = result.external_id
    elif result.status == "retry" and delivery.attempts < MAX_ATTEMPTS:
        delivery.status = DeliveryStatus.PENDING.value
        wait = result.retry_after or _FIRST_RETRY_SECONDS * 2 ** (delivery.attempts - 1)
        delivery.next_attempt_at = now + timedelta(seconds=wait)
    else:
        unknown = result.status == "unknown"
        delivery.status = (
            DeliveryStatus.UNKNOWN.value if unknown else DeliveryStatus.FAILED.value
        )
        conv = await session.get(Conversation, delivery.conversation_id, with_for_update=True)
        message = await session.get(Message, delivery.message_id)
        if conv is not None and message is not None:
            if unknown:
                flag_for_desk(session, conv, conv.shipment_id, "message_delivery_unknown")
            else:
                await settle_failure(session, conv, message, "message_not_delivered")
    status = delivery.status
    attempts = delivery.attempts
    await session.commit()
    logger.log(
        logging.INFO if status == DeliveryStatus.SENT.value else logging.WARNING,
        "message_delivery conv_id=%s provider=%s status=%s error_code=%s attempts=%d",
        delivery.conversation_id,
        claim.provider,
        status,
        result.error_code,
        attempts,
    )
    return status != DeliveryStatus.PENDING.value


async def deliver_conversation(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings, conversation_id: UUID
) -> int:
    """Send everything one conversation is waiting to send. Returns how many were sent."""
    sent = 0
    if not enabled_providers(settings):
        return sent
    while True:
        async with session_factory() as session:
            claim = await _claim_next(session, conversation_id, settings)
        if claim is None:
            return sent
        # No database connection is held during the HTTP call.
        if claim.provider == WHATSAPP:
            result = await send_whatsapp(
                settings, claim.address, text=claim.text, template=claim.template
            )
        else:
            result = await send_telegram(settings, claim.address, claim.text)
        async with session_factory() as session:
            may_continue = await _record(session, claim, result)
        sent += result.status == "sent"
        if not may_continue:
            return sent


async def deliver_pending(
    session_factory: async_sessionmaker[AsyncSession], settings: Settings
) -> int:
    """Send what is due in every conversation: openers, reminders and retries."""
    providers = enabled_providers(settings)
    if not providers:
        return 0
    now = datetime.now(UTC)
    async with session_factory() as session:
        due = (
            await session.execute(
                select(Conversation.id)
                .join(Message, Message.conversation_id == Conversation.id)
                .outerjoin(ChannelLink, ChannelLink.conversation_id == Conversation.id)
                .outerjoin(MessageDelivery, MessageDelivery.message_id == Message.id)
                .where(
                    Conversation.channel.in_(providers),
                    Conversation.is_eval.is_(False),
                    Message.direction == "outbound",
                    Message.channel.in_(("chat", "ops")),
                    or_(
                        ChannelLink.deliver_from.is_(None),
                        Message.created_at >= ChannelLink.deliver_from,
                    ),
                    or_(
                        MessageDelivery.id.is_(None),
                        and_(
                            MessageDelivery.status == DeliveryStatus.PENDING.value,
                            MessageDelivery.next_attempt_at <= now,
                        ),
                        and_(
                            MessageDelivery.status == DeliveryStatus.SENDING.value,
                            MessageDelivery.updated_at <= now - _STALE_SENDING,
                        ),
                    ),
                )
                .distinct()
                .limit(_MAX_CONVERSATIONS_PER_RUN)
            )
        ).scalars().all()
    sent = 0
    for conversation_id in due:
        try:
            sent += await deliver_conversation(session_factory, settings, conversation_id)
        except Exception as exc:
            logger.warning(
                "message_delivery_error conv_id=%s error_type=%s",
                conversation_id,
                type(exc).__name__,
            )
    return sent
