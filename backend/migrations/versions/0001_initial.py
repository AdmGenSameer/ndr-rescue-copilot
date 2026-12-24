"""Initial PostgreSQL 16 schema for Dellivery NDR Rescue.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-24
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "brand_configs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("brand_name", sa.String(length=160), nullable=False),
        sa.Column(
            "tone",
            sa.String(length=64),
            server_default="warm_concise",
            nullable=False,
        ),
        sa.Column(
            "allowed_actions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text(
                '\'["reattempt", "address_update", "prepaid", "rto"]\'::jsonb'
            ),
            nullable=False,
        ),
        sa.Column(
            "languages",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text('\'["en", "hi", "hinglish", "ta"]\'::jsonb'),
            nullable=False,
        ),
        sa.Column("escalation_contact", sa.String(length=255), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_brand_configs")),
        sa.UniqueConstraint("brand_name", name=op.f("uq_brand_configs_brand_name")),
    )

    op.create_table(
        "idempotency_ledger",
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("tms_key_hash", sa.String(length=32), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column(
            "request_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=24),
            server_default="PENDING",
            nullable=False,
        ),
        sa.Column("response_code", sa.Integer(), nullable=True),
        sa.Column(
            "response_body",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column(
            "attempts", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'SUCCEEDED', 'UNKNOWN_TIMEOUT', 'FAILED_PERMANENT')",
            name=op.f("ck_idempotency_ledger_valid_status"),
        ),
        sa.PrimaryKeyConstraint(
            "idempotency_key", name=op.f("pk_idempotency_ledger")
        ),
    )
    op.create_index(
        op.f("ix_idempotency_ledger_awb"),
        "idempotency_ledger",
        ["awb"],
        unique=False,
    )
    op.create_index(
        op.f("ix_idempotency_ledger_tms_key_hash"),
        "idempotency_ledger",
        ["tms_key_hash"],
        unique=False,
    )

    op.create_table(
        "opt_outs",
        sa.Column("tms_key_hash", sa.String(length=32), nullable=False),
        sa.Column("phone_hash", sa.String(length=64), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=255), nullable=True),
        sa.Column(
            "opted_out_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint(
            "tms_key_hash", "phone_hash", name=op.f("pk_opt_outs")
        ),
    )

    op.create_table(
        "rate_limit_buckets",
        sa.Column("tms_key_hash", sa.String(length=32), nullable=False),
        sa.Column(
            "tokens", sa.Float(), server_default="28.0", nullable=False
        ),
        sa.Column(
            "refill_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("backoff_until", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint(
            "tms_key_hash", name=op.f("pk_rate_limit_buckets")
        ),
    )

    op.create_table(
        "shipments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tms_key_hash", sa.String(length=32), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column("ndr_id", sa.String(length=64), nullable=False),
        sa.Column("brand_name", sa.String(length=160), nullable=False),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column(
            "attempt_no", sa.Integer(), server_default="1", nullable=False
        ),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "payment_mode",
            sa.String(length=32),
            server_default="COD",
            nullable=False,
        ),
        sa.Column("cod_amount", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("courier_remark", sa.Text(), nullable=True),
        sa.Column("customer_name_masked", sa.String(length=128), nullable=True),
        sa.Column("customer_pii_enc", sa.Text(), nullable=True),
        sa.Column("customer_phone_hash", sa.String(length=64), nullable=True),
        sa.Column("city", sa.String(length=100), nullable=True),
        sa.Column("pincode", sa.String(length=12), nullable=True),
        sa.Column("address_line1_enc", sa.Text(), nullable=True),
        sa.Column("preferred_language", sa.String(length=16), nullable=True),
        sa.Column("item_summary", sa.Text(), nullable=True),
        sa.Column(
            "tms_status",
            sa.String(length=32),
            server_default="open",
            nullable=False,
        ),
        sa.Column(
            "source",
            sa.String(length=16),
            server_default="poll",
            nullable=False,
        ),
        sa.Column("tms_key_ref", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('poll', 'webhook', 'eval')",
            name=op.f("ck_shipments_valid_source"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_shipments")),
        sa.UniqueConstraint(
            "tms_key_hash",
            "awb",
            name="uq_shipments_tms_key_hash_awb",
        ),
        sa.UniqueConstraint(
            "tms_key_hash",
            "ndr_id",
            name="uq_shipments_tms_key_hash_ndr_id",
        ),
    )
    op.create_index(
        op.f("ix_shipments_customer_phone_hash"),
        "shipments",
        ["customer_phone_hash"],
        unique=False,
    )
    op.create_index(
        op.f("ix_shipments_tms_key_hash"),
        "shipments",
        ["tms_key_hash"],
        unique=False,
    )

    op.create_table(
        "conversations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("shipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tms_key_hash", sa.String(length=32), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column(
            "state",
            sa.String(length=32),
            server_default="OPEN",
            nullable=False,
        ),
        sa.Column(
            "channel",
            sa.String(length=24),
            server_default="whatsapp_web",
            nullable=False,
        ),
        sa.Column(
            "language",
            sa.String(length=16),
            server_default="en",
            nullable=False,
        ),
        sa.Column(
            "pending_action",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
        sa.Column("final_action", sa.String(length=32), nullable=True),
        sa.Column(
            "reminder_count", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column("last_customer_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_agent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_reminder_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_voice_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("taken_over_by", sa.String(length=128), nullable=True),
        sa.Column(
            "is_eval",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column(
            "opted_out",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column("llm_model", sa.String(length=128), nullable=True),
        sa.Column(
            "input_tokens", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "output_tokens", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "voice_seconds", sa.Integer(), server_default="0", nullable=False
        ),
        sa.Column(
            "estimated_cost_inr",
            sa.Numeric(precision=10, scale=4),
            server_default="0.0000",
            nullable=False,
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "state IN ('OPEN', 'AWAITING_REPLY', 'AWAITING_CONFIRMATION', 'REMINDER_SENT', "
            "'VOICE_ESCALATED', 'HUMAN_TAKEOVER', 'RESOLVED', 'OPTED_OUT', "
            "'CLOSED_POLITE', 'RTO_CONFIRMED')",
            name=op.f("ck_conversations_valid_state"),
        ),
        sa.CheckConstraint(
            "channel IN ('whatsapp_web', 'voice_live', 'eval')",
            name=op.f("ck_conversations_valid_channel"),
        ),
        sa.CheckConstraint(
            "language IN ('en', 'hi', 'hinglish', 'ta')",
            name=op.f("ck_conversations_valid_language"),
        ),
        sa.CheckConstraint(
            "reminder_count >= 0 AND reminder_count <= 1",
            name=op.f("ck_conversations_max_one_reminder"),
        ),
        sa.ForeignKeyConstraint(
            ["shipment_id"],
            ["shipments.id"],
            name=op.f("fk_conversations_shipment_id_shipments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_conversations")),
    )
    op.create_index(
        op.f("ix_conversations_awb"), "conversations", ["awb"], unique=False
    )
    op.create_index(
        op.f("ix_conversations_is_eval"),
        "conversations",
        ["is_eval"],
        unique=False,
    )
    op.create_index(
        op.f("ix_conversations_shipment_id"),
        "conversations",
        ["shipment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_conversations_state"), "conversations", ["state"], unique=False
    )
    op.create_index(
        op.f("ix_conversations_tms_key_hash"),
        "conversations",
        ["tms_key_hash"],
        unique=False,
    )

    op.create_table(
        "messages",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "conversation_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column(
            "channel",
            sa.String(length=16),
            server_default="chat",
            nullable=False,
        ),
        sa.Column("body_raw", sa.Text(), nullable=False),
        sa.Column("body_masked", sa.Text(), nullable=False),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "direction IN ('inbound', 'outbound', 'system')",
            name=op.f("ck_messages_valid_direction"),
        ),
        sa.CheckConstraint(
            "channel IN ('chat', 'voice', 'ops')",
            name=op.f("ck_messages_valid_channel"),
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_messages_conversation_id_conversations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_messages")),
    )
    op.create_index(
        op.f("ix_messages_conversation_id"),
        "messages",
        ["conversation_id"],
        unique=False,
    )

    op.create_table(
        "timeline_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("shipment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tms_key_hash", sa.String(length=32), nullable=False),
        sa.Column("awb", sa.String(length=64), nullable=False),
        sa.Column(
            "conversation_id", postgresql.UUID(as_uuid=True), nullable=True
        ),
        sa.Column("actor", sa.String(length=24), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column(
            "payload_masked",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "actor IN ('agent', 'customer', 'ops', 'system', 'voice_agent', 'tms')",
            name=op.f("ck_timeline_events_valid_actor"),
        ),
        sa.ForeignKeyConstraint(
            ["conversation_id"],
            ["conversations.id"],
            name=op.f("fk_timeline_events_conversation_id_conversations"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["shipment_id"],
            ["shipments.id"],
            name=op.f("fk_timeline_events_shipment_id_shipments"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_timeline_events")),
    )
    op.create_index(
        op.f("ix_timeline_events_awb"),
        "timeline_events",
        ["awb"],
        unique=False,
    )
    op.create_index(
        op.f("ix_timeline_events_conversation_id"),
        "timeline_events",
        ["conversation_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_timeline_events_event_type"),
        "timeline_events",
        ["event_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_timeline_events_shipment_id"),
        "timeline_events",
        ["shipment_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_timeline_events_tms_key_hash"),
        "timeline_events",
        ["tms_key_hash"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_timeline_events_tms_key_hash"), table_name="timeline_events"
    )
    op.drop_index(
        op.f("ix_timeline_events_shipment_id"), table_name="timeline_events"
    )
    op.drop_index(
        op.f("ix_timeline_events_event_type"), table_name="timeline_events"
    )
    op.drop_index(
        op.f("ix_timeline_events_conversation_id"), table_name="timeline_events"
    )
    op.drop_index(op.f("ix_timeline_events_awb"), table_name="timeline_events")
    op.drop_table("timeline_events")

    op.drop_index(op.f("ix_messages_conversation_id"), table_name="messages")
    op.drop_table("messages")

    op.drop_index(
        op.f("ix_conversations_tms_key_hash"), table_name="conversations"
    )
    op.drop_index(op.f("ix_conversations_state"), table_name="conversations")
    op.drop_index(
        op.f("ix_conversations_shipment_id"), table_name="conversations"
    )
    op.drop_index(op.f("ix_conversations_is_eval"), table_name="conversations")
    op.drop_index(op.f("ix_conversations_awb"), table_name="conversations")
    op.drop_table("conversations")

    op.drop_index(
        op.f("ix_shipments_tms_key_hash"), table_name="shipments"
    )
    op.drop_index(
        op.f("ix_shipments_customer_phone_hash"), table_name="shipments"
    )
    op.drop_table("shipments")

    op.drop_table("rate_limit_buckets")
    op.drop_table("opt_outs")

    op.drop_index(
        op.f("ix_idempotency_ledger_tms_key_hash"),
        table_name="idempotency_ledger",
    )
    op.drop_index(
        op.f("ix_idempotency_ledger_awb"), table_name="idempotency_ledger"
    )
    op.drop_table("idempotency_ledger")

    op.drop_table("brand_configs")
