"""SQLAlchemy 2.0 ORM schema matching spec §6 (PostgreSQL 16)."""

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ConversationState(StrEnum):
    """Lifecycle states for an NDR recovery conversation."""

    OPEN = "OPEN"
    AWAITING_REPLY = "AWAITING_REPLY"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    REMINDER_SENT = "REMINDER_SENT"
    VOICE_ESCALATED = "VOICE_ESCALATED"
    HUMAN_TAKEOVER = "HUMAN_TAKEOVER"
    RESOLVED = "RESOLVED"
    OPTED_OUT = "OPTED_OUT"
    CLOSED_POLITE = "CLOSED_POLITE"
    RTO_CONFIRMED = "RTO_CONFIRMED"


class Language(StrEnum):
    """Supported customer communication languages."""

    EN = "en"
    HI = "hi"
    HINGLISH = "hinglish"
    TA = "ta"


class ActionType(StrEnum):
    """Structured NDR resolution outcomes."""

    REATTEMPT = "reattempt"
    ADDRESS_UPDATE = "address_update"
    PREPAID = "prepaid"
    RTO = "rto"
    OPT_OUT = "opt_out"
    CLOSE_POLITELY = "close_politely"
    NO_PROMISE = "no_promise"
    REDIRECT = "redirect"
    NO_REPLY = "no_reply"


class IdempotencyStatus(StrEnum):
    """State of a TMS write-back entry in the idempotency ledger."""

    PENDING = "PENDING"
    SUCCEEDED = "SUCCEEDED"
    UNKNOWN_TIMEOUT = "UNKNOWN_TIMEOUT"
    FAILED_PERMANENT = "FAILED_PERMANENT"


class TimelineActor(StrEnum):
    """Actor recorded on an append-only shipment timeline event."""

    AGENT = "agent"
    CUSTOMER = "customer"
    OPS = "ops"
    SYSTEM = "system"
    VOICE_AGENT = "voice_agent"
    TMS = "tms"


class DeliveryStatus(StrEnum):
    """What became of one message sent through a real messaging channel."""

    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    DELIVERED = "delivered"
    READ = "read"
    FAILED = "failed"
    # We can't tell whether it arrived, so it is never sent again by itself.
    UNKNOWN = "unknown"
    SKIPPED = "skipped"


class InboundStatus(StrEnum):
    """Progress of one customer message received from a messaging channel."""

    RECEIVED = "received"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"


def _sql_in(values: type[StrEnum]) -> str:
    return ", ".join(f"'{member.value}'" for member in values)


class BrandConfig(Base):
    """Per-brand tone, allowed actions, languages, and escalation config (G2)."""

    __tablename__ = "brand_configs"

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    brand_name: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    tone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="warm_concise", server_default="warm_concise"
    )
    allowed_actions: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: ["reattempt", "address_update", "prepaid", "rto"],
        server_default=text('\'["reattempt", "address_update", "prepaid", "rto"]\'::jsonb'),
    )
    languages: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: ["en", "hi", "hinglish", "ta"],
        server_default=text('\'["en", "hi", "hinglish", "ta"]\'::jsonb'),
    )
    escalation_contact: Mapped[str | None] = mapped_column(String(255), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


class Shipment(Base):
    """Tenant-scoped NDR shipment record ingested from TMS poll, webhook, or eval."""

    __tablename__ = "shipments"
    __table_args__ = (
        UniqueConstraint("tms_key_hash", "awb", name="uq_shipments_tms_key_hash_awb"),
        UniqueConstraint("tms_key_hash", "ndr_id", name="uq_shipments_tms_key_hash_ndr_id"),
        CheckConstraint("source IN ('poll', 'webhook', 'eval')", name="valid_source"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    tms_key_hash: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    awb: Mapped[str] = mapped_column(String(64), nullable=False)
    ndr_id: Mapped[str] = mapped_column(String(64), nullable=False)
    brand_name: Mapped[str] = mapped_column(String(160), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt_no: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    attempted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    payment_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="COD", server_default="COD"
    )
    cod_amount: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    courier_remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_name_masked: Mapped[str | None] = mapped_column(String(128), nullable=True)
    customer_pii_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_phone_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    city: Mapped[str | None] = mapped_column(String(100), nullable=True)
    pincode: Mapped[str | None] = mapped_column(String(12), nullable=True)
    address_line1_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    preferred_language: Mapped[str | None] = mapped_column(String(16), nullable=True)
    item_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    tms_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="open", server_default="open"
    )
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, default="poll", server_default="poll"
    )
    tms_key_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    conversations: Mapped[list["Conversation"]] = relationship(
        back_populates="shipment", cascade="all, delete-orphan"
    )
    timeline_events: Mapped[list["TimelineEvent"]] = relationship(
        back_populates="shipment", cascade="all, delete-orphan"
    )


class Conversation(Base):
    """Stateful NDR recovery conversation spanning chat, voice, or eval hooks."""

    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint(f"state IN ({_sql_in(ConversationState)})", name="valid_state"),
        CheckConstraint(
            "channel IN ('whatsapp_web', 'voice_live', 'eval', 'whatsapp', 'telegram')",
            name="valid_channel",
        ),
        CheckConstraint(f"language IN ({_sql_in(Language)})", name="valid_language"),
        CheckConstraint(
            "reminder_count >= 0 AND reminder_count <= 1", name="max_one_reminder"
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    shipment_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tms_key_hash: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    state: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default=ConversationState.OPEN.value,
        server_default=ConversationState.OPEN.value,
        index=True,
    )
    channel: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="whatsapp_web",
        server_default="whatsapp_web",
    )
    language: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=Language.EN.value,
        server_default=Language.EN.value,
    )
    pending_action: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    final_action: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reminder_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_customer_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_agent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_reminder_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_voice_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    taken_over_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_eval: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false", index=True
    )
    opted_out: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    llm_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    input_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    output_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    voice_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    estimated_cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(10, 4),
        nullable=False,
        default=Decimal("0.0000"),
        server_default="0.0000",
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )

    shipment: Mapped[Shipment] = relationship(back_populates="conversations")
    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan"
    )


class Message(Base):
    """Single message turn storing both UI-facing raw text and LLM-safe masked text."""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint(
            "direction IN ('inbound', 'outbound', 'system')", name="valid_direction"
        ),
        CheckConstraint("channel IN ('chat', 'voice', 'ops')", name="valid_channel"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    channel: Mapped[str] = mapped_column(
        String(16), nullable=False, default="chat", server_default="chat"
    )
    body_raw: Mapped[str] = mapped_column(Text, nullable=False)
    body_masked: Mapped[str] = mapped_column(Text, nullable=False)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class TimelineEvent(Base):
    """Append-only audit log event scoped to a shipment."""

    __tablename__ = "timeline_events"
    __table_args__ = (
        CheckConstraint(f"actor IN ({_sql_in(TimelineActor)})", name="valid_actor"),
    )

    id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid4
    )
    shipment_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("shipments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tms_key_hash: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    conversation_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    actor: Mapped[str] = mapped_column(String(24), nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False, index=True)
    payload_masked: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )

    shipment: Mapped[Shipment] = relationship(back_populates="timeline_events")


class IdempotencyLedger(Base):
    """Durable ledger enforcing exactly-once TMS write-backs per tenant key."""

    __tablename__ = "idempotency_ledger"
    __table_args__ = (
        CheckConstraint(
            f"status IN ({_sql_in(IdempotencyStatus)})", name="valid_status"
        ),
    )

    idempotency_key: Mapped[str] = mapped_column(String(255), primary_key=True)
    tms_key_hash: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    awb: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    request_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default=IdempotencyStatus.PENDING.value,
        server_default=IdempotencyStatus.PENDING.value,
    )
    response_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_body: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


class OptOut(Base):
    """Tenant-scoped STOP opt-out registry keyed by (tms_key_hash, phone_hash)."""

    __tablename__ = "opt_outs"

    tms_key_hash: Mapped[str] = mapped_column(String(32), primary_key=True)
    phone_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    awb: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    opted_out_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )


class RateLimitBucket(Base):
    """Shared Postgres token bucket enforcing per-tenant TMS rate limits."""

    __tablename__ = "rate_limit_buckets"

    tms_key_hash: Mapped[str] = mapped_column(String(32), primary_key=True)
    tokens: Mapped[float] = mapped_column(
        Float, nullable=False, default=28.0, server_default="28.0"
    )
    refill_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        server_default=func.now(),
    )
    backoff_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ChannelLink(Base):
    """The WhatsApp number or Telegram chat that one conversation is held with."""

    __tablename__ = "channel_links"
    __table_args__ = (
        CheckConstraint("provider IN ('whatsapp', 'telegram')", name="valid_provider"),
    )

    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    address_enc: Mapped[str] = mapped_column(Text, nullable=False)
    address_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # WhatsApp's own user id: a customer with a username may stop sending their number.
    user_id_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # True when the customer opened the chat from their link, rather than us writing first.
    customer_started: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # Older messages were already read on the web page and are not repeated.
    deliver_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_inbound_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    linked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class MessageDelivery(Base):
    """Delivery of one outbound message; the unique message_id prevents a second send."""

    __tablename__ = "message_deliveries"
    __table_args__ = (
        CheckConstraint(f"status IN ({_sql_in(DeliveryStatus)})", name="valid_status"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid4)
    message_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


class InboundEvent(Base):
    """A customer message stored before it is answered, so a repeated webhook is one turn."""

    __tablename__ = "inbound_events"
    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_inbound_events_provider_external_id"),
        CheckConstraint(f"status IN ({_sql_in(InboundStatus)})", name="valid_status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Encrypted, and cleared once answered. NULL from the start means it wasn't text.
    text_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_text: Mapped[bool] = mapped_column(Boolean, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default=InboundStatus.RECEIVED.value,
        server_default=InboundStatus.RECEIVED.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )
