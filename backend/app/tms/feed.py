"""Incremental reader for the open-NDR feed that leaves rate budget for customers.

The TMS allows about 30 requests a minute per key, shared with customer write-backs, and
a full read of the feed is about 41 pages. New NDRs are always appended to the LAST page,
so each cycle reads the tail first and spends what is left of its small page budget on a
slow full sweep.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
import logging
import math
import time

from app.core.config import Settings
from app.tms.client import TmsClient
from app.tms.schemas import TmsNdrEvent

logger = logging.getLogger(__name__)

_PER_PAGE = 50
# One background page per three request slots: at most a third of the shared limit.
_SLOTS_PER_PAGE = 3
_MAX_FAILURES = 3
_OLDEST = datetime.min.replace(tzinfo=UTC)

KnownIdsLookup = Callable[[list[TmsNdrEvent]], Awaitable[set[str]]]


async def _sleep_without_shutdown(seconds: float) -> bool:
    await asyncio.sleep(seconds)
    return False


def _attempted_at(event: TmsNdrEvent) -> datetime:
    if event.attempted_at is None:
        return _OLDEST
    if event.attempted_at.tzinfo is None:
        return event.attempted_at.replace(tzinfo=UTC)
    return event.attempted_at


class NdrFeedPoller:
    """Remembers feed position between cycles and holds NDRs not yet opened.

    The sweep runs from the last page down to the first. Closing NDRs move later rows
    towards page 1, which is where the sweep is heading, so none can slip past it.
    """

    def __init__(
        self,
        client: TmsClient,
        *,
        pages_per_cycle: int,
        min_gap_seconds: float,
        full_sweep_seconds: float,
        clock: Callable[[], float] = time.monotonic,
        wait: Callable[[float], Awaitable[bool]] | None = None,
    ) -> None:
        self._client = client
        self.pages_per_cycle = max(2, pages_per_cycle)
        self.min_gap_seconds = min_gap_seconds
        self._full_sweep_seconds = full_sweep_seconds
        self._clock = clock
        # Pauses for N seconds; returns True when the worker is shutting down.
        self._wait = wait or _sleep_without_shutdown

        self.held: dict[str, TmsNdrEvent] = {}
        self._failures: dict[str, int] = {}
        self._last_page = 1
        self._last_request_at: float | None = None
        self._next_sweep_at = clock()
        self._sweep_started_at = 0.0
        self._sweep_page: int | None = None
        self._sweep_seen: set[str] = set()

    def newest_first(self) -> list[TmsNdrEvent]:
        """Held NDRs, latest failed attempt first, leaving out ones that keep failing."""
        ready = [
            event
            for ndr_id, event in self.held.items()
            if self._failures.get(ndr_id, 0) < _MAX_FAILURES
        ]
        return sorted(ready, key=_attempted_at, reverse=True)

    def release(self, ndr_id: str) -> None:
        """Forget an NDR that now has a shipment row."""
        self.held.pop(ndr_id, None)
        self._failures.pop(ndr_id, None)

    def record_failure(self, ndr_id: str) -> None:
        """Count a failed open; after a few, the NDR waits for the next full sweep."""
        self._failures[ndr_id] = self._failures.get(ndr_id, 0) + 1

    async def read_cycle(self, known_ids: KnownIdsLookup) -> int:
        """Read at most ``pages_per_cycle`` pages into ``held``; return pages read."""
        visited: set[int] = set()
        if self._sweep_page is None and self._clock() >= self._next_sweep_at:
            self._sweep_started_at = self._clock()
            self._sweep_seen = set()
            self._failures.clear()
            sweep_due = True
        else:
            sweep_due = self._sweep_page is not None

        # 1. Find the tail, which moves as NDRs are created and closed.
        page = self._last_page
        fresh = await self._read_page(page, visited, known_ids)
        while (
            fresh is not None
            and self._last_page not in visited
            and len(visited) < self.pages_per_cycle
        ):
            page = self._last_page
            fresh = await self._read_page(page, visited, known_ids)

        # 2. Walk back until a page holds nothing new, keeping one page for the sweep.
        tail_budget = self.pages_per_cycle - (1 if sweep_due else 0)
        while fresh and page > 1 and page - 1 not in visited:
            if len(visited) >= tail_budget:
                self._next_sweep_at = self._clock()  # A burst: let a sweep find the rest.
                break
            page -= 1
            fresh = await self._read_page(page, visited, known_ids)

        if fresh is not None and sweep_due:
            await self._advance_sweep(visited, known_ids)
        return len(visited)

    async def _advance_sweep(self, visited: set[int], known_ids: KnownIdsLookup) -> None:
        if self._sweep_page is None:
            self._sweep_page = self._last_page
        while self._sweep_page >= 1:
            self._sweep_page = min(self._sweep_page, self._last_page)
            if self._sweep_page not in visited:
                if len(visited) >= self.pages_per_cycle:
                    return
                if await self._read_page(self._sweep_page, visited, known_ids) is None:
                    return
            self._sweep_page -= 1

        # Whatever a complete sweep did not see is no longer open on the TMS.
        closed = [ndr_id for ndr_id in self.held if ndr_id not in self._sweep_seen]
        for ndr_id in closed:
            self.release(ndr_id)
        self._sweep_page = None
        self._next_sweep_at = self._sweep_started_at + self._full_sweep_seconds
        logger.info(
            "ndr_feed_sweep_completed seen_count=%d held_count=%d dropped_closed=%d",
            len(self._sweep_seen),
            len(self.held),
            len(closed),
        )

    async def _read_page(
        self, page: int, visited: set[int], known_ids: KnownIdsLookup
    ) -> int | None:
        """Read one page and return how many NDRs were new, or None on shutdown."""
        if self._last_request_at is not None:
            pause = self._last_request_at + self.min_gap_seconds - self._clock()
            if pause > 0 and await self._wait(pause):
                return None
        self._last_request_at = self._clock()
        result = await self._client.list_ndr_page(page, per_page=_PER_PAGE)
        visited.add(page)
        if result.total is not None:
            self._last_page = max(1, math.ceil(result.total / max(1, result.per_page)))
        else:
            self._last_page = result.next_page or page

        unseen: list[TmsNdrEvent] = []
        for event in result.items:
            self._sweep_seen.add(event.ndr_id)
            if event.ndr_id in self.held:
                self.held[event.ndr_id] = event
            else:
                unseen.append(event)
        known = await known_ids(unseen) if unseen else set()
        new = [event for event in unseen if event.ndr_id not in known]
        self.held.update((event.ndr_id, event) for event in new)
        return len(new)


def build_feed_poller(
    client: TmsClient,
    settings: Settings,
    *,
    wait: Callable[[float], Awaitable[bool]] | None = None,
) -> NdrFeedPoller:
    """Size the page budget from the configured rate limit and poll interval."""
    gap = _SLOTS_PER_PAGE * 60.0 / max(1, settings.TMS_RATE_LIMIT_RPM)
    return NdrFeedPoller(
        client,
        pages_per_cycle=int(settings.POLL_INTERVAL_SECONDS // gap),
        min_gap_seconds=gap,
        full_sweep_seconds=settings.POLL_FULL_SWEEP_SECONDS,
        wait=wait,
    )
