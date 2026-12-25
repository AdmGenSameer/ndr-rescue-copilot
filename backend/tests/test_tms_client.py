"""TDD tests for resilient TMS client and idempotent write-back executor."""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.crypto import hash_tms_key
from app.models.schema import (
    IdempotencyLedger,
    IdempotencyStatus,
    RateLimitBucket,
    Shipment,
    TimelineEvent,
)
from app.tms.client import TmsClient, TmsPermanentError
from app.tms.rate_limiter import PostgresRateLimiter
from app.tms.writeback import (
    TmsWritePermanentError,
    TmsWriteUnknownOutcomeError,
    compute_idempotency_key,
    execute_idempotent_write,
)
from tests.fake_tms import FakeTmsServer


def _make_committed_session_factory():
    """Create a NullPool engine/factory for PostgresRateLimiter tests."""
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


async def _create_shipment(
    session: AsyncSession,
    *,
    api_key: str,
    awb: str,
    ndr_id: str,
    brand_name: str = "boAt",
) -> Shipment:
    shipment = Shipment(
        tms_key_hash=hash_tms_key(api_key),
        awb=awb,
        ndr_id=ndr_id,
        brand_name=brand_name,
        reason_code="CUSTOMER_NOT_REACHABLE",
        attempt_no=1,
        payment_mode="COD",
        cod_amount=Decimal("999.00"),
        city="Pune",
        pincode="411021",
        tms_status="open",
        source="eval",
    )
    session.add(shipment)
    await session.flush()
    return shipment


def test_compute_idempotency_key_is_canonical_tenant_scoped_and_bounded() -> None:
    """Key is order-independent on payload keys, tenant-scoped, and <= 255 chars."""
    k1 = compute_idempotency_key("tenant_a", "AWB-1", "NDR-1", "reattempt", {"a": 1, "b": 2})
    k2 = compute_idempotency_key("tenant_a", "AWB-1", "NDR-1", "reattempt", {"b": 2, "a": 1})
    k3 = compute_idempotency_key("tenant_b", "AWB-1", "NDR-1", "reattempt", {"a": 1, "b": 2})
    assert k1 == k2
    assert k1 != k3
    assert k1.startswith("tenant_a:")
    assert k3.startswith("tenant_b:")
    assert len(k1) <= 255

    huge = compute_idempotency_key(
        "tenant_a", "A" * 180, "N" * 180, "address_update", {"line1": "12 MG Road"}
    )
    assert len(huge) <= 255
    assert huge.startswith("tenant_a:")


async def test_list_open_ndrs_paginates_all_pages() -> None:
    """list_open_ndrs fetches every page until next_page is None and skips closed NDRs."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_page_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    fake = FakeTmsServer(rpm_limit=30)
    fake.register_tenant(api_key)

    for idx in range(5):
        fake.seed_shipment(
            api_key,
            {
                "awb": f"AWB-P-{idx}",
                "ndr_id": f"NDR-P-{idx}",
                "brand_name": "Plum",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "status": "open",
            },
        )
    fake.seed_shipment(
        api_key,
        {
            "awb": "AWB-CLOSED",
            "ndr_id": "NDR-CLOSED",
            "brand_name": "Plum",
            "reason_code": "ADDRESS_ISSUE",
            "status": "closed",
        },
    )
    fake.seed_pincode("411021", serviceable=True)
    fake.seed_pincode("999999", serviceable=False)

    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)
    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=2,
                base_backoff=0.01,
                jitter=lambda _: 0.0,
            )
            events = await client.list_open_ndrs(per_page=2)
            assert [e.awb for e in events] == [f"AWB-P-{idx}" for idx in range(5)]

            ndr_requests = [
                r for r in fake.get_request_log(api_key) if r["path"] == "/v1/ndr"
            ]
            assert len(ndr_requests) == 3

            found = await client.get_ndr_by_awb("AWB-P-3")
            assert found is not None
            assert found.ndr_id == "NDR-P-3"
            assert await client.get_ndr_by_awb("AWB-DOES-NOT-EXIST") is None

            good_pin = await client.check_pincode("411021")
            bad_pin = await client.check_pincode("999999")
            assert good_pin.serviceable is True
            assert bad_pin.serviceable is False

            wh = await client.register_webhook("https://example.com/tms-hook")
            assert wh == {"url": "https://example.com/tms-hook"}
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


async def test_client_retries_5xx_and_respects_429_retry_after() -> None:
    """Client backs off on 5xx and pushes/honors Retry-After on 429 via shared rate limiter."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_retry_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)

    fake_tms_time = 100.0
    fake = FakeTmsServer(rpm_limit=1, clock=lambda: fake_tms_time)
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": "AWB-R-1",
            "ndr_id": "NDR-R-1",
            "brand_name": "Snitch",
            "reason_code": "COD_NOT_READY",
            "status": "open",
        },
    )

    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)
    rl_sleeps: list[float] = []
    client_sleeps: list[float] = []

    def rl_clock() -> datetime:
        return now

    async def rl_sleep(seconds: float) -> None:
        nonlocal now, fake_tms_time
        rl_sleeps.append(seconds)
        now = now + timedelta(seconds=seconds)
        fake_tms_time += seconds

    async def client_sleep(seconds: float) -> None:
        nonlocal now, fake_tms_time
        client_sleeps.append(seconds)
        now = now + timedelta(seconds=seconds)
        fake_tms_time += seconds

    limiter = PostgresRateLimiter(factory, rpm=120, burst=10, clock=rl_clock, sleep=rl_sleep)

    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=3,
                base_backoff=0.25,
                max_backoff=4.0,
                sleep=client_sleep,
                jitter=lambda _: 0.0,
            )

            # Part 1: 5xx injected twice -> succeeds on 3rd attempt with exponential backoff.
            fake.fail_next_5xx(2, status_code=503)
            # Advance fake_tms window between each request? Use rpm_limit=1 only for Part 2.
            fake.rpm_limit = 10
            shipment = await client.get_shipment("AWB-R-1")
            assert shipment.awb == "AWB-R-1"
            assert client_sleeps == pytest.approx([0.25, 0.5], abs=1e-6)

            # Part 2: 429 with Retry-After -> sets shared backoff_until and sleeps >= Retry-After.
            client_sleeps.clear()
            rl_sleeps.clear()
            fake.rpm_limit = 1
            fake_tms_time += 61.0
            first = await client.get_shipment("AWB-R-1")
            assert first.awb == "AWB-R-1"

            # Next call hits 429 with Retry-After: 60 from FakeTmsServer(rpm_limit=1).
            second = await client.get_shipment("AWB-R-1")
            assert second.awb == "AWB-R-1"
            assert len(rl_sleeps) >= 1
            assert sum(rl_sleeps) >= 59.0
            assert client_sleeps == []
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


async def test_lost_response_retries_same_idempotency_key_no_double_reattempt(
    db_session: AsyncSession,
) -> None:
    """Lost write response retries with identical Idempotency-Key and produces 1 TMS mutation."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_lost_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-LOST-{uuid4().hex[:6].upper()}"
    ndr_id = f"NDR-LOST-{uuid4().hex[:6].upper()}"

    fake = FakeTmsServer(rpm_limit=30)
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": ndr_id,
            "brand_name": "Wakefit",
            "reason_code": "FUTURE_DELIVERY_REQUESTED",
            "status": "open",
        },
    )
    fake.lose_next_write_response(1, mode="timeout")
    shipment = await _create_shipment(db_session, api_key=api_key, awb=awb, ndr_id=ndr_id)
    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)
    payload = {"date": "2026-12-26", "slot": "morning", "note": "reschedule"}

    async def fast_sleep(_: float) -> None:
        return None

    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=3,
                base_backoff=0.01,
                sleep=fast_sleep,
                jitter=lambda _: 0.0,
            )

            result = await execute_idempotent_write(
                session=db_session,
                client=client,
                shipment=shipment,
                conversation_id=None,
                action="reattempt",
                endpoint=f"/v1/shipments/{awb}/reattempt",
                payload=payload,
            )
            assert result.ok is True
            assert result.awb == awb

            post_logs = [
                r
                for r in fake.get_request_log(api_key)
                if r["method"] == "POST" and r["path"] == f"/v1/shipments/{awb}/reattempt"
            ]
            assert len(post_logs) == 2
            assert post_logs[0]["idempotency_key"] == post_logs[1]["idempotency_key"]
            assert len(fake.get_write_events(api_key, awb)) == 1

            expected_key = compute_idempotency_key(tenant_hash, awb, ndr_id, "reattempt", payload)
            ledger = (
                await db_session.execute(
                    select(IdempotencyLedger).where(
                        IdempotencyLedger.idempotency_key == expected_key
                    )
                )
            ).scalar_one()
            assert ledger.status == IdempotencyStatus.SUCCEEDED.value
            assert ledger.attempts == 2

            events = (
                await db_session.execute(
                    select(TimelineEvent)
                    .where(TimelineEvent.shipment_id == shipment.id)
                    .order_by(TimelineEvent.created_at)
                )
            ).scalars().all()
            assert [e.event_type for e in events] == [
                "tms_write_attempted",
                "tms_write_succeeded",
            ]

            # Calling again hits local ledger cache with ZERO additional POSTs.
            cached = await execute_idempotent_write(
                session=db_session,
                client=client,
                shipment=shipment,
                conversation_id=None,
                action="reattempt",
                endpoint=f"/v1/shipments/{awb}/reattempt",
                payload=payload,
            )
            assert cached.ok is True
            assert cached.deduped is True
            assert cached.idempotency_key == expected_key
            post_logs_after = [
                r
                for r in fake.get_request_log(api_key)
                if r["method"] == "POST" and r["path"] == f"/v1/shipments/{awb}/reattempt"
            ]
            assert len(post_logs_after) == 2
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


async def test_exhausted_timeout_reconciles_via_get_shipment(
    db_session: AsyncSession,
) -> None:
    """When retries exhaust after lost response, ledger marks UNKNOWN_TIMEOUT then reconciles."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_recon_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-REC-{uuid4().hex[:6].upper()}"
    ndr_id = f"NDR-REC-{uuid4().hex[:6].upper()}"

    fake = FakeTmsServer(rpm_limit=30)
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": ndr_id,
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "status": "open",
        },
    )
    # Lose BOTH attempts (initial + 1 retry) so client exhausts retries.
    fake.lose_next_write_response(2, mode="timeout")
    shipment = await _create_shipment(db_session, api_key=api_key, awb=awb, ndr_id=ndr_id)
    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)
    payload = {"date": "2026-12-28", "slot": "evening", "note": "after 6pm"}

    async def fast_sleep(_: float) -> None:
        return None

    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=1,
                base_backoff=0.01,
                sleep=fast_sleep,
                jitter=lambda _: 0.0,
            )

            result = await execute_idempotent_write(
                session=db_session,
                client=client,
                shipment=shipment,
                conversation_id=None,
                action="reattempt",
                endpoint=f"/v1/shipments/{awb}/reattempt",
                payload=payload,
            )
            assert result.ok is True
            assert result.awb == awb
            assert result.status == "REATTEMPT_SCHEDULED"
            assert result.deduped is True

            get_logs = [
                r
                for r in fake.get_request_log(api_key)
                if r["method"] == "GET" and r["path"] == f"/v1/shipments/{awb}"
            ]
            assert len(get_logs) == 1
            assert len(fake.get_write_events(api_key, awb)) == 1

            expected_key = compute_idempotency_key(tenant_hash, awb, ndr_id, "reattempt", payload)
            ledger = (
                await db_session.execute(
                    select(IdempotencyLedger).where(
                        IdempotencyLedger.idempotency_key == expected_key
                    )
                )
            ).scalar_one()
            assert ledger.status == IdempotencyStatus.SUCCEEDED.value
            assert ledger.attempts == 2

            events = (
                await db_session.execute(
                    select(TimelineEvent)
                    .where(TimelineEvent.shipment_id == shipment.id)
                    .order_by(TimelineEvent.created_at)
                )
            ).scalars().all()
            assert [e.event_type for e in events] == [
                "tms_write_attempted",
                "tms_write_failed",
                "tms_write_succeeded",
            ]
            assert events[1].payload_masked["status"] == IdempotencyStatus.UNKNOWN_TIMEOUT.value
            assert events[2].payload_masked["reconciled"] is True
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


async def test_exhausted_5xx_unreconciled_stays_unknown_timeout(
    db_session: AsyncSession,
) -> None:
    """When retries exhaust without applying write, ledger stays UNKNOWN_TIMEOUT."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_unk_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-UNK-{uuid4().hex[:6].upper()}"
    ndr_id = f"NDR-UNK-{uuid4().hex[:6].upper()}"

    fake = FakeTmsServer(rpm_limit=30)
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": ndr_id,
            "brand_name": "boAt",
            "reason_code": "COD_NOT_READY",
            "status": "open",
        },
    )
    fake.fail_next_5xx(2, status_code=502)
    shipment = await _create_shipment(db_session, api_key=api_key, awb=awb, ndr_id=ndr_id)
    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)
    payload = {"mode": "prepaid"}

    async def fast_sleep(_: float) -> None:
        return None

    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=1,
                base_backoff=0.01,
                sleep=fast_sleep,
                jitter=lambda _: 0.0,
            )

            with pytest.raises(TmsWriteUnknownOutcomeError):
                await execute_idempotent_write(
                    session=db_session,
                    client=client,
                    shipment=shipment,
                    conversation_id=None,
                    action="prepaid",
                    endpoint=f"/v1/shipments/{awb}/payment-mode",
                    payload=payload,
                )

            expected_key = compute_idempotency_key(tenant_hash, awb, ndr_id, "prepaid", payload)
            ledger = (
                await db_session.execute(
                    select(IdempotencyLedger).where(
                        IdempotencyLedger.idempotency_key == expected_key
                    )
                )
            ).scalar_one()
            assert ledger.status == IdempotencyStatus.UNKNOWN_TIMEOUT.value
            assert ledger.attempts == 2
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


async def test_same_awb_different_tenants_do_not_share_idempotency_cache(
    db_session: AsyncSession,
) -> None:
    """Identical AWB/NDR/payload across two TMS keys never share idempotency cache."""
    engine, factory = _make_committed_session_factory()
    key_a = f"key_ta_{uuid4().hex[:10]}"
    key_b = f"key_tb_{uuid4().hex[:10]}"
    hash_a = hash_tms_key(key_a)
    hash_b = hash_tms_key(key_b)
    shared_awb = f"AWB-SH-{uuid4().hex[:6].upper()}"
    shared_ndr = f"NDR-SH-{uuid4().hex[:6].upper()}"

    fake = FakeTmsServer(rpm_limit=30)
    fake.register_tenant(key_a)
    fake.register_tenant(key_b)
    for k in (key_a, key_b):
        fake.seed_shipment(
            k,
            {
                "awb": shared_awb,
                "ndr_id": shared_ndr,
                "brand_name": "Bewakoof",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "status": "open",
            },
        )

    ship_a = await _create_shipment(db_session, api_key=key_a, awb=shared_awb, ndr_id=shared_ndr)
    ship_b = await _create_shipment(db_session, api_key=key_b, awb=shared_awb, ndr_id=shared_ndr)
    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)
    payload = {"date": "2026-12-26", "slot": "afternoon", "note": ""}

    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client_a = TmsClient(
                base_url="http://fake-tms.test",
                api_key=key_a,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=2,
            )
            client_b = TmsClient(
                base_url="http://fake-tms.test",
                api_key=key_b,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=2,
            )

            res_a = await execute_idempotent_write(
                db_session,
                client_a,
                ship_a,
                None,
                "reattempt",
                f"/v1/shipments/{shared_awb}/reattempt",
                payload,
            )
            res_b = await execute_idempotent_write(
                db_session,
                client_b,
                ship_b,
                None,
                "reattempt",
                f"/v1/shipments/{shared_awb}/reattempt",
                payload,
            )

            assert res_a.ok is True and res_a.deduped is False
            assert res_b.ok is True and res_b.deduped is False
            assert res_a.idempotency_key != res_b.idempotency_key
            assert hash_a in (res_a.idempotency_key or "")
            assert hash_b in (res_b.idempotency_key or "")

            assert len(fake.get_write_events(key_a, shared_awb)) == 1
            assert len(fake.get_write_events(key_b, shared_awb)) == 1

            # Tenant mismatch between client and shipment must be rejected.
            with pytest.raises(ValueError, match="Tenant mismatch"):
                await execute_idempotent_write(
                    db_session,
                    client_a,
                    ship_b,
                    None,
                    "reattempt",
                    f"/v1/shipments/{shared_awb}/reattempt",
                    payload,
                )
    finally:
        await _cleanup_buckets(factory, [hash_a, hash_b])
        await engine.dispose()


async def test_permanent_4xx_does_not_retry_and_address_payload_is_masked(
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """4xx errors fail immediately as FAILED_PERMANENT; raw addresses/PII stay masked."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_sec_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    missing_awb = f"AWB-MISS-{uuid4().hex[:6].upper()}"
    addr_awb = f"AWB-ADDR-{uuid4().hex[:6].upper()}"
    addr_ndr = f"NDR-ADDR-{uuid4().hex[:6].upper()}"

    raw_line1 = "Flat 402 Lotus Towers MG Road"
    raw_landmark = "Opposite Metro Pillar 18"
    raw_phone = "9876543210"
    raw_name = "Priya Secret Sharma"

    fake = FakeTmsServer(rpm_limit=30)
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": addr_awb,
            "ndr_id": addr_ndr,
            "brand_name": "Sugar Cosmetics",
            "reason_code": "ADDRESS_ISSUE",
            "customer_name": raw_name,
            "customer_phone": raw_phone,
            "address_line1": "Old Secret Street 99",
            "status": "open",
        },
    )
    missing_ship = await _create_shipment(
        db_session, api_key=api_key, awb=missing_awb, ndr_id=f"NDR-{uuid4().hex[:6]}"
    )
    addr_ship = await _create_shipment(
        db_session, api_key=api_key, awb=addr_awb, ndr_id=addr_ndr
    )
    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)

    caplog.set_level(logging.DEBUG)
    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=3,
                base_backoff=0.01,
                jitter=lambda _: 0.0,
            )

            # Part 1: 404 is permanent -> 1 attempt only, FAILED_PERMANENT cached.
            with pytest.raises(TmsWritePermanentError) as exc_info:
                await execute_idempotent_write(
                    db_session,
                    client,
                    missing_ship,
                    None,
                    "reattempt",
                    f"/v1/shipments/{missing_awb}/reattempt",
                    {"date": "2026-12-26", "slot": "morning", "note": ""},
                )
            assert exc_info.value.status_code == 404
            miss_posts = [
                r
                for r in fake.get_request_log(api_key)
                if r["path"] == f"/v1/shipments/{missing_awb}/reattempt"
            ]
            assert len(miss_posts) == 1

            # Calling again refuses to re-send.
            with pytest.raises(TmsWritePermanentError):
                await execute_idempotent_write(
                    db_session,
                    client,
                    missing_ship,
                    None,
                    "reattempt",
                    f"/v1/shipments/{missing_awb}/reattempt",
                    {"date": "2026-12-26", "slot": "morning", "note": ""},
                )
            assert len(fake.get_request_log(api_key)) == 1

            # Also verify direct TmsClient raises TmsPermanentError without retry on 400.
            with pytest.raises(TmsPermanentError):
                await client.check_pincode("41102")

            # Part 2: address_update delivers real address to TMS, masks timeline/ledger/logs.
            await client.get_shipment(addr_awb)
            addr_payload = {
                "line1": raw_line1,
                "landmark": raw_landmark,
                "city": "Bengaluru",
                "pincode": "560038",
            }
            res = await execute_idempotent_write(
                db_session,
                client,
                addr_ship,
                None,
                "address_update",
                f"/v1/shipments/{addr_awb}/address",
                addr_payload,
            )
            assert res.ok is True

            # Fake TMS received the real address.
            tms_state = fake.get_shipment_state(api_key, addr_awb)
            assert tms_state is not None
            assert tms_state["address_line1"] == raw_line1
            assert tms_state["landmark"] == raw_landmark
            assert tms_state["pincode"] == "560038"

            # Timeline & ledger never store raw address/landmark, while preserving city & pincode.
            addr_key = compute_idempotency_key(
                tenant_hash, addr_awb, addr_ndr, "address_update", addr_payload
            )
            ledger = (
                await db_session.execute(
                    select(IdempotencyLedger).where(
                        IdempotencyLedger.idempotency_key == addr_key
                    )
                )
            ).scalar_one()
            assert ledger.request_payload["line1"] == "[REDACTED]"
            assert ledger.request_payload["landmark"] == "[REDACTED]"
            assert ledger.request_payload["city"] == "Bengaluru"
            assert ledger.request_payload["pincode"] == "560038"
            assert raw_line1 not in str(ledger.response_body)
            assert raw_landmark not in str(ledger.response_body)

            events = (
                await db_session.execute(
                    select(TimelineEvent).where(TimelineEvent.shipment_id == addr_ship.id)
                )
            ).scalars().all()
            attempted = next(e for e in events if e.event_type == "tms_write_attempted")
            assert attempted.payload_masked["payload"]["line1"] == "[REDACTED]"
            assert attempted.payload_masked["payload"]["landmark"] == "[REDACTED]"
            assert attempted.payload_masked["payload"]["pincode"] == "560038"
            assert attempted.payload_masked["payload"]["city"] == "Bengaluru"

            # Logs never contain raw API key, customer name, phone, or street addresses.
            log_text = caplog.text
            for secret in (api_key, raw_line1, raw_landmark, raw_phone, raw_name):
                assert secret not in log_text

            # Caller-supplied http_client must remain open after TmsClient closes.
            async with client:
                pass
            assert not http_client.is_closed
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


async def test_reconcile_does_not_false_match_prior_write_with_different_idempotency_key(
    db_session: AsyncSession,
) -> None:
    """Prior keyed address_update for the same pincode must NOT reconcile a failed second write."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_fpos_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-FPOS-{uuid4().hex[:6].upper()}"
    ndr_id = f"NDR-FPOS-{uuid4().hex[:6].upper()}"

    fake = FakeTmsServer(rpm_limit=30)
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": ndr_id,
            "brand_name": "Snitch",
            "reason_code": "ADDRESS_ISSUE",
            "city": "Bengaluru",
            "pincode": "560038",
            "status": "open",
        },
    )
    shipment = await _create_shipment(db_session, api_key=api_key, awb=awb, ndr_id=ndr_id)
    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)

    payload_1 = {
        "line1": "Flat 1",
        "landmark": "Gate A",
        "city": "Bengaluru",
        "pincode": "560038",
    }
    payload_2 = {
        "line1": "Flat 2",
        "landmark": "Gate B",
        "city": "Bengaluru",
        "pincode": "560038",
    }

    async def fast_sleep(_: float) -> None:
        return None

    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=1,
                base_backoff=0.01,
                sleep=fast_sleep,
                jitter=lambda _: 0.0,
            )

            # Write 1 succeeds with key_1.
            res1 = await execute_idempotent_write(
                db_session,
                client,
                shipment,
                None,
                "address_update",
                f"/v1/shipments/{awb}/address",
                payload_1,
            )
            assert res1.ok is True

            # Write 2 fails 502 on both attempts -> must NOT match Write 1's timeline or state.
            fake.fail_next_5xx(2, status_code=502)
            with pytest.raises(TmsWriteUnknownOutcomeError):
                await execute_idempotent_write(
                    db_session,
                    client,
                    shipment,
                    None,
                    "address_update",
                    f"/v1/shipments/{awb}/address",
                    payload_2,
                )

            key_1 = compute_idempotency_key(tenant_hash, awb, ndr_id, "address_update", payload_1)
            key_2 = compute_idempotency_key(
                tenant_hash, awb, ndr_id, "address_update", payload_2, revision=1
            )
            ledger_1 = (
                await db_session.execute(
                    select(IdempotencyLedger).where(IdempotencyLedger.idempotency_key == key_1)
                )
            ).scalar_one()
            ledger_2 = (
                await db_session.execute(
                    select(IdempotencyLedger).where(IdempotencyLedger.idempotency_key == key_2)
                )
            ).scalar_one()
            assert ledger_1.status == IdempotencyStatus.SUCCEEDED.value
            assert ledger_2.status == IdempotencyStatus.UNKNOWN_TIMEOUT.value

            tms_state = fake.get_shipment_state(api_key, awb)
            assert tms_state is not None
            assert tms_state["address_line1"] == "Flat 1"
            assert len(fake.get_write_events(api_key, awb)) == 1
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


async def test_mask_write_result_redacts_top_level_extra_pii_and_aliases(
    db_session: AsyncSession,
) -> None:
    """Top-level extra PII fields and aliases are masked in idempotency_ledger.response_body."""
    engine, factory = _make_committed_session_factory()
    api_key = f"key_extra_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-EXT-{uuid4().hex[:6].upper()}"
    ndr_id = f"NDR-EXT-{uuid4().hex[:6].upper()}"
    shipment = await _create_shipment(db_session, api_key=api_key, awb=awb, ndr_id=ndr_id)
    limiter = PostgresRateLimiter(factory, rpm=1000, burst=20)
    payload = {"date": "2026-12-26", "slot": "morning", "note": ""}
    expected_key = compute_idempotency_key(tenant_hash, awb, ndr_id, "reattempt", payload)

    async def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status_code=200,
            json={
                "ok": True,
                "awb": awb,
                "action": "reattempt",
                "status": "reattempt_scheduled",
                "idempotency_key": expected_key,
                "deduped": False,
                "customer_phone": "9876543210",
                "address_line1": "12 Secret Residency",
                "line2": "Wing B Floor 4",
                "address_line2": "Phase 2 Koramangala",
                "mobile": "+919876543210",
                "contact_number": "9123456789",
                "full_name": "Aarav Hidden Verma",
                "customer_address": "12 Secret Residency, Bengaluru",
                "message": "Confirmed with 9876543210 and user@example.com",
                "data": {"slot": "morning", "LINE2": "Apt 9B"},
            },
        )

    try:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(_handler), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                base_url="http://fake-tms.test",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
                max_retries=1,
            )

            res = await execute_idempotent_write(
                db_session,
                client,
                shipment,
                None,
                "reattempt",
                f"/v1/shipments/{awb}/reattempt",
                payload,
            )
            assert res.ok is True

            ledger = (
                await db_session.execute(
                    select(IdempotencyLedger).where(
                        IdempotencyLedger.idempotency_key == expected_key
                    )
                )
            ).scalar_one()
            body = ledger.response_body
            assert body is not None
            assert body["awb"] == awb
            assert body["idempotency_key"] == expected_key
            assert body["ok"] is True
            assert body["action"] == "reattempt"
            assert body["status"] == "reattempt_scheduled"
            for field in (
                "customer_phone",
                "address_line1",
                "line2",
                "address_line2",
                "mobile",
                "contact_number",
                "full_name",
                "customer_address",
            ):
                assert body[field] == "[REDACTED]"
            assert body["data"]["slot"] == "morning"
            assert body["data"]["LINE2"] == "[REDACTED]"
            assert "9876543210" not in body["message"]
            assert "user@example.com" not in body["message"]
            assert "[PHONE]" in body["message"]
            assert "[EMAIL]" in body["message"]
    finally:
        await _cleanup_buckets(factory, [tenant_hash])
        await engine.dispose()


def test_live_tms_aliases_map_brand_and_nested_preferred_language() -> None:
    """TmsNdrEvent and TmsShipment map live TMS brand and customer.preferred_language aliases."""
    from app.tms.schemas import TmsNdrEvent, TmsShipment

    ndr = TmsNdrEvent.model_validate(
        {
            "ndr_id": "NDRS-LIVE-1",
            "awb": "DLVS-LIVE-1",
            "brand": "Wakefit",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer": {"name": "Test User", "phone": "9167021521", "preferred_language": "en"},
        }
    )
    assert ndr.brand_name == "Wakefit"
    assert ndr.preferred_language == "en"

    # Explicit canonical values take precedence over aliases.
    ndr_explicit = TmsNdrEvent.model_validate(
        {
            "ndr_id": "NDRS-LIVE-2",
            "awb": "DLVS-LIVE-2",
            "brand_name": "boAt",
            "brand": "Wakefit",
            "preferred_language": "ta",
            "reason_code": "DOOR_LOCKED",
            "customer": {"preferred_language": "en"},
        }
    )
    assert ndr_explicit.brand_name == "boAt"
    assert ndr_explicit.preferred_language == "ta"

    shipment = TmsShipment.model_validate(
        {
            "awb": "DLVS-LIVE-3",
            "status": "NDR",
            "brand": "Snitch",
            "customer": {"preferred_language": "hinglish"},
        }
    )
    assert shipment.brand_name == "Snitch"
    assert shipment.preferred_language == "hinglish"
