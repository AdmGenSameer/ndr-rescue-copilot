"""Receive WhatsApp and Telegram messages and run each one as a customer turn."""

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import re
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.templates import render_template
from app.api.customer_turn import broadcast_conversation, run_customer_turn
from app.core.config import Settings
from app.core.crypto import decrypt_secret, encrypt_secret, hash_tms_key
from app.core.db import get_session_factory
from app.messaging.outbound import deliver_conversation, flag_for_desk, settle_failure
from app.messaging.providers import (
    TELEGRAM,
    WHATSAPP,
    address_hash,
    enabled_providers,
    send_telegram,
    send_whatsapp,
)
from app.models.schema import (
    ChannelLink,
    Conversation,
    ConversationState,
    DeliveryStatus,
    InboundEvent,
    InboundStatus,
    Language,
    Message,
    MessageDelivery,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.services.ingest_limits import INACTIVE_STATES

logger = logging.getLogger(__name__)

_MAX_TEXT = 4000
_STALE_PROCESSING = timedelta(minutes=5)
_START_RE = re.compile(r"/?start(?:@\w+)?(?:\s+([0-9a-f]{32}))?", re.IGNORECASE)
_STOP_COMMAND_RE = re.compile(r"/stop(?:@\w+)?", re.IGNORECASE)
_MEDIA_PLACEHOLDER = "[The customer sent something that isn't text]"
_WHATSAPP_MEDIA = {"audio", "contacts", "document", "image", "location", "sticker", "video"}
_TELEGRAM_MEDIA = {
    "animation",
    "audio",
    "contact",
    "document",
    "location",
    "photo",
    "sticker",
    "venue",
    "video",
    "video_note",
    "voice",
}
# Read before any conversation is known, so in two languages.
_NOTICES = {
    "connected": "You're connected. Type your reply here.\nआप जुड़ गए हैं। अपना जवाब यहाँ लिखें।",
    "need_link": (
        "Please open the link from your delivery chat to continue here.\n"
        "यहाँ बात करने के लिए अपनी डिलीवरी चैट का लिंक खोलें।"
    ),
    "unavailable": "This link can't be used here.\nयह लिंक यहाँ काम नहीं करेगा।",
}
# Later news wins, but a late "sent" must not hide "delivered", or anything hide a failure.
_STATUS_RANK = {
    DeliveryStatus.SENDING.value: 0,
    DeliveryStatus.UNKNOWN.value: 0,
    DeliveryStatus.SENT.value: 1,
    DeliveryStatus.DELIVERED.value: 2,
    DeliveryStatus.READ.value: 3,
}


@dataclass(frozen=True)
class IncomingMessage:
    """One customer message in the same shape for both channels."""

    provider: str
    external_id: str
    address: str | None
    # None when it isn't text.
    text: str | None
    reply_to: str | None = None
    user_id: str | None = None


@dataclass(frozen=True)
class StatusUpdate:
    """What WhatsApp reports about a message we sent."""

    external_id: str
    status: str
    error_code: str | None = None


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _dicts(value: Any) -> list[dict[str, Any]]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _whatsapp_message(raw: dict[str, Any]) -> IncomingMessage | None:
    kind = raw.get("type")
    if kind == "text":
        text = _dict(raw.get("text")).get("body")
    elif kind == "button":
        text = _dict(raw.get("button")).get("text")
    elif kind == "interactive":
        reply = _dict(raw.get("interactive"))
        text = (_dict(reply.get("button_reply")) or _dict(reply.get("list_reply"))).get("title")
    elif kind in _WHATSAPP_MEDIA:
        text = None
    else:
        # Reactions, system notes and types we don't know need no answer.
        return None
    if not raw.get("id") or (kind not in _WHATSAPP_MEDIA and not str(text or "").strip()):
        return None
    return IncomingMessage(
        provider=WHATSAPP,
        external_id=str(raw["id"]),
        address=str(raw["from"]) if raw.get("from") else None,
        text=str(text) if text is not None else None,
        reply_to=str(_dict(raw.get("context")).get("id") or "") or None,
        user_id=str(raw["from_user_id"]) if raw.get("from_user_id") else None,
    )


def parse_whatsapp(
    payload: dict[str, Any], phone_number_id: str
) -> tuple[list[IncomingMessage], list[StatusUpdate]]:
    """Read one webhook body. Meta may put many updates, and other numbers', in it."""
    messages: list[IncomingMessage] = []
    statuses: list[StatusUpdate] = []
    for entry in _dicts(payload.get("entry")):
        for change in _dicts(entry.get("changes")):
            value = _dict(change.get("value"))
            if str(_dict(value.get("metadata")).get("phone_number_id")) != phone_number_id:
                continue
            for raw in _dicts(value.get("messages")):
                message = _whatsapp_message(raw)
                if message is not None:
                    messages.append(message)
            for raw in _dicts(value.get("statuses")):
                errors = _dicts(raw.get("errors"))
                if raw.get("id") and raw.get("status"):
                    code = errors[0].get("code") if errors else None
                    statuses.append(
                        StatusUpdate(
                            str(raw["id"]),
                            str(raw["status"]),
                            str(code)[:64] if code is not None else None,
                        )
                    )
    return messages, statuses


def telegram_external_id(chat_id: str, message_id: Any) -> str:
    """Telegram numbers messages per chat, so the chat is part of the id. Hashed for privacy."""
    return f"{address_hash(TELEGRAM, chat_id)[:32]}:{message_id}"


def parse_telegram(payload: dict[str, Any]) -> IncomingMessage | None:
    """Read one update; only new messages in a private chat count."""
    raw = _dict(payload.get("message"))
    chat = _dict(raw.get("chat"))
    if chat.get("type") != "private" or not chat.get("id") or not raw.get("message_id"):
        return None
    chat_id = str(chat["id"])
    text = raw.get("text")
    if not str(text or "").strip():
        if not _TELEGRAM_MEDIA & raw.keys():
            return None
        text = None
    elif _STOP_COMMAND_RE.fullmatch(str(text).strip()):
        text = "STOP"
    reply_to = _dict(raw.get("reply_to_message")).get("message_id")
    return IncomingMessage(
        provider=TELEGRAM,
        external_id=telegram_external_id(chat_id, raw["message_id"]),
        address=chat_id,
        text=text,
        reply_to=str(reply_to) if reply_to else None,
    )


def session_factory_for(app: FastAPI) -> async_sessionmaker[AsyncSession]:
    """Sessions for work that outlives a request."""
    return getattr(app.state, "session_factory", None) or get_session_factory()


def _tenant(settings: Settings) -> str:
    key = settings.TMS_API_KEY.strip()
    return hash_tms_key(key) if key else "default"


async def _notify(settings: Settings, message: IncomingMessage, notice: str) -> None:
    if message.address is None:
        return
    if message.provider == TELEGRAM:
        await send_telegram(settings, message.address, _NOTICES[notice])
    else:
        await send_whatsapp(settings, message.address, text=_NOTICES[notice])


async def _connect(
    session: AsyncSession, settings: Settings, message: IncomingMessage, code: str
) -> tuple[UUID | None, str | None]:
    """Move a web chat to the messaging app that sent its code.

    Returns (conversation to deliver, notice to send).
    """
    if message.address is None:
        return None, None
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == UUID(hex=code)).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None or conv.is_eval or conv.tms_key_hash != _tenant(settings):
        return None, "unavailable"
    if conv.opted_out:
        return None, None
    hashed = address_hash(message.provider, message.address)
    link = await session.get(ChannelLink, conv.id)
    now = datetime.now(UTC)
    if link is not None:
        # The first app to use the link keeps the chat, in case the link was passed on.
        if link.provider != message.provider or link.address_hash != hashed:
            return None, "unavailable"
        link.linked_at = now
        link.last_inbound_at = now
        await session.commit()
        return conv.id, "connected"
    if conv.channel != "whatsapp_web":
        return None, "unavailable"
    last_message_at = (
        await session.execute(
            select(func.max(Message.created_at)).where(
                Message.conversation_id == conv.id,
                Message.direction == "outbound",
                Message.channel.in_(("chat", "ops")),
            )
        )
    ).scalar_one()
    session.add(
        ChannelLink(
            conversation_id=conv.id,
            provider=message.provider,
            address_enc=encrypt_secret(message.address, settings.DATA_ENCRYPTION_KEY),
            address_hash=hashed,
            user_id_hash=(
                address_hash("whatsapp_user", message.user_id) if message.user_id else None
            ),
            customer_started=True,
            deliver_from=last_message_at or now,
            last_inbound_at=now,
            linked_at=now,
        )
    )
    conv.channel = message.provider
    session.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            tms_key_hash=conv.tms_key_hash,
            awb=conv.awb,
            conversation_id=conv.id,
            actor=TimelineActor.CUSTOMER.value,
            event_type="channel_connected",
            payload_masked={"channel": message.provider},
        )
    )
    await session.commit()
    return conv.id, None


async def _find_link(
    session: AsyncSession, settings: Settings, message: IncomingMessage
) -> ChannelLink | None:
    """Find which order a message is about: the one replied to, else the latest one."""
    if message.address is not None:
        identity = ChannelLink.address_hash == address_hash(message.provider, message.address)
    elif message.user_id is not None:
        identity = ChannelLink.user_id_hash == address_hash("whatsapp_user", message.user_id)
    else:
        return None
    query = (
        select(ChannelLink)
        .join(Conversation, Conversation.id == ChannelLink.conversation_id)
        .where(
            identity,
            ChannelLink.provider == message.provider,
            Conversation.tms_key_hash == _tenant(settings),
        )
    )
    if message.reply_to:
        replied = (
            await session.execute(
                query.join(
                    MessageDelivery, MessageDelivery.conversation_id == ChannelLink.conversation_id
                )
                .where(MessageDelivery.external_id == message.reply_to)
                .limit(1)
            )
        ).scalars().first()
        if replied is not None:
            return replied
    return (
        await session.execute(
            query.order_by(
                func.greatest(ChannelLink.linked_at, Conversation.last_agent_at).desc()
            ).limit(1)
        )
    ).scalars().first()


async def receive_message(app: FastAPI, settings: Settings, message: IncomingMessage) -> None:
    """Store one message and start answering it. Returns before the answer is ready."""
    factory = session_factory_for(app)
    start = _START_RE.fullmatch((message.text or "").strip())
    if start is not None and (start.group(1) or message.provider == TELEGRAM):
        if start.group(1):
            async with factory() as session:
                conversation_id, notice = await _connect(
                    session, settings, message, start.group(1).lower()
                )
        else:
            async with factory() as session:
                known = await _find_link(session, settings, message)
            conversation_id, notice = None, "connected" if known else "need_link"
        spawn(app, _after_connect(app, settings, message, conversation_id, notice))
        return

    async with factory() as session:
        link = await _find_link(session, settings, message)
        if link is None:
            logger.info("inbound_message_unmatched provider=%s", message.provider)
            if message.provider == TELEGRAM:
                spawn(app, _notify(settings, message, "need_link"))
            return
        conversation_id = link.conversation_id
        text = (message.text or "").strip()[:_MAX_TEXT]
        inserted = (
            await session.execute(
                pg_insert(InboundEvent)
                .values(
                    provider=message.provider,
                    external_id=message.external_id[:255],
                    conversation_id=conversation_id,
                    text_enc=encrypt_secret(text, settings.DATA_ENCRYPTION_KEY) if text else None,
                    is_text=bool(text),
                )
                .on_conflict_do_nothing()
                .returning(InboundEvent.id)
            )
        ).scalar_one_or_none()
        if inserted is None:
            return
        link.last_inbound_at = datetime.now(UTC)
        if message.user_id:
            link.user_id_hash = address_hash("whatsapp_user", message.user_id)
        await session.commit()
    spawn(app, process_conversation(app, settings, conversation_id))


async def _after_connect(
    app: FastAPI,
    settings: Settings,
    message: IncomingMessage,
    conversation_id: UUID | None,
    notice: str | None,
) -> None:
    if notice is not None:
        await _notify(settings, message, notice)
    if conversation_id is not None:
        await deliver_conversation(session_factory_for(app), settings, conversation_id)
        async with session_factory_for(app)() as session:
            conv = await session.get(Conversation, conversation_id)
            if conv is not None:
                await broadcast_conversation(app, conv)


async def _claim_event(
    session: AsyncSession, settings: Settings, conversation_id: UUID
) -> tuple[int, str | None] | None:
    """Reserve the oldest unanswered message, unless another one is being answered."""
    now = datetime.now(UTC)
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        return None
    events = (
        await session.execute(
            select(InboundEvent)
            .where(
                InboundEvent.conversation_id == conversation_id,
                InboundEvent.status.in_(
                    (InboundStatus.PROCESSING.value, InboundStatus.RECEIVED.value)
                ),
            )
            .order_by(InboundEvent.id)
        )
    ).scalars().all()
    for event in events:
        if event.status != InboundStatus.PROCESSING.value:
            continue
        if now - event.updated_at < _STALE_PROCESSING:
            await session.commit()
            return None
        # The process answering it died part-way. A repeat could book twice, so a person looks.
        event.status = InboundStatus.FAILED.value
        event.text_enc = None
        flag_for_desk(session, conv, conv.shipment_id, "inbound_message_failed")
    event = next((e for e in events if e.status == InboundStatus.RECEIVED.value), None)
    if event is None:
        await session.commit()
        return None
    event.status = InboundStatus.PROCESSING.value
    event.updated_at = now
    text = (
        decrypt_secret(event.text_enc, settings.DATA_ENCRYPTION_KEY) if event.text_enc else None
    )
    event_id = event.id
    await session.commit()
    return event_id, text


async def _answer_media(session: AsyncSession, conversation_id: UUID) -> None:
    """Note a photo or voice message for the desk, and ask the customer to type instead."""
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conversation_id).with_for_update()
        )
    ).scalar_one()
    if conv.opted_out:
        await session.commit()
        return
    now = datetime.now(UTC)
    conv.last_customer_at = now
    session.add(
        Message(
            conversation_id=conv.id,
            direction="inbound",
            channel="chat",
            body_raw=_MEDIA_PLACEHOLDER,
            body_masked=_MEDIA_PLACEHOLDER,
            created_at=now,
        )
    )
    if (
        conv.state not in INACTIVE_STATES
        or conv.state == ConversationState.VOICE_ESCALATED.value
    ):
        reply = render_template("text_only", Language(conv.language))
        conv.last_agent_at = now
        session.add(
            Message(
                conversation_id=conv.id,
                direction="outbound",
                channel="chat",
                body_raw=reply,
                body_masked=reply,
                metadata_json={"state": conv.state, "language": conv.language},
                created_at=now + timedelta(microseconds=1),
            )
        )
    await session.commit()


async def process_conversation(app: FastAPI, settings: Settings, conversation_id: UUID) -> None:
    """Answer one conversation's stored messages in order, one at a time."""
    factory = session_factory_for(app)
    while True:
        async with factory() as session:
            claimed = await _claim_event(session, settings, conversation_id)
        if claimed is None:
            break
        event_id, text = claimed
        status = InboundStatus.DONE.value
        try:
            async with factory() as session:
                if text is None:
                    await _answer_media(session, conversation_id)
                    conv = await session.get(Conversation, conversation_id)
                    if conv is not None:
                        await broadcast_conversation(app, conv)
                else:
                    conv = await session.get(Conversation, conversation_id)
                    shipment = await session.get(Shipment, conv.shipment_id) if conv else None
                    if conv is None or shipment is None:
                        raise LookupError("conversation is gone")
                    await run_customer_turn(app, session, conv, shipment, text)
        except Exception as exc:
            status = InboundStatus.FAILED.value
            logger.error(
                "inbound_turn_failed conv_id=%s error_type=%s",
                conversation_id,
                type(exc).__name__,
            )
        async with factory() as session:
            event = await session.get(InboundEvent, event_id)
            conv = await session.get(Conversation, conversation_id)
            if event is not None:
                event.status = status
                event.text_enc = None
            if status == InboundStatus.FAILED.value and conv is not None:
                flag_for_desk(session, conv, conv.shipment_id, "inbound_message_failed")
            await session.commit()
        await deliver_conversation(factory, settings, conversation_id)


async def apply_status(session: AsyncSession, update: StatusUpdate) -> bool:
    """Store one delivery report. Returns False if we don't know the message (yet)."""
    delivery = (
        await session.execute(
            select(MessageDelivery)
            .where(
                MessageDelivery.provider == WHATSAPP,
                MessageDelivery.external_id == update.external_id,
            )
            .with_for_update()
        )
    ).scalars().first()
    if delivery is None:
        await session.rollback()
        return False
    rank = _STATUS_RANK.get(delivery.status)
    if update.status == "failed":
        if rank is not None and rank < _STATUS_RANK[DeliveryStatus.DELIVERED.value]:
            delivery.status = DeliveryStatus.FAILED.value
            delivery.error_code = update.error_code
            conv = await session.get(Conversation, delivery.conversation_id, with_for_update=True)
            message = await session.get(Message, delivery.message_id)
            if conv is not None and message is not None:
                await settle_failure(session, conv, message, "message_not_delivered")
    elif rank is not None and _STATUS_RANK.get(update.status, -1) > rank:
        delivery.status = update.status
    await session.commit()
    return True


async def apply_statuses(app: FastAPI, updates: list[StatusUpdate]) -> None:
    """Store delivery reports, waiting once for a send whose answer isn't stored yet."""
    factory = session_factory_for(app)
    early: list[StatusUpdate] = []
    for update in updates:
        async with factory() as session:
            if not await apply_status(session, update):
                early.append(update)
    if early:
        await asyncio.sleep(2)
        for update in early:
            async with factory() as session:
                await apply_status(session, update)


async def flag_interrupted(app: FastAPI, settings: Settings) -> None:
    """At startup, hand over messages the previous process was answering when it stopped.

    The API is a single process, so nothing else can still be working on them. They would
    otherwise hold up everything queued behind them, even a STOP.
    """
    if not enabled_providers(settings):
        return
    async with session_factory_for(app)() as session:
        rows = (
            await session.execute(
                select(InboundEvent, Conversation)
                .join(Conversation, Conversation.id == InboundEvent.conversation_id)
                .where(InboundEvent.status == InboundStatus.PROCESSING.value)
                .with_for_update()
            )
        ).all()
        for event, conv in rows:
            event.status = InboundStatus.FAILED.value
            event.text_enc = None
            flag_for_desk(session, conv, conv.shipment_id, "inbound_message_failed")
        await session.commit()


async def resume_unanswered(app: FastAPI, settings: Settings) -> None:
    """After a restart, answer messages that were stored but never started."""
    if not enabled_providers(settings):
        return
    async with session_factory_for(app)() as session:
        waiting = (
            await session.execute(
                select(InboundEvent.conversation_id)
                .where(
                    InboundEvent.status.in_(
                        (InboundStatus.RECEIVED.value, InboundStatus.PROCESSING.value)
                    )
                )
                .distinct()
            )
        ).scalars().all()
    for conversation_id in waiting:
        await process_conversation(app, settings, conversation_id)


async def _guarded(work: Any) -> None:
    try:
        await work
    except Exception as exc:
        # Never log the message: it can hold a chat id or a URL with the bot token.
        logger.error("messaging_task_failed error_type=%s", type(exc).__name__)


def spawn(app: FastAPI, work: Any) -> None:
    """Run work after the webhook has been answered, keeping a reference until it ends."""
    tasks: set[asyncio.Task[None]] = app.state.messaging_tasks
    task = asyncio.create_task(_guarded(work))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


async def drain(app: FastAPI, timeout_seconds: float | None = None) -> None:
    """Wait for running work, for example before shutting down."""
    tasks: set[asyncio.Task[None]] = app.state.messaging_tasks
    while tasks:
        _done, pending = await asyncio.wait(set(tasks), timeout=timeout_seconds)
        if pending:
            return
