"""WhatsApp and Telegram channels: sending, receiving, opt-out and who may be messaged."""

import asyncio
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
import respx
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.crypto import encrypt_secret, hash_phone, hash_tms_key
from app.core.db import get_db
from app.core.logging import scrub_pii
from app.main import create_app
from app.messaging.inbound import drain, flag_interrupted, resume_unanswered
from app.messaging.outbound import deliver_pending
from app.messaging.providers import telegram_webhook_secret
from app.messaging.templates import templates_to_submit
from app.models.schema import (
    ChannelLink,
    Conversation,
    InboundEvent,
    Message,
    MessageDelivery,
    OptOut,
    RateLimitBucket,
    Shipment,
    TimelineEvent,
)
from app.tms.client import TmsClient
from app.worker import poll_once, register_telegram_once
from tests.fake_tms import FakeTmsServer
from tests.test_api_eval import (
    _build_tms_factory,
    _function_model_returning,
    _make_async_client,
    _make_settings,
)

_BOT_TOKEN = "123456789:" + "A" * 35
_APP_SECRET = "meta-app-secret"
_PHONE = "9812345678"
_WA_URL = "https://graph.facebook.com/v26.0/555/messages"
_TG_URL = f"https://api.telegram.org/bot{_BOT_TOKEN}/sendMessage"
_CHANNELS: dict[str, Any] = {
    "PUBLIC_BASE_URL": "https://ndr.example",
    "TELEGRAM_BOT_TOKEN": _BOT_TOKEN,
    "TELEGRAM_BOT_USERNAME": "ndr_bot",
    "WHATSAPP_PHONE_NUMBER_ID": "555",
    "WHATSAPP_DISPLAY_NUMBER": "+91 80000 00000",
    "WHATSAPP_ACCESS_TOKEN": "wa-token",
    "WHATSAPP_APP_SECRET": _APP_SECRET,
    "WHATSAPP_VERIFY_TOKEN": "verify-me",
    "WHATSAPP_RECIPIENTS": _PHONE,
}
_OFF = {key: "" for key in _CHANNELS}


class _Env:
    """One tenant with its own app, fake TMS and committed database sessions."""

    def __init__(self, engine: Any, factory: async_sessionmaker[AsyncSession]) -> None:
        self.engine, self.factory = engine, factory
        self.key = f"dlv_msg_{uuid4().hex[:12]}"
        self.tenant = hash_tms_key(self.key)
        self.fake = FakeTmsServer(rpm_limit=1000)
        self.fake.register_tenant(self.key)
        self.configure()

    def configure(self, **overrides: Any) -> None:
        self.settings = _make_settings(TMS_API_KEY=self.key, **{**_CHANNELS, **overrides})
        self.app = create_app(
            tms_client_factory=_build_tms_factory(self.fake, self.engine),
            settings_override=self.settings,
        )
        self.app.state.session_factory = self.factory

        async def _db() -> AsyncGenerator[AsyncSession, None]:
            async with self.factory() as session:
                yield session

        self.app.dependency_overrides[get_db] = _db
        self.client = _make_async_client(self.app)

    async def ingest(self, phone: str = _PHONE) -> UUID:
        """Bring in one NDR through the TMS webhook and return its conversation."""
        awb = f"AWBM{uuid4().hex[:8].upper()}"
        payload = {
            "ndr_id": f"NDR-{awb}",
            "awb": awb,
            "brand": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer": {"name": "Test Person", "phone": phone, "preferred_language": "en"},
            "address": {"line1": "House 5", "city": "Pune", "pincode": "411021"},
        }
        self.fake.seed_shipment(self.key, {**payload, "brand_name": "boAt"})
        response = await self.client.post("/api/webhooks/tms", json=payload)
        assert response.status_code == 200, response.text
        return UUID(response.json()["conversation_id"])

    async def deliver(self) -> int:
        # Conversations of other tests may be in the same database, so only count ours.
        return await deliver_pending(self.factory, self.settings)

    async def telegram(self, text: str | None, chat: int = 42, number: int = 1, **extra: Any) -> httpx.Response:
        message = {"message_id": number, "chat": {"id": chat, "type": "private"}, **extra}
        if text is not None:
            message["text"] = text
        response = await self.client.post(
            "/api/webhooks/telegram",
            json={"update_id": number, "message": message},
            headers={"X-Telegram-Bot-Api-Secret-Token": telegram_webhook_secret(self.settings)},
        )
        await drain(self.app)
        return response

    async def whatsapp(self, value: dict[str, Any], *, secret: str = _APP_SECRET) -> httpx.Response:
        value = {"metadata": {"phone_number_id": "555"}, **value}
        body = json.dumps({"entry": [{"changes": [{"field": "messages", "value": value}]}]}).encode()
        digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        response = await self.client.post(
            "/api/webhooks/whatsapp",
            content=body,
            headers={"X-Hub-Signature-256": f"sha256={digest}"},
        )
        await drain(self.app)
        return response

    async def whatsapp_text(self, text: str, message_id: str = "wamid.in1", **extra: Any) -> httpx.Response:
        return await self.whatsapp(
            {"messages": [{"id": message_id, "from": f"91{_PHONE}", "type": "text",
                           "text": {"body": text}, **extra}]}
        )

    async def rows(self, model: Any, conversation_id: UUID) -> list[Any]:
        column = model.id if model is Conversation else model.conversation_id
        query = select(model).where(column == conversation_id)
        if model is Message:
            query = query.order_by(Message.created_at)
        async with self.factory() as session:
            return list((await session.execute(query)).scalars())

    async def deliveries(self, conversation_id: UUID) -> list[tuple[str, str | None]]:
        return [(d.status, d.error_code) for d in await self.rows(MessageDelivery, conversation_id)]

    async def flags(self, conversation_id: UUID) -> list[str]:
        return [
            e.payload_masked["kind"]
            for e in await self.rows(TimelineEvent, conversation_id)
            if e.event_type == "needs_attention"
        ]


@pytest_asyncio.fixture
async def env() -> AsyncGenerator[_Env, None]:
    engine = create_async_engine(get_settings().DATABASE_URL, poolclass=NullPool)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    current = _Env(engine, factory)
    yield current
    async with factory() as session:
        for model in (Shipment, OptOut, RateLimitBucket):
            await session.execute(delete(model).where(model.tms_key_hash == current.tenant))
        await session.commit()
    await engine.dispose()


@pytest.fixture
def api() -> Any:
    """Fake WhatsApp and Telegram. Any other address fails the test."""
    numbers = iter(range(1000, 9999))
    with respx.mock(assert_all_called=False) as router:
        whatsapp = router.post(_WA_URL).mock(
            side_effect=lambda _r: httpx.Response(200, json={"messages": [{"id": f"wamid.{next(numbers)}"}]})
        )
        telegram = router.post(_TG_URL).mock(
            side_effect=lambda _r: httpx.Response(200, json={"ok": True, "result": {"message_id": next(numbers)}})
        )
        yield SimpleNamespace(router=router, whatsapp=whatsapp, telegram=telegram)


def _sent(route: Any) -> list[dict[str, Any]]:
    return [json.loads(call.request.content) for call in route.calls]


# --- Nothing happens unless it is switched on -------------------------------------------------


async def test_without_settings_nothing_is_sent_and_webhooks_are_closed(env: _Env, api: Any) -> None:
    env.configure(**_OFF)
    conv_id = await env.ingest()
    assert (await env.rows(Conversation, conv_id))[0].channel == "whatsapp_web"
    assert await env.deliver() == 0
    assert await register_telegram_once(env.settings) is True
    chat = (await env.client.get(f"/api/chat/{conv_id}")).json()
    assert chat["continue_links"] == {}
    for path in ("whatsapp", "telegram"):
        assert (await env.client.post(f"/api/webhooks/{path}", json={})).status_code == 404
    assert (await env.client.get("/api/webhooks/whatsapp")).status_code == 404
    assert not api.router.calls


@pytest.mark.parametrize(
    ("recipients", "phone", "channel"),
    [
        ("", _PHONE, "whatsapp_web"),
        ("9999900000", _PHONE, "whatsapp_web"),
        (f"+91 {_PHONE}", _PHONE, "whatsapp"),
        ("*", _PHONE, "whatsapp"),
        ("*", "0000000000", "whatsapp_web"),
    ],
)
async def test_only_allowed_numbers_are_messaged_first(
    env: _Env, api: Any, recipients: str, phone: str, channel: str
) -> None:
    env.configure(WHATSAPP_RECIPIENTS=recipients)
    conv_id = await env.ingest(phone)
    await env.deliver()
    assert (await env.rows(Conversation, conv_id))[0].channel == channel
    assert len(api.whatsapp.calls) == (1 if channel == "whatsapp" else 0)


async def test_demo_and_eval_chats_are_never_messaged(env: _Env, api: Any) -> None:
    env.configure(WHATSAPP_RECIPIENTS="*")
    demo = await env.client.post("/api/chat/spawn", json={})
    assert demo.status_code == 200, demo.text
    awb = f"AWBE{uuid4().hex[:8]}"
    env.fake.seed_shipment(env.key, {"awb": awb, "ndr_id": f"NDR-{awb}", "customer_phone": _PHONE})
    evaluated = await env.client.post(
        "/api/eval/conversations", json={"awb": awb, "tms_api_key": env.key}
    )
    assert evaluated.status_code == 200, evaluated.text
    assert await env.deliver() == 0
    assert not api.router.calls


async def test_polling_also_picks_whatsapp(env: _Env, api: Any) -> None:
    awb = f"AWBP{uuid4().hex[:8]}"
    env.fake.seed_shipment(
        env.key,
        {"awb": awb, "ndr_id": f"NDR-{awb}", "brand_name": "boAt",
         "reason_code": "ADDRESS_ISSUE", "customer_phone": _PHONE},
    )
    client: TmsClient = env.app.state.tms_client_factory(env.key)
    try:
        assert await poll_once(env.factory, client, env.app.state.orchestrator) == 1
    finally:
        await client.aclose()
    assert await env.deliver() == 1
    assert _sent(api.whatsapp)[0]["template"]["name"] == "ndr_opener_address_issue"


# --- Sending ----------------------------------------------------------------------------------


async def test_opener_is_a_template_and_a_reply_is_free_text(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    assert await env.deliver() == 1
    assert await env.deliver() == 0
    opener = _sent(api.whatsapp)[0]
    assert opener["to"] == f"91{_PHONE}"
    assert opener["type"] == "template"
    assert opener["template"]["name"] == "ndr_opener_customer_not_reachable"
    assert opener["template"]["language"] == {"code": "en"}

    assert (await env.whatsapp_text("Photo?", type="image")).status_code == 200
    reply = _sent(api.whatsapp)[1]
    assert reply["type"] == "text"
    assert "text messages" in reply["text"]["body"]
    assert [m.direction for m in await env.rows(Message, conv_id)] == ["outbound", "inbound", "outbound"]


async def test_unanswered_reminder_is_a_template_and_late_desk_text_is_refused(
    env: _Env, api: Any
) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    async with env.factory() as session:
        assert await env.app.state.orchestrator.send_reminder(session, conv_id)
    await env.deliver()
    assert _sent(api.whatsapp)[1]["template"]["name"] == "ndr_reminder"

    answer = await env.client.post(f"/api/conversations/{conv_id}/reply", json={"text": "Hello"})
    assert answer.json()["message"]["delivery"] == {
        "provider": "whatsapp", "status": "failed", "error_code": "window_closed",
    }
    assert len(api.whatsapp.calls) == 2
    assert await env.flags(conv_id) == ["message_not_delivered"]


async def test_no_answer_is_never_sent_again(env: _Env, api: Any) -> None:
    api.whatsapp.mock(side_effect=httpx.ReadTimeout("slow"))
    conv_id = await env.ingest()
    await env.deliver()
    await env.deliver()
    assert len(api.whatsapp.calls) == 1
    assert await env.deliveries(conv_id) == [("unknown", "no_answer")]
    assert await env.flags(conv_id) == ["message_delivery_unknown"]


async def test_busy_service_is_retried_later(env: _Env, api: Any) -> None:
    api.whatsapp.mock(side_effect=[
        httpx.Response(429, json={"error": {"code": 130429}}),
        httpx.Response(200, json={"messages": [{"id": "wamid.ok"}]}),
    ])
    conv_id = await env.ingest()
    assert await env.deliver() == 0
    assert await env.deliver() == 0
    assert len(api.whatsapp.calls) == 1
    async with env.factory() as session:
        await session.execute(
            update(MessageDelivery)
            .where(MessageDelivery.conversation_id == conv_id)
            .values(next_attempt_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await session.commit()
    assert await env.deliver() == 1
    assert await env.deliveries(conv_id) == [("sent", None)]


async def test_undelivered_opener_stops_the_reminder_and_the_call(env: _Env, api: Any) -> None:
    api.whatsapp.mock(return_value=httpx.Response(400, json={"error": {"code": 132001}}))
    conv_id = await env.ingest()
    await env.deliver()
    conv = (await env.rows(Conversation, conv_id))[0]
    assert conv.next_reminder_at is None and conv.next_voice_at is None
    assert await env.deliveries(conv_id) == [("failed", "132001")]
    assert await env.flags(conv_id) == ["message_not_delivered"]


async def test_two_senders_at_once_send_once(env: _Env, api: Any) -> None:
    await env.ingest()
    await asyncio.gather(*(env.deliver() for _ in range(5)))
    assert len(api.whatsapp.calls) == 1


async def test_delivery_reports_never_go_backwards(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    external_id = (await env.rows(MessageDelivery, conv_id))[0].external_id
    for status, expected in (("delivered", "delivered"), ("sent", "delivered"),
                             ("failed", "delivered"), ("read", "read")):
        await env.whatsapp({"statuses": [{"id": external_id, "status": status}]})
        assert (await env.deliveries(conv_id))[0][0] == expected


async def test_reported_failure_is_flagged(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    external_id = (await env.rows(MessageDelivery, conv_id))[0].external_id
    await env.whatsapp(
        {"statuses": [{"id": external_id, "status": "failed", "errors": [{"code": 131026}]}]}
    )
    assert await env.deliveries(conv_id) == [("failed", "131026")]
    assert await env.flags(conv_id) == ["message_not_delivered"]


# --- Receiving --------------------------------------------------------------------------------


async def test_forged_webhooks_are_refused(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    assert (await env.whatsapp({"messages": []}, secret="wrong")).status_code == 401
    assert (await env.client.post("/api/webhooks/whatsapp", json={})).status_code == 401
    assert (await env.client.post("/api/webhooks/telegram", json={})).status_code == 401
    assert await env.rows(InboundEvent, conv_id) == []


async def test_meta_verifies_the_webhook_address(env: _Env) -> None:
    params = {"hub.mode": "subscribe", "hub.challenge": "777", "hub.verify_token": "verify-me"}
    ok = await env.client.get("/api/webhooks/whatsapp", params=params)
    assert (ok.status_code, ok.text) == (200, "777")
    params["hub.verify_token"] = "guess"
    assert (await env.client.get("/api/webhooks/whatsapp", params=params)).status_code == 403


async def test_repeated_webhook_is_one_turn(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    for _ in range(3):
        await env.whatsapp_text("STOP")
    inbound = [m for m in await env.rows(Message, conv_id) if m.direction == "inbound"]
    assert len(inbound) == 1
    event = (await env.rows(InboundEvent, conv_id))[0]
    assert event.status == "done" and event.text_enc is None


async def test_stop_is_confirmed_once_and_then_silent(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    other_id = await env.ingest()
    await env.deliver()
    assert len(api.whatsapp.calls) == 2
    await env.whatsapp_text("STOP")
    assert len(api.whatsapp.calls) == 3
    async with env.factory() as session:
        assert await session.get(OptOut, (env.tenant, hash_phone(_PHONE))) is not None
        # A message that slipped in for the other order must not leave either.
        session.add(Message(conversation_id=conv_id, direction="outbound", channel="chat",
                            body_raw="x", body_masked="x"))
        await session.commit()
    await env.whatsapp_text("hello?", "wamid.in2")
    await env.deliver()
    assert len(api.whatsapp.calls) == 3
    states = {(await env.rows(Conversation, c))[0].opted_out for c in (conv_id, other_id)}
    assert True in states
    assert ("skipped", "opted_out") in await env.deliveries(conv_id)


async def test_reply_goes_to_the_order_it_answers(env: _Env, api: Any) -> None:
    first = await env.ingest()
    await env.deliver()
    second = await env.ingest()
    await env.deliver()
    first_message = (await env.rows(MessageDelivery, first))[0].external_id
    await env.whatsapp_text("a", "wamid.r1", type="image", context={"id": first_message})
    assert len(await env.rows(InboundEvent, first)) == 1
    async with env.factory() as session:
        await session.execute(
            update(Conversation).where(Conversation.id == first)
            .values(last_agent_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await session.commit()
    await env.whatsapp_text("b", "wamid.r2", type="image")
    assert len(await env.rows(InboundEvent, second)) == 1


async def test_strangers_and_other_numbers_are_ignored(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    await env.whatsapp({"messages": [{"id": "w1", "from": "919700000000", "type": "text",
                                      "text": {"body": "hi"}}]})
    await env.whatsapp({"metadata": {"phone_number_id": "other"},
                        "messages": [{"id": "w2", "from": f"91{_PHONE}", "type": "text",
                                      "text": {"body": "hi"}}]})
    assert await env.rows(InboundEvent, conv_id) == []
    assert len(api.whatsapp.calls) == 1


async def test_failed_turn_is_flagged_not_repeated(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()

    async def broken(*_a: Any, **_k: Any) -> list[str]:
        raise RuntimeError("boom")

    env.app.state.orchestrator.handle_customer_message = broken
    assert (await env.whatsapp_text("hi")).status_code == 200
    assert (await env.rows(InboundEvent, conv_id))[0].status == "failed"
    assert await env.flags(conv_id) == ["inbound_message_failed"]


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_booking_from_a_messenger_reaches_the_tms_once(
    env: _Env, api: Any, channel: str
) -> None:
    env.configure(WHATSAPP_RECIPIENTS="", TEXT_LLM_MODEL="test")
    day = datetime.now(UTC) + timedelta(hours=5, minutes=30, days=1)
    if day.weekday() == 6:
        day += timedelta(days=1)
    env.app.state.llm_model_override = _function_model_returning(
        [
            {"reply_text": "Shall I book it?", "detected_language": "en",
             "intent": "propose_reattempt",
             "reattempt": {"date": day.date().isoformat(), "slot": "morning"}},
            {"reply_text": "Thanks", "detected_language": "en", "intent": "confirm_pending"},
        ]
    )
    conv_id = await env.ingest()
    if channel == "telegram":
        await env.telegram(f"/start {conv_id.hex}")
        send, route = env.telegram, api.telegram
        await send(f"Please deliver on {day.date().isoformat()} in the morning", number=2)
        await asyncio.gather(send("yes", number=3), send("yes", number=3))
    else:
        await env.whatsapp_text(f"START {conv_id.hex}", "w1")
        route = api.whatsapp
        await env.whatsapp_text(f"Please deliver on {day.date().isoformat()} in the morning", "w2")
        await asyncio.gather(env.whatsapp_text("yes", "w3"), env.whatsapp_text("yes", "w3"))
    conv = (await env.rows(Conversation, conv_id))[0]
    assert (conv.state, conv.final_action) == ("RESOLVED", "reattempt")
    record = env.fake.get_shipment_state(env.key, conv.awb)
    assert record is not None and record["status"] == "REATTEMPT_SCHEDULED"
    # The open question, "shall I book it?" and "it's booked".
    assert len(route.calls) == 3


async def test_message_interrupted_by_a_restart(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    old = datetime.now(UTC) - timedelta(minutes=10)
    async with env.factory() as session:
        (await session.get_one(ChannelLink, conv_id)).last_inbound_at = datetime.now(UTC)
        session.add(InboundEvent(provider="whatsapp", external_id=f"half-{conv_id}", is_text=True,
                                 conversation_id=conv_id, status="processing", updated_at=old))
        await session.flush()
        session.add(InboundEvent(provider="whatsapp", external_id=f"new-{conv_id}", is_text=False,
                                 conversation_id=conv_id, status="received"))
        await session.commit()
    await resume_unanswered(env.app, env.settings)
    statuses = [e.status for e in sorted(await env.rows(InboundEvent, conv_id), key=lambda e: e.id)]
    # Half-answered: a person looks. Never started: answered now.
    assert statuses == ["failed", "done"]
    assert await env.flags(conv_id) == ["inbound_message_failed"]
    assert len(api.whatsapp.calls) == 2


async def test_stop_behind_a_turn_killed_by_a_restart_still_counts(env: _Env, api: Any) -> None:
    conv_id = await env.ingest()
    await env.deliver()
    async with env.factory() as session:
        (await session.get_one(ChannelLink, conv_id)).last_inbound_at = datetime.now(UTC)
        for name, status, text in (("half", "processing", "hi"), ("stop", "received", "STOP")):
            session.add(InboundEvent(
                provider="whatsapp", external_id=f"{name}-{conv_id}", is_text=True, status=status,
                conversation_id=conv_id, updated_at=datetime.now(UTC),
                text_enc=encrypt_secret(text, env.settings.DATA_ENCRYPTION_KEY)))
            await session.flush()
        await session.commit()
    await flag_interrupted(env.app, env.settings)
    await resume_unanswered(env.app, env.settings)
    events = sorted(await env.rows(InboundEvent, conv_id), key=lambda e: e.id)
    assert [(e.status, e.text_enc) for e in events] == [("failed", None), ("done", None)]
    assert await env.flags(conv_id) == ["inbound_message_failed"]
    assert (await env.rows(Conversation, conv_id))[0].opted_out
    assert len(api.whatsapp.calls) == 2


# --- Telegram ---------------------------------------------------------------------------------


async def test_telegram_link_moves_the_chat_and_sends_only_the_open_question(
    env: _Env, api: Any
) -> None:
    env.configure(WHATSAPP_RECIPIENTS="")
    conv_id = await env.ingest()
    links = (await env.client.get(f"/api/chat/{conv_id}")).json()["continue_links"]
    assert links["telegram"] == f"https://t.me/ndr_bot?start={conv_id.hex}"
    assert links["whatsapp"] == f"https://wa.me/918000000000?text=START%20{conv_id.hex}"

    await env.telegram(f"/start {conv_id.hex}")
    opener = (await env.rows(Message, conv_id))[0].body_raw
    assert _sent(api.telegram) == [{"chat_id": 42, "text": opener}]
    assert (await env.rows(Conversation, conv_id))[0].channel == "telegram"
    link = (await env.rows(ChannelLink, conv_id))[0]
    assert "42" not in (link.address_enc, link.address_hash)
    assert (await env.client.get(f"/api/chat/{conv_id}")).json()["continue_links"] == {}

    await env.telegram("/start", number=9)
    assert "You're connected" in _sent(api.telegram)[1]["text"]
    await env.telegram("/stop", number=2)
    assert (await env.rows(Conversation, conv_id))[0].opted_out
    assert len(api.telegram.calls) == 3
    await env.telegram("hello", number=3)
    assert len(api.telegram.calls) == 3


async def test_the_link_belongs_to_the_first_chat_that_used_it(env: _Env, api: Any) -> None:
    env.configure(WHATSAPP_RECIPIENTS="")
    conv_id = await env.ingest()
    await env.telegram(f"/start {conv_id.hex}", chat=42)
    await env.telegram(f"/start {conv_id.hex}", chat=43)
    assert "can't be used" in _sent(api.telegram)[1]["text"]
    await env.telegram("tomorrow morning", chat=43, number=2)
    assert await env.rows(InboundEvent, conv_id) == []


async def test_telegram_groups_and_unknown_codes_open_nothing(env: _Env, api: Any) -> None:
    await env.telegram(f"/start {uuid4().hex}")
    assert "can't be used" in _sent(api.telegram)[0]["text"]
    await env.telegram("/start", number=2)
    assert "open the link" in _sent(api.telegram)[1]["text"]
    await env.telegram("hi", number=3, chat_type="group", chat={"id": -5, "type": "group"})
    assert len(api.telegram.calls) == 2


async def test_customer_can_start_on_whatsapp_without_a_template(env: _Env, api: Any) -> None:
    env.configure(WHATSAPP_RECIPIENTS="")
    conv_id = await env.ingest()
    await env.whatsapp_text(f"START {conv_id.hex}")
    sent = _sent(api.whatsapp)
    assert [m["type"] for m in sent] == ["text"]
    assert (await env.rows(Conversation, conv_id))[0].channel == "whatsapp"


async def test_telegram_webhook_is_registered_with_its_secret(env: _Env, api: Any) -> None:
    route = api.router.post(f"https://api.telegram.org/bot{_BOT_TOKEN}/setWebhook").mock(
        return_value=httpx.Response(200, json={"ok": True, "result": True})
    )
    assert await register_telegram_once(env.settings) is True
    body = _sent(route)[0]
    assert body["url"] == "https://ndr.example/api/webhooks/telegram"
    assert body["secret_token"] == telegram_webhook_secret(env.settings)


# --- Privacy and templates --------------------------------------------------------------------


def test_bot_token_is_removed_from_logs() -> None:
    line = f'HTTP Request: POST {_TG_URL} "HTTP/1.1 200 OK"'
    assert _BOT_TOKEN not in scrub_pii(line)


def test_every_first_message_has_a_template_to_submit() -> None:
    templates = templates_to_submit()
    assert len({(t["name"], t["language"]) for t in templates}) == len(templates) == 28
    for template in templates:
        text = template["components"][0]["text"]  # type: ignore[index]
        assert text.count("{{1}}") == 1 and text.count("{{2}}") == 1
        assert len(text) <= 1024 and not text.startswith("{{") and not text.endswith("}}")
