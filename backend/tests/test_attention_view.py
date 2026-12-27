"""Tests for the ops "Needs attention" view and stable paging (plan tasks 5.3 and 5.5)."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.crypto import hash_tms_key
from app.main import create_app
from app.models.schema import Conversation, IdempotencyLedger, Shipment, TimelineEvent
from app.tms.writeback import compute_idempotency_key
from tests.fake_tms import FakeTmsServer
from tests.test_api_eval import _build_tms_factory, _make_async_client, _make_settings, _override_db

pytestmark = pytest.mark.asyncio

_LONG_AGO = datetime.now(UTC) - timedelta(days=2)


class _Desk:
    """Seeds chats under one search prefix, so rows already in the dev database don't matter."""

    def __init__(self, db: AsyncSession, client: Any) -> None:
        self.db = db
        self.client = client
        self.prefix = f"ATT{uuid4().hex[:8].upper()}"
        self.count = 0

    async def chat(self, *, key: str = "one", awb: str | None = None, **fields: Any) -> Conversation:
        self.count += 1
        awb = awb or f"{self.prefix}-{self.count}"
        ship = Shipment(
            tms_key_hash=hash_tms_key(f"{self.prefix}-{key}"),
            awb=awb,
            ndr_id=f"NDR-{awb}",
            brand_name="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            source="poll",
        )
        self.db.add(ship)
        await self.db.flush()
        conv = Conversation(
            **{
                "shipment_id": ship.id,
                "tms_key_hash": ship.tms_key_hash,
                "awb": awb,
                "state": "AWAITING_REPLY",
                **fields,
            }
        )
        self.db.add(conv)
        await self.db.flush()
        return conv

    async def event(self, conv: Conversation, event_type: str, **payload: Any) -> None:
        self.db.add(
            TimelineEvent(
                shipment_id=conv.shipment_id,
                tms_key_hash=conv.tms_key_hash,
                awb=conv.awb,
                conversation_id=conv.id,
                actor="system",
                event_type=event_type,
                payload_masked=payload,
            )
        )
        await self.db.flush()

    async def ledger(self, conv: Conversation, action: str, status: str, at: datetime) -> None:
        payload = {"n": uuid4().hex}
        self.db.add(
            IdempotencyLedger(
                idempotency_key=compute_idempotency_key(
                    conv.tms_key_hash, conv.awb, f"NDR-{conv.awb}", action, payload
                ),
                tms_key_hash=conv.tms_key_hash,
                awb=conv.awb,
                action=action,
                request_payload=payload,
                status=status,
                created_at=at,
                updated_at=at,
            )
        )
        await self.db.flush()

    async def fetch(self, **params: Any) -> dict[str, Any]:
        resp = await self.client.get(
            "/api/conversations",
            params={"q": self.prefix, **params},
            headers={"Authorization": "Bearer ops-att"},
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    async def reasons(self) -> dict[str, list[str]]:
        body = await self.fetch(attention=True)
        assert body["total"] == len(body["items"]) == body["attention_total"]
        return {item["id"]: item["attention_reasons"] for item in body["items"]}


@pytest_asyncio.fixture
async def desk(db_session: AsyncSession, db_engine: AsyncEngine):
    app = create_app(
        tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine),
        settings_override=_make_settings(OPS_API_TOKEN="ops-att"),
    )
    _override_db(app, db_session)
    async with _make_async_client(app) as client:
        yield _Desk(db_session, client)


async def test_only_chats_that_need_a_person_are_listed_with_their_reason(desk: _Desk) -> None:
    now = datetime.now(UTC)
    await desk.chat(next_reminder_at=now + timedelta(minutes=10))
    await desk.chat(state="RESOLVED", final_action="reattempt", resolved_at=now, updated_at=_LONG_AGO)
    taken = await desk.chat(state="HUMAN_TAKEOVER", taken_over_by="ops")
    rejected = await desk.chat(
        pending_action={"action": "ops_reconcile", "status": "failed_permanent"},
        next_reminder_at=now,
    )
    called = await desk.chat(state="VOICE_ESCALATED")

    assert await desk.reasons() == {
        str(taken.id): ["takeover"],
        str(rejected.id): ["write_rejected"],
        str(called.id): ["silent"],
    }
    everything = await desk.fetch()
    assert everything["total"] == 5
    assert everything["attention_total"] == 3
    assert {i["id"]: i["attention_reasons"] for i in everything["items"]}[str(taken.id)] == ["takeover"]


async def test_a_quiet_chat_with_no_timer_left_counts_as_silent(desk: _Desk) -> None:
    quiet = await desk.chat(created_at=_LONG_AGO, updated_at=_LONG_AGO)
    await desk.chat(created_at=_LONG_AGO)  # released to the agent just now
    await desk.chat(updated_at=_LONG_AGO, next_voice_at=datetime.now(UTC))
    await desk.chat(updated_at=_LONG_AGO, final_action="reattempt")
    await desk.chat(updated_at=_LONG_AGO, is_eval=True, channel="eval")
    await desk.chat(updated_at=_LONG_AGO, state="OPTED_OUT", opted_out=True)

    assert await desk.reasons() == {str(quiet.id): ["silent"]}


async def test_unknown_write_is_listed_until_settled_and_stays_in_its_tenant(desk: _Desk) -> None:
    now = datetime.now(UTC)
    conv = await desk.chat(state="RESOLVED")
    await desk.chat(key="two", awb=conv.awb, state="RESOLVED")
    stopped = await desk.chat(state="OPTED_OUT", opted_out=True)
    await desk.ledger(conv, "reattempt", "UNKNOWN_TIMEOUT", now - timedelta(minutes=5))
    await desk.ledger(stopped, "opt_out", "UNKNOWN_TIMEOUT", now - timedelta(minutes=5))

    assert await desk.reasons() == {
        str(conv.id): ["write_unknown"],
        str(stopped.id): ["write_unknown"],
    }

    await desk.ledger(conv, "reattempt", "SUCCEEDED", now)
    assert await desk.reasons() == {str(stopped.id): ["write_unknown"]}


async def test_a_rejected_change_drops_off_after_stop(desk: _Desk) -> None:
    """The desk can't take over an opted-out chat, so it could never clear the row."""
    await desk.chat(
        state="OPTED_OUT",
        opted_out=True,
        pending_action={"action": "ops_reconcile", "status": "failed_permanent"},
    )
    assert await desk.reasons() == {}


@pytest.mark.parametrize("handled_by", ["human_release", "outcome_confirmed", "ops_write_reconciled"])
async def test_a_flagged_event_clears_once_the_desk_has_dealt_with_it(
    desk: _Desk, handled_by: str
) -> None:
    failed = await desk.chat()
    await desk.event(failed, "needs_attention", kind="llm_failure")
    returned = await desk.chat(state="RTO_CONFIRMED", final_action="rto", resolved_at=_LONG_AGO)
    await desk.event(returned, "guard_triggered", kind="change_after_return")
    booked = await desk.chat()
    await desk.event(booked, "needs_attention", kind="llm_failure")
    booked.state, booked.resolved_at = "RESOLVED", datetime.now(UTC)
    other_guard = await desk.chat()
    await desk.event(other_guard, "guard_triggered", kind="abuse")

    assert await desk.reasons() == {str(failed.id): ["flagged"], str(returned.id): ["flagged"]}

    await desk.event(failed, handled_by)
    await desk.event(returned, handled_by)
    assert await desk.reasons() == {}

    await desk.event(failed, "needs_attention", kind="llm_failure")
    assert await desk.reasons() == {str(failed.id): ["flagged"]}


async def test_a_flag_clears_when_the_customer_books_without_help(desk: _Desk) -> None:
    conv = await desk.chat(state="RESOLVED", final_action="reattempt", resolved_at=_LONG_AGO)
    await desk.event(conv, "needs_attention", kind="llm_failure")
    await desk.event(conv, "tms_write_succeeded", action="opt_out")
    assert await desk.reasons() == {str(conv.id): ["flagged"]}
    await desk.event(conv, "tms_write_succeeded", action="reattempt")
    assert await desk.reasons() == {}


async def test_pages_never_repeat_or_drop_rows_with_the_same_timestamp(desk: _Desk) -> None:
    for _ in range(7):
        await desk.chat(state="HUMAN_TAKEOVER", created_at=_LONG_AGO, updated_at=_LONG_AGO)
    everything = [i["id"] for i in (await desk.fetch(attention=True))["items"]]
    assert everything == sorted(everything, reverse=True)
    paged: list[str] = []
    for offset in (0, 3, 6):
        body = await desk.fetch(attention=True, limit=3, offset=offset)
        assert body["total"] == 7
        paged += [i["id"] for i in body["items"]]
    assert paged == everything
