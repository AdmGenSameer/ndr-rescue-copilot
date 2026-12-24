"""Tests for Postgres-backed TMS rate limiter, TMS schemas, and fake flaky TMS."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.models.schema import RateLimitBucket
from app.tms.rate_limiter import PostgresRateLimiter, parse_retry_after
from app.tms.schemas import (
    TmsNdrEvent,
    TmsNdrPage,
    TmsPincodeResult,
    TmsShipment,
    TmsWriteResult,
)
from tests.fake_tms import FakeTmsServer


def _make_committed_session_factory():
    """Create a NullPool engine/factory for multi-session row-lock concurrency tests."""
    settings = get_settings()
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False)
    return engine, factory


async def _cleanup_buckets(factory: async_sessionmaker, keys: list[str]) -> None:
    async with factory() as session:
        await session.execute(
            delete(RateLimitBucket).where(RateLimitBucket.tms_key_hash.in_(keys))
        )
        await session.commit()


async def test_acquire_consumes_tokens_and_respects_backoff() -> None:
    """Two limiter instances sharing Postgres honor token exhaustion and shared backoff."""
    engine, factory = _make_committed_session_factory()
    tenant_a = f"rl_a_{uuid4().hex[:10]}"
    tenant_b = f"rl_b_{uuid4().hex[:10]}"

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    sleeps: list[float] = []

    def clock() -> datetime:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now = now + timedelta(seconds=seconds)

    limiter_1 = PostgresRateLimiter(factory, rpm=60, burst=2, clock=clock, sleep=fake_sleep)
    limiter_2 = PostgresRateLimiter(factory, rpm=60, burst=2, clock=clock, sleep=fake_sleep)

    try:
        # Consume burst=2 tokens across two separate limiter instances.
        await limiter_1.acquire(tenant_a)
        await limiter_2.acquire(tenant_a)
        assert sleeps == []

        # Third call must wait ~1.0s (60 rpm = 1 token/sec) before refilling.
        await limiter_1.acquire(tenant_a)
        assert len(sleeps) == 1
        assert sleeps[0] == pytest.approx(1.0, abs=1e-3)

        # Setting a 5s backoff on limiter_1 pauses limiter_2 on tenant_a...
        await limiter_1.set_backoff(tenant_a, 5.0)
        # Shorter backoff must NOT overwrite the longer 5s backoff.
        await limiter_2.set_backoff(tenant_a, 2.0)

        sleeps.clear()
        await limiter_2.acquire(tenant_a)
        assert len(sleeps) == 1
        assert sleeps[0] == pytest.approx(5.0, abs=1e-3)

        # ...while tenant_b remains completely isolated and unblocked.
        sleeps.clear()
        await limiter_2.acquire(tenant_b)
        assert sleeps == []
    finally:
        await _cleanup_buckets(factory, [tenant_a, tenant_b])
        await engine.dispose()


async def test_concurrent_acquires_do_not_double_spend_tokens() -> None:
    """Concurrent acquires serialize via SELECT ... FOR UPDATE without double-spending."""
    engine, factory = _make_committed_session_factory()
    tenant = f"rl_conc_{uuid4().hex[:8]}"

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    sleeps: list[float] = []

    def clock() -> datetime:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now = now + timedelta(seconds=seconds)

    limiter = PostgresRateLimiter(factory, rpm=60, burst=2, clock=clock, sleep=fake_sleep)

    try:
        # Four concurrent calls with burst=2 must sleep for the extra 2 tokens.
        await asyncio.gather(*(limiter.acquire(tenant) for _ in range(4)))
        assert len(sleeps) >= 2
        assert sum(sleeps) == pytest.approx(2.0, abs=0.05)
    finally:
        await _cleanup_buckets(factory, [tenant])
        await engine.dispose()


async def test_default_burst_prevents_exceeding_sliding_window_rpm() -> None:
    """Default burst=1.0 paces requests so <=28 occur in any 60-second sliding window."""
    engine, factory = _make_committed_session_factory()
    tenant = f"rl_win_{uuid4().hex[:8]}"

    start = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    now = start
    timestamps: list[float] = []

    def clock() -> datetime:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        now = now + timedelta(seconds=seconds)

    limiter = PostgresRateLimiter(factory, rpm=28, clock=clock, sleep=fake_sleep)

    try:
        for _ in range(30):
            await limiter.acquire(tenant)
            timestamps.append((now - start).total_seconds())

        assert limiter.capacity == 1.0
        # 30 paced requests at 28 rpm span 29 * (60/28) ≈ 62.14 seconds.
        assert timestamps[-1] >= 60.0
        for idx, ts in enumerate(timestamps):
            window_count = sum(1 for earlier in timestamps[: idx + 1] if ts - earlier < 60.0)
            assert window_count <= 28
    finally:
        await _cleanup_buckets(factory, [tenant])
        await engine.dispose()


def test_parse_retry_after_handles_seconds_and_http_date() -> None:
    """Retry-After supports numeric seconds, HTTP-date, and rejects invalid values."""
    assert parse_retry_after(None) is None
    assert parse_retry_after("") is None
    assert parse_retry_after("12") == 12.0
    assert parse_retry_after("2.5") == 2.5
    assert parse_retry_after("-3") is None
    assert parse_retry_after("nan") is None
    assert parse_retry_after("inf") is None

    future = datetime.now(UTC) + timedelta(seconds=30)
    http_date = future.strftime("%a, %d %b %Y %H:%M:%S GMT")
    parsed = parse_retry_after(http_date)
    assert parsed is not None
    assert 25.0 <= parsed <= 31.0


async def test_fake_tms_dedupes_idempotency_key_and_simulates_lost_response() -> None:
    """First write mutates state then raises timeout; retry with same key returns 200 with 1 timeline entry."""
    fake = FakeTmsServer(rpm_limit=30)
    api_key = "tenant-key-alpha"
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": "AWB-1001",
            "ndr_id": "NDR-1001",
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": "999.00",
            "city": "Pune",
            "pincode": "411021",
            "status": "open",
        },
    )

    headers = {"Authorization": f"Bearer {api_key}", "Idempotency-Key": "idem-key-1"}
    payload = {"date": "2026-12-26", "slot": "morning", "note": "customer requested"}

    fake.lose_next_write_response(1, mode="timeout")

    async with httpx.AsyncClient(
        transport=fake.transport(), base_url="http://fake-tms.test"
    ) as client:
        with pytest.raises(httpx.ReadTimeout):
            await client.post("/v1/shipments/AWB-1001/reattempt", json=payload, headers=headers)

        # Retry with the exact same Idempotency-Key succeeds with 1 timeline entry.
        retry_resp = await client.post(
            "/v1/shipments/AWB-1001/reattempt", json=payload, headers=headers
        )
        assert retry_resp.status_code == 200
        assert retry_resp.headers.get("X-Idempotency-Replayed") == "true"

        shipment_resp = await client.get(
            "/v1/shipments/AWB-1001", headers={"Authorization": f"Bearer {api_key}"}
        )
        assert shipment_resp.status_code == 200
        shipment = TmsShipment.model_validate(shipment_resp.json())
        reattempt_events = [e for e in shipment.timeline if e.get("action") == "reattempt"]
        assert len(reattempt_events) == 1

        # Without Idempotency-Key, a second write duplicates the timeline entry (real TMS behavior).
        dup_resp = await client.post(
            "/v1/shipments/AWB-1001/reattempt",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}"},
        )
        assert dup_resp.status_code == 200
        shipment_after = TmsShipment.model_validate(
            (
                await client.get(
                    "/v1/shipments/AWB-1001", headers={"Authorization": f"Bearer {api_key}"}
                )
            ).json()
        )
        reattempt_events_after = [
            e for e in shipment_after.timeline if e.get("action") == "reattempt"
        ]
        assert len(reattempt_events_after) == 2


async def test_fake_tms_lost_response_504_mode_via_asgi_transport() -> None:
    """Direct ASGITransport sees 504 on lost write while state is already persisted."""
    fake = FakeTmsServer(rpm_limit=30)
    api_key = "tenant-504"
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": "AWB-504",
            "ndr_id": "NDR-504",
            "brand_name": "Snitch",
            "reason_code": "ADDRESS_ISSUE",
            "status": "open",
        },
    )
    fake.lose_next_write_response(1, mode="504")

    headers = {"Authorization": f"Bearer {api_key}", "Idempotency-Key": "idem-504"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=fake.app), base_url="http://fake-tms.test"
    ) as client:
        resp1 = await client.post(
            "/v1/shipments/AWB-504/address",
            json={"line1": "12 MG Road", "landmark": "Metro", "city": "Pune", "pincode": "411021"},
            headers=headers,
        )
        assert resp1.status_code == 504

        resp2 = await client.post(
            "/v1/shipments/AWB-504/address",
            json={"line1": "12 MG Road", "landmark": "Metro", "city": "Pune", "pincode": "411021"},
            headers=headers,
        )
        assert resp2.status_code == 200
        assert len(fake.get_timeline(api_key, "AWB-504")) == 1


async def test_fake_tms_tenant_isolation_pagination_rate_limit_and_5xx() -> None:
    """Verify pagination, ?awb=, tenant isolation, 5xx injection, 429 Retry-After, and endpoints."""
    current_time = 100.0
    fake = FakeTmsServer(rpm_limit=3, clock=lambda: current_time)
    key_a = "key-tenant-a"
    key_b = "key-tenant-b"
    fake.register_tenant(key_a)
    fake.register_tenant(key_b)

    for idx in range(3):
        fake.seed_shipment(
            key_a,
            {
                "awb": f"AWB-A-{idx}",
                "ndr_id": f"NDR-A-{idx}",
                "brand_name": "Plum",
                "reason_code": "COD_NOT_READY",
                "status": "open",
            },
        )
    fake.seed_shipment(
        key_b,
        {
            "awb": "AWB-A-0",
            "ndr_id": "NDR-B-0",
            "brand_name": "Wakefit",
            "reason_code": "CUSTOMER_REFUSED",
            "status": "open",
        },
    )
    fake.seed_pincode("999999", serviceable=False, city="Remote", state="NA")

    async with httpx.AsyncClient(
        transport=fake.transport(), base_url="http://fake-tms.test"
    ) as client:
        # Tenant A pagination page 1 & page 2.
        page1 = TmsNdrPage.model_validate(
            (
                await client.get(
                    "/v1/ndr?status=open&page=1&per_page=2",
                    headers={"Authorization": f"Bearer {key_a}"},
                )
            ).json()
        )
        assert len(page1.items) == 2
        assert page1.next_page == 2

        page2 = TmsNdrPage.model_validate(
            (
                await client.get(
                    "/v1/ndr?status=open&page=2&per_page=2",
                    headers={"Authorization": f"Bearer {key_a}"},
                )
            ).json()
        )
        assert len(page2.items) == 1
        assert page2.next_page is None

        # Third request for key_a succeeds; fourth hits 429 with Retry-After.
        by_awb = await client.get(
            "/v1/ndr?awb=AWB-A-0", headers={"Authorization": f"Bearer {key_a}"}
        )
        assert by_awb.status_code == 200
        assert by_awb.json()["items"][0]["brand_name"] == "Plum"

        limited = await client.get(
            "/v1/ndr?status=open", headers={"Authorization": f"Bearer {key_a}"}
        )
        assert limited.status_code == 429
        assert float(limited.headers["Retry-After"]) >= 1.0

        # Tenant B is NOT rate-limited and sees its own shipment for the same AWB.
        b_ship = await client.get(
            "/v1/shipments/AWB-A-0", headers={"Authorization": f"Bearer {key_b}"}
        )
        assert b_ship.status_code == 200
        assert b_ship.json()["brand_name"] == "Wakefit"

        # Pincode check on key_b (serviceable vs unserviceable).
        good_pin = TmsPincodeResult.model_validate(
            (
                await client.get(
                    "/v1/pincodes/411021", headers={"Authorization": f"Bearer {key_b}"}
                )
            ).json()
        )
        assert good_pin.serviceable is True

        bad_pin = TmsPincodeResult.model_validate(
            (
                await client.get(
                    "/v1/pincodes/999999", headers={"Authorization": f"Bearer {key_b}"}
                )
            ).json()
        )
        assert bad_pin.serviceable is False

        # Advance clock past the 60s window and test 5xx injection + sandbox/ndr + writes.
        current_time += 61.0
        fake.fail_next_5xx(1, status_code=503)
        err = await client.get(
            "/v1/shipments/AWB-A-0", headers={"Authorization": f"Bearer {key_a}"}
        )
        assert err.status_code == 503

        # Payment mode, RTO, opt-out, webhook, sandbox NDR.
        wh = await client.post(
            "/v1/webhooks",
            json={"url": "https://example.com/hook"},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert wh.status_code == 200

        created = await client.post(
            "/v1/sandbox/ndr",
            json={"reason_code": "ADDRESS_ISSUE", "language": "hi", "customer_name": "Test User"},
            headers={"Authorization": f"Bearer {key_a}"},
        )
        assert created.status_code == 200
        created_event = TmsNdrEvent.model_validate(created.json())

        current_time += 61.0
        pm = await client.post(
            f"/v1/shipments/{created_event.awb}/payment-mode",
            json={"mode": "prepaid"},
            headers={"Authorization": f"Bearer {key_a}", "Idempotency-Key": "pm-1"},
        )
        assert pm.status_code == 200
        assert TmsWriteResult.model_validate(pm.json()).ok is True

        rto = await client.post(
            f"/v1/shipments/{created_event.awb}/rto",
            json={"reason": "customer refused"},
            headers={"Authorization": f"Bearer {key_a}", "Idempotency-Key": "rto-1"},
        )
        assert rto.status_code == 200

        opt = await client.post(
            f"/v1/shipments/{created_event.awb}/opt-out",
            json={},
            headers={"Authorization": f"Bearer {key_a}", "Idempotency-Key": "opt-1"},
        )
        assert opt.status_code == 200

        final_state = fake.get_shipment_state(key_a, created_event.awb)
        assert final_state is not None
        assert final_state["payment_mode"] == "prepaid"
        assert final_state["opted_out"] is True
        assert final_state["status"] == "rto"
        assert Decimal(str(final_state["cod_amount"])) >= Decimal("0")
