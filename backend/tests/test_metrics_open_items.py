"""Regression tests for metrics total spend per rescue and STOP after booking."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.crypto import hash_tms_key
from app.main import create_app
from app.models.schema import Conversation, ConversationState, Shipment
from app.models.seed import seed_default_brands
from tests.fake_tms import FakeTmsServer
from tests.test_api_eval import _build_tms_factory, _make_async_client, _make_settings, _override_db
from tests.test_perk_questions import _TOMORROW_MORNING, _chat, _turn

pytestmark = pytest.mark.asyncio


async def test_metrics_avg_cost_uses_total_spend_divided_by_rescues(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """avg_cost_inr_per_rescue must divide total spend across ALL contacted chats by rescued_count."""
    await seed_default_brands(db_session)
    now = datetime.now(UTC)
    t_hash = hash_tms_key(f"dlv_cost_{uuid4().hex[:8]}")

    rows = [
        ("reattempt", ConversationState.RESOLVED.value, Decimal("2.0000"), False),
        ("rto", ConversationState.RTO_CONFIRMED.value, Decimal("3.0000"), False),
        ("opt_out", ConversationState.OPTED_OUT.value, Decimal("5.0000"), True),
    ]
    for idx, (action, state, cost, opted_out) in enumerate(rows):
        awb = f"AWB-COST-{idx}-{uuid4().hex[:6].upper()}"
        ship = Shipment(
            tms_key_hash=t_hash,
            awb=awb,
            ndr_id=f"NDR-{awb}",
            brand_name="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            source="poll",
        )
        db_session.add(ship)
        await db_session.flush()
        db_session.add(
            Conversation(
                shipment_id=ship.id,
                tms_key_hash=t_hash,
                awb=awb,
                state=state,
                channel="whatsapp_web",
                language="en",
                final_action=action,
                is_eval=False,
                opted_out=opted_out,
                estimated_cost_inr=cost,
                created_at=now - timedelta(seconds=60),
                resolved_at=now,
            )
        )
    await db_session.commit()

    app = create_app(
        tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine),
        settings_override=_make_settings(OPS_API_TOKEN="ops-cost"),
    )
    _override_db(app, db_session)
    async with _make_async_client(app) as client:
        resp = await client.get("/api/metrics", headers={"Authorization": "Bearer ops-cost"})
        assert resp.status_code == 200
        m = resp.json()
        assert m["rescued_count"] == 1
        assert abs(m["total_cost_inr"] - 10.0) < 0.01
        assert abs(m["avg_cost_inr_per_rescue"] - 10.0) < 0.01


async def test_stop_after_booking_keeps_rescue_in_metrics(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """A STOP after a confirmed booking blocks messages, counts as opted_out, AND keeps the rescue."""
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING))
        await chat.say("Yes")
        assert chat.conv.state == ConversationState.RESOLVED.value
        assert chat.conv.final_action == "reattempt"

        await chat.say("STOP")
        assert chat.conv.opted_out is True
        assert chat.conv.state == ConversationState.OPTED_OUT.value
        assert chat.conv.final_action == "reattempt"

    app = create_app(
        tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine),
        settings_override=_make_settings(OPS_API_TOKEN="ops-stop"),
    )
    _override_db(app, db_session)
    async with _make_async_client(app) as client:
        resp = await client.get("/api/metrics?include_eval=true", headers={"Authorization": "Bearer ops-stop"})
        assert resp.status_code == 200
        m = resp.json()
        assert m["rescued_count"] >= 1
        assert m["opted_out"] >= 1
