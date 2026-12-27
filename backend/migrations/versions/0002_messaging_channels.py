"""WhatsApp and Telegram: channel links, deliveries and received messages.

Revision ID: 0002_messaging_channels
Revises: 0001_initial
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_messaging_channels"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_CHANNEL_CHECK = "ck_conversations_valid_channel"


def _conversation_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["conversation_id"],
        ["conversations.id"],
        name=op.f(f"fk_{table}_conversation_id_conversations"),
        ondelete="CASCADE",
    )


def _now(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.drop_constraint(op.f(_CHANNEL_CHECK), "conversations", type_="check")
    op.create_check_constraint(
        op.f(_CHANNEL_CHECK),
        "conversations",
        "channel IN ('whatsapp_web', 'voice_live', 'eval', 'whatsapp', 'telegram')",
    )

    op.create_table(
        "channel_links",
        sa.Column("conversation_id", _UUID, nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("address_enc", sa.Text(), nullable=False),
        sa.Column("address_hash", sa.String(length=64), nullable=False),
        sa.Column("user_id_hash", sa.String(length=64), nullable=True),
        sa.Column(
            "customer_started", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("deliver_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_inbound_at", sa.DateTime(timezone=True), nullable=True),
        _now("linked_at"),
        sa.CheckConstraint(
            "provider IN ('whatsapp', 'telegram')", name=op.f("ck_channel_links_valid_provider")
        ),
        _conversation_fk("channel_links"),
        sa.PrimaryKeyConstraint("conversation_id", name=op.f("pk_channel_links")),
    )
    op.create_index(op.f("ix_channel_links_address_hash"), "channel_links", ["address_hash"])
    op.create_index(op.f("ix_channel_links_user_id_hash"), "channel_links", ["user_id_hash"])

    op.create_table(
        "message_deliveries",
        sa.Column("id", _UUID, nullable=False),
        sa.Column("message_id", _UUID, nullable=False),
        sa.Column("conversation_id", _UUID, nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        _now("updated_at"),
        sa.CheckConstraint(
            "status IN ('pending', 'sending', 'sent', 'delivered', 'read', 'failed', "
            "'unknown', 'skipped')",
            name=op.f("ck_message_deliveries_valid_status"),
        ),
        _conversation_fk("message_deliveries"),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["messages.id"],
            name=op.f("fk_message_deliveries_message_id_messages"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_message_deliveries")),
        sa.UniqueConstraint("message_id", name=op.f("uq_message_deliveries_message_id")),
    )
    op.create_index(
        op.f("ix_message_deliveries_conversation_id"), "message_deliveries", ["conversation_id"]
    )
    op.create_index(
        op.f("ix_message_deliveries_external_id"), "message_deliveries", ["external_id"]
    )

    op.create_table(
        "inbound_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=False),
        sa.Column("conversation_id", _UUID, nullable=False),
        sa.Column("text_enc", sa.Text(), nullable=True),
        sa.Column("is_text", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="received", nullable=False),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint(
            "status IN ('received', 'processing', 'done', 'failed')",
            name=op.f("ck_inbound_events_valid_status"),
        ),
        _conversation_fk("inbound_events"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_inbound_events")),
        sa.UniqueConstraint(
            "provider", "external_id", name=op.f("uq_inbound_events_provider_external_id")
        ),
    )
    op.create_index(
        op.f("ix_inbound_events_conversation_id"), "inbound_events", ["conversation_id"]
    )


def downgrade() -> None:
    op.drop_table("inbound_events")
    op.drop_table("message_deliveries")
    op.drop_table("channel_links")
    op.execute(
        "UPDATE conversations SET channel = 'whatsapp_web' "
        "WHERE channel IN ('whatsapp', 'telegram')"
    )
    op.drop_constraint(op.f(_CHANNEL_CHECK), "conversations", type_="check")
    op.create_check_constraint(
        op.f(_CHANNEL_CHECK),
        "conversations",
        "channel IN ('whatsapp_web', 'voice_live', 'eval')",
    )
