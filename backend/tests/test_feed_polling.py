"""Rate-budget and controlled-ingest tests for NDR polling (tasks 1.7 and 1.8)."""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import time
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.crypto import hash_tms_key
from app.models.schema import Conversation, ConversationState
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient, TmsContractError
from app.tms.feed import NdrFeedPoller, build_feed_poller
from app.tms.rate_limiter import PostgresRateLimiter
from app.worker import poll_once
from tests.fake_tms import FakeTmsServer
from tests.test_worker import (
    _cleanup_tenant,
    _make_committed_session_factory,
    _make_settings,
)

_BASE = "http://fake-tms.test"
_START = datetime(2026, 12, 25, 6, 0, tzinfo=UTC)


@dataclass
class Rig:
    factory: async_sessionmaker[AsyncSession]
    fake: FakeTmsServer
    key: str
    client: TmsClient

    @property
    def tenant(self) -> str:
        return hash_tms_key(self.key)

    def seed(self, idx: int, **overrides: Any) -> str:
        """Seed one open NDR; a higher ``idx`` means a more recent failed attempt."""
        awb = f"AWB{idx:04d}"
        self.fake.seed_shipment(
            self.key,
            {
                "awb": awb,
                "ndr_id": f"NDR{idx:04d}-{self.key[-6:]}",
                "brand_name": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "customer_phone": f"98{idx:08d}",
                "attempted_at": (_START + timedelta(minutes=idx)).isoformat(),
                **overrides,
            },
        )
        return awb

    def pages_requested(self) -> int:
        return sum(1 for r in self.fake.get_request_log(self.key) if r["path"] == "/v1/ndr")

    async def conversations(self) -> list[Conversation]:
        async with self.factory() as session:
            return list(
                (
                    await session.execute(
                        select(Conversation).where(Conversation.tms_key_hash == self.tenant)
                    )
                ).scalars()
            )


@pytest_asyncio.fixture
async def rig() -> AsyncGenerator[Rig, None]:
    engine, factory = _make_committed_session_factory()
    key = f"dlv_feed_{uuid4().hex[:10]}"
    fake = FakeTmsServer(rpm_limit=100_000)
    fake.register_tenant(key)
    async with httpx.AsyncClient(transport=fake.transport(), base_url=_BASE) as http_client:
        client = TmsClient(
            _BASE,
            key,
            PostgresRateLimiter(factory, rpm=60_000, burst=1000.0),
            http_client=http_client,
            max_retries=0,
        )
        try:
            yield Rig(factory, fake, key, client)
        finally:
            await _cleanup_tenant(factory, hash_tms_key(key))
            await engine.dispose()


async def _none_known(_events: list[Any]) -> set[str]:
    return set()


def _poller(rig: Rig, *, pages: int = 4, sweep_every: float = 1800.0, clock: Any = None):
    return NdrFeedPoller(
        rig.client,
        pages_per_cycle=pages,
        min_gap_seconds=0.0,
        full_sweep_seconds=sweep_every,
        clock=clock or time.monotonic,
    )


async def _drain(poller: NdrFeedPoller, cycles: int) -> None:
    for _ in range(cycles):
        await poller.read_cycle(_none_known)


async def test_cycle_is_bounded_and_full_sweep_still_covers_every_page(rig: Rig) -> None:
    for idx in range(520):  # 11 pages
        rig.seed(idx)
    poller = _poller(rig)
    await poller.read_cycle(_none_known)
    assert rig.pages_requested() == 4
    assert "NDR0519" in {k[:7] for k in poller.held}, "the tail is read first"
    await _drain(poller, 5)
    assert len(poller.held) == 520


async def test_new_ndr_is_seen_next_cycle_for_one_request(rig: Rig) -> None:
    for idx in range(120):
        rig.seed(idx)
    poller = _poller(rig)
    await _drain(poller, 3)
    before = rig.pages_requested()
    rig.seed(120)
    await poller.read_cycle(_none_known)
    assert any(e.awb == "AWB0120" for e in poller.held.values())
    # The tail page, plus one page back to prove nothing older was missed.
    assert rig.pages_requested() - before == 2
    await poller.read_cycle(_none_known)
    assert rig.pages_requested() - before == 3


async def test_tail_is_found_after_feed_grows_or_shrinks(rig: Rig) -> None:
    for idx in range(120):
        rig.seed(idx)
    poller = _poller(rig)
    await _drain(poller, 3)

    for idx in range(120, 170):  # spills onto a fourth page
        rig.seed(idx)
    await poller.read_cycle(_none_known)
    assert {f"AWB{i:04d}" for i in range(120, 170)} <= {e.awb for e in poller.held.values()}

    for idx in range(110):  # back down to two pages
        rig.seed(idx, status="closed")
    rig.seed(500)
    await poller.read_cycle(_none_known)
    assert "AWB0500" in {e.awb for e in poller.held.values()}


async def test_ndrs_closing_during_a_sweep_do_not_hide_open_ones(rig: Rig) -> None:
    for idx in range(300):
        rig.seed(idx)
    poller = _poller(rig, pages=2)
    await _drain(poller, 2)
    for idx in range(30):  # every later row moves up by 30 places
        rig.seed(idx, status="closed")
    await _drain(poller, 8)
    assert {f"AWB{i:04d}" for i in range(30, 300)} <= {e.awb for e in poller.held.values()}


async def test_sweep_drops_held_ndrs_that_closed_meanwhile(rig: Rig) -> None:
    now = [0.0]
    for idx in range(120):
        rig.seed(idx)
    poller = _poller(rig, clock=lambda: now[0])
    await _drain(poller, 3)
    assert len(poller.held) == 120
    rig.seed(5, status="closed")
    now[0] = 1801.0
    await _drain(poller, 3)
    assert "AWB0005" not in {e.awb for e in poller.held.values()}
    assert len(poller.held) == 119


async def test_one_malformed_row_does_not_block_the_page(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    rig.seed(1)
    rig.seed(2, reason_code=None, customer_name="Secret Person")
    with caplog.at_level(logging.WARNING):
        page = await rig.client.list_ndr_page(1)
    assert [e.awb for e in page.items] == ["AWB0001"]
    assert "tms_ndr_rows_skipped" in caplog.text
    assert "Secret Person" not in caplog.text


async def test_single_malformed_row_alone_on_the_tail_page_is_skipped(rig: Rig) -> None:
    for idx in range(50):
        rig.seed(idx)
    rig.seed(50, reason_code=None)
    poller = _poller(rig)
    await poller.read_cycle(_none_known)
    assert len(poller.held) == 50


async def test_page_with_only_malformed_rows_is_a_contract_error(rig: Rig) -> None:
    for idx in range(5):
        rig.seed(idx, reason_code=None)
    with pytest.raises(TmsContractError):
        await rig.client.list_ndr_page(1)


async def test_background_pages_are_spaced_and_stop_on_shutdown(rig: Rig) -> None:
    for idx in range(300):
        rig.seed(idx)
    waits: list[float] = []

    async def wait(seconds: float) -> bool:
        waits.append(seconds)
        return len(waits) >= 2  # shutdown during the second pause

    poller = NdrFeedPoller(
        rig.client,
        pages_per_cycle=4,
        min_gap_seconds=6.0,
        full_sweep_seconds=1800,
        wait=wait,
    )
    await poller.read_cycle(_none_known)
    assert rig.pages_requested() == 2
    assert all(5.0 < w <= 6.0 for w in waits)


def test_default_budget_uses_at_most_a_third_of_the_rate_limit() -> None:
    settings = _make_settings(POLL_INTERVAL_SECONDS=30, TMS_RATE_LIMIT_RPM=28)
    poller = build_feed_poller(object(), settings)  # type: ignore[arg-type]
    assert poller.min_gap_seconds >= 3 * 60 / 28
    assert poller.pages_per_cycle == 4


async def test_customer_write_during_a_sweep_waits_only_a_few_seconds(rig: Rig) -> None:
    """Real clock, 20x faster: one token takes 0.107 s here and 2.14 s in production."""
    speed = 20
    rpm = 28 * speed
    for idx in range(3000):  # long enough that an unpaced sweep would not finish early
        rig.seed(idx)
    async with httpx.AsyncClient(transport=rig.fake.transport(), base_url=_BASE) as http_client:
        limiter = PostgresRateLimiter(rig.factory, rpm=rpm)
        worker_client = TmsClient(_BASE, rig.key, limiter, http_client=http_client)
        api_client = TmsClient(_BASE, rig.key, limiter, http_client=http_client)
        settings = _make_settings(POLL_INTERVAL_SECONDS=3, TMS_RATE_LIMIT_RPM=rpm)
        poller = build_feed_poller(worker_client, settings)
        sweep = asyncio.create_task(poller.read_cycle(_none_known))
        slowest = 0.0
        try:
            for n in range(6):
                await asyncio.sleep(0.25)
                started = time.monotonic()
                await api_client.write(
                    "/v1/shipments/AWB0001/reattempt",
                    {"date": "2026-12-26", "slot": "morning", "note": ""},
                    f"k{n}",
                )
                slowest = max(slowest, time.monotonic() - started)
            assert not sweep.done(), "the sweep must still be running"
        finally:
            sweep.cancel()
            await asyncio.gather(sweep, return_exceptions=True)
    assert slowest * speed < 6.0


async def test_new_conversations_are_capped_per_cycle_newest_first(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    order = [3, 7, 1, 9, 5, 2, 8, 0, 6, 4]  # the live feed is not sorted by time
    for idx in order:
        rig.seed(idx)
    orchestrator = Orchestrator(
        _make_settings(MAX_NEW_CONVERSATIONS_PER_CYCLE=3, MAX_OPEN_CONVERSATIONS=100)
    )
    poller = _poller(rig)
    with caplog.at_level(logging.INFO):
        assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 3
    assert {c.awb for c in await rig.conversations()} == {"AWB0009", "AWB0008", "AWB0007"}
    assert "held_back=7" in caplog.text

    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 3
    assert {c.awb for c in await rig.conversations()} >= {"AWB0006", "AWB0005", "AWB0004"}


async def test_total_open_cap_frees_up_when_conversations_finish(rig: Rig) -> None:
    for idx in range(6):
        rig.seed(idx)
    orchestrator = Orchestrator(
        _make_settings(MAX_NEW_CONVERSATIONS_PER_CYCLE=10, MAX_OPEN_CONVERSATIONS=2)
    )
    poller = _poller(rig)
    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 2
    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 0

    # A silent customer handed to voice must not occupy a slot for ever.
    first = (await rig.conversations())[0]
    async with rig.factory() as session:
        await session.execute(
            update(Conversation)
            .where(Conversation.id == first.id)
            .values(state=ConversationState.VOICE_ESCALATED.value)
        )
        await session.commit()
    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 1


async def test_abandoned_chat_does_not_hold_a_slot_for_ever(rig: Rig) -> None:
    """A reply after the only reminder clears both timers, so nothing would escalate it."""
    for idx in range(3):
        rig.seed(idx)
    orchestrator = Orchestrator(
        _make_settings(MAX_NEW_CONVERSATIONS_PER_CYCLE=10, MAX_OPEN_CONVERSATIONS=1)
    )
    poller = _poller(rig)
    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 1

    async def quiet_since(age: timedelta) -> None:
        then = datetime.now(UTC) - age
        async with rig.factory() as session:
            await session.execute(
                update(Conversation)
                .where(Conversation.tms_key_hash == rig.tenant)
                .values(
                    reminder_count=1,
                    next_reminder_at=None,
                    next_voice_at=None,
                    last_agent_at=then,
                    last_customer_at=then,
                    created_at=then,
                )
            )
            await session.commit()

    await quiet_since(timedelta(minutes=80))  # still inside the 30 + 60 minute window
    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 0
    await quiet_since(timedelta(minutes=100))
    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 1


async def test_failing_shipment_does_not_use_up_every_cycle(rig: Rig) -> None:
    for idx in range(3):
        rig.seed(idx)
    orchestrator = Orchestrator(
        _make_settings(MAX_NEW_CONVERSATIONS_PER_CYCLE=1, MAX_OPEN_CONVERSATIONS=100)
    )
    original = orchestrator.start_conversation

    async def flaky(session: AsyncSession, shipment: Any, **kwargs: Any) -> Any:
        if shipment.awb == "AWB0002":
            raise RuntimeError("boom")
        return await original(session, shipment, **kwargs)

    orchestrator.start_conversation = flaky  # type: ignore[method-assign]
    poller = _poller(rig)
    opened = [await poll_once(rig.factory, rig.client, orchestrator, poller) for _ in range(5)]
    assert sum(opened) == 2


async def test_held_ndrs_still_open_when_the_feed_is_down(rig: Rig) -> None:
    for idx in range(3):
        rig.seed(idx)
    orchestrator = Orchestrator(
        _make_settings(MAX_NEW_CONVERSATIONS_PER_CYCLE=1, MAX_OPEN_CONVERSATIONS=100)
    )
    poller = _poller(rig)
    await poll_once(rig.factory, rig.client, orchestrator, poller)
    rig.fake.fail_next_5xx(1)
    assert await poll_once(rig.factory, rig.client, orchestrator, poller) == 1
