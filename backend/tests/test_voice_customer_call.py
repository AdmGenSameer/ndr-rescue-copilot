"""The customer answers the call from the chat page, with a pass for that one conversation."""

import asyncio
import time
from collections.abc import AsyncGenerator, Iterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from starlette.websockets import WebSocketDisconnect

from app.api.auth import CALL_PASS_COOKIE_NAME, _sign_call_pass
from app.core.crypto import hash_tms_key
from app.main import create_app
from app.models.schema import Conversation, ConversationState, Message, TimelineEvent
from tests.fake_tms import FakeTmsServer
from tests.test_voice import (
    _build_tms_factory,
    _cleanup_tenant,
    _make_nullpool_factory,
    _make_settings,
    _override_db_factory,
    _seed_voice_fixture,
)

pytestmark = pytest.mark.asyncio


def _heard(text: str) -> Any:
    return SimpleNamespace(server_content=SimpleNamespace(input_transcription=SimpleNamespace(text=text)))


def _said(text: str, *, done: bool = True) -> Any:
    return SimpleNamespace(
        server_content=SimpleNamespace(
            output_transcription=SimpleNamespace(text=text), turn_complete=done
        )
    )


def _tool(name: str, **args: Any) -> Any:
    call = SimpleNamespace(id="c1", name=name, args=args)
    return SimpleNamespace(server_content=None, tool_call=SimpleNamespace(function_calls=[call]))


class _Live:
    """A live session that plays a script, then stays on the line."""

    def __init__(self, script: list[Any]) -> None:
        self.script = script
        self.texts: list[str] = []
        self.tool_results: list[dict[str, Any]] = []

    async def send_realtime_input(self, **kwargs: Any) -> None:
        if "text" in kwargs:
            self.texts.append(kwargs["text"])

    async def send_tool_response(self, *, function_responses: Any) -> None:
        self.tool_results += [item.response for item in function_responses]

    async def receive(self) -> AsyncGenerator[Any, None]:
        for item in self.script:
            yield item
        self.script = []
        await asyncio.sleep(3600)


class _Line:
    def __init__(self, factory: Any, engine: Any) -> None:
        self.factory, self.engine = factory, engine
        self.key = f"dlv_vcust_{uuid4().hex[:8]}"
        self.fake = FakeTmsServer(rpm_limit=60)
        self.fake.register_tenant(self.key)
        self.live = _Live([])

    async def open(self, **settings: Any) -> None:
        async with self.factory() as session:
            shipment, conv, _ = await _seed_voice_fixture(
                session, api_key=self.key, phone=f"+9198{uuid4().int % 10**8:08d}"
            )
            self.conv_id, awb, ndr = conv.id, shipment.awb, shipment.ndr_id
        self.fake.seed_shipment(
            self.key,
            {
                "awb": awb, "ndr_id": ndr, "brand_name": "boAt", "city": "Pune",
                "reason_code": "CUSTOMER_NOT_REACHABLE", "pincode": "411045", "status": "open",
            },
        )
        base = {"OPS_API_TOKEN": "ops-secret", "GEMINI_API_KEY": "k", "VOICE_LIVE_MODEL": "m"}
        self.settings = _make_settings(**{**base, **settings})
        app = create_app(
            tms_client_factory=_build_tms_factory(self.fake, self.engine),
            settings_override=self.settings,
        )
        _override_db_factory(app, self.factory)

        @asynccontextmanager
        async def _connect(**_: Any) -> AsyncGenerator[_Live, None]:
            yield self.live

        app.state.voice_session_factory = _connect
        self.app = app
        self.chat, self.ws = f"/api/chat/{self.conv_id}", f"/ws/voice/{self.conv_id}"

    async def set_state(self, state: ConversationState) -> None:
        async with self.factory() as session:
            await session.execute(
                update(Conversation).where(Conversation.id == self.conv_id).values(state=state.value)
            )
            await session.commit()

    async def conversation(self) -> Conversation:
        async with self.factory() as session:
            return await session.get(Conversation, self.conv_id)

    async def events(self, kind: str) -> list[dict[str, Any]]:
        async with self.factory() as session:
            rows = await session.execute(
                select(TimelineEvent.payload_masked).where(
                    TimelineEvent.conversation_id == self.conv_id, TimelineEvent.event_type == kind
                )
            )
            return list(rows.scalars())


@pytest.fixture
async def line() -> AsyncGenerator[_Line, None]:
    engine, factory = _make_nullpool_factory()
    phone_line = _Line(factory, engine)
    yield phone_line
    await _cleanup_tenant(factory, hash_tms_key(phone_line.key))
    await engine.dispose()


def _frames(ws: Any) -> Iterator[dict[str, Any]]:
    while True:
        try:
            yield ws.receive_json()
        except WebSocketDisconnect:
            return


def _refused(client: TestClient, url: str, **kwargs: Any) -> str:
    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(url, **kwargs) as ws:
            ws.receive_json()
    return closed.value.reason


async def test_customer_answers_with_a_pass_and_no_ops_login(line: _Line) -> None:
    await line.open()
    line.live.script = [_tool("check_pincode", pincode="411045"), _said("Hello")]
    with TestClient(line.app) as client:
        assert client.get(line.chat).json()["call_waiting"] is True
        assert _refused(client, line.ws) == "Unauthorized"
        issued = client.post(f"{line.chat}/call-pass")
        assert issued.json() == {"ok": True}
        cookie = issued.headers["set-cookie"]
        assert "HttpOnly" in cookie and f"Path={line.ws}" in cookie and "samesite=strict" in cookie.lower()
        with client.websocket_connect(line.ws) as ws:
            seen = [ws.receive_json() for _ in range(3)]
            # Tool names and error codes are for the desk, not the customer.
            assert [frame["type"] for frame in seen] == ["status", "status", "transcript"]
            ws.send_json({"type": "hangup"})
            list(_frames(ws))
        assert client.get("/api/conversations").status_code == 401
    assert "Google" in line.live.texts[0]
    assert (await line.events("voice_call_started"))[0]["joined_by"] == "customer"


async def test_pass_opens_only_its_own_conversation_and_expires(line: _Line) -> None:
    await line.open()
    now = int(time.time())
    with TestClient(line.app) as client:
        for conv_id, expires in ((uuid4(), now + 60), (line.conv_id, now - 1)):
            value = f"{expires}.{_sign_call_pass(str(conv_id), expires, line.settings)}"
            header = {"Cookie": f"{CALL_PASS_COOKIE_NAME}={value}"}
            assert _refused(client, line.ws, headers=header) == "Unauthorized"
        for junk in ("", "x.y", f"{now + 60}.", "²." + "0" * 64):
            header = {"Cookie": f"{CALL_PASS_COOKIE_NAME}={junk}".encode()}
            assert _refused(client, line.ws, headers=header) == "Unauthorized"


async def test_no_pass_unless_a_call_is_waiting(line: _Line) -> None:
    await line.open()
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        await line.set_state(ConversationState.AWAITING_REPLY)
        assert client.get(line.chat).json()["call_waiting"] is False
        assert client.post(f"{line.chat}/call-pass").status_code == 409
        assert _refused(client, line.ws) == "No call is waiting"


async def test_page_does_not_ring_when_voice_is_not_configured(line: _Line) -> None:
    await line.open(VOICE_LIVE_MODEL="")
    with TestClient(line.app) as client:
        assert client.get(line.chat).json()["call_waiting"] is False


async def test_only_one_call_at_a_time(line: _Line) -> None:
    await line.open()
    ops = {"Authorization": "Bearer ops-secret"}
    with TestClient(line.app) as client:
        with client.websocket_connect(line.ws, headers=ops) as ws:
            ws.receive_json()
            assert client.get(line.chat).json()["call_waiting"] is False
            assert client.post(f"{line.chat}/call-pass").status_code == 409
            assert _refused(client, line.ws, headers=ops) == "A call is already in progress"
            ws.send_json({"type": "hangup"})
            list(_frames(ws))
    assert line.app.state.active_voice_calls == set()


async def test_spoken_stop_ends_the_call_even_if_the_model_ignores_it(line: _Line) -> None:
    await line.open()
    line.live.script = [_heard("Please don't "), _heard("call me again.")]
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            assert list(_frames(ws))[-1] == {"type": "status", "status": "opt_out"}
    conv = await line.conversation()
    assert conv.opted_out is True
    writes = [r for r in line.fake.get_request_log(line.key) if "/opt-out" in r["path"]]
    assert len(writes) == 1


async def test_stop_beats_a_tool_call_in_the_same_breath(line: _Line) -> None:
    await line.open()
    line.live.script = [
        _heard("Stop calling me."),
        _tool("propose_outcome", action="rto"),
    ]
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            list(_frames(ws))
    assert (await line.conversation()).opted_out is True
    assert line.live.tool_results == []


async def test_stop_just_before_hanging_up_still_counts(line: _Line) -> None:
    await line.open()
    line.live.script = [_heard("Stop calling me.")]
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            while ws.receive_json()["type"] != "transcript":
                pass
            ws.send_json({"type": "hangup"})
            list(_frames(ws))
    assert (await line.conversation()).opted_out is True


async def test_call_books_only_after_the_read_back_is_answered(line: _Line) -> None:
    await line.open()
    line.live.script = [
        _heard("Tomorrow or the day after, any morning."),
        _tool("propose_outcome", action="prepaid"),
        _tool("confirm_and_write_tms"),
        _said("Shall I send the payment link?"),
        _heard("Yes please."),
        _tool("confirm_and_write_tms"),
        _said("The link is on its way."),
    ]
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            for frame in _frames(ws):
                if frame.get("text") == "The link is on its way.":
                    ws.send_json({"type": "hangup"})
    proposed, early, booked = line.live.tool_results
    assert proposed["ok"] and early["error"] == "ask_customer_and_wait_for_reply" and booked["ok"]
    assert (await line.conversation()).final_action == "prepaid"
    async with line.factory() as session:
        said = (
            await session.execute(
                select(Message.body_raw)
                .where(Message.conversation_id == line.conv_id)
                .order_by(Message.created_at)
            )
        ).scalars().all()
    assert said[0].startswith("Tomorrow") and said[-1] == "The link is on its way."


async def test_false_booking_claim_is_corrected_and_flagged(line: _Line) -> None:
    await line.open()
    line.live.script = [_said("I have scheduled your delivery for tomorrow evening.")]
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            while ws.receive_json()["type"] != "transcript":
                pass
            while len(line.live.texts) < 2:
                await asyncio.sleep(0.01)
            ws.send_json({"type": "hangup"})
            list(_frames(ws))
    assert "nothing is booked" in line.live.texts[1]
    assert {"kind": "false_booking_claim", "channel": "voice"} in await line.events("guard_triggered")
    assert (await line.events("needs_attention"))[0]["reason"] == "voice_false_booking_claim"


async def test_call_has_a_time_limit(line: _Line) -> None:
    await line.open(VOICE_MAX_CALL_SECONDS=1)
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            assert list(_frames(ws))[-1] == {"type": "status", "status": "time_limit"}
    assert (await line.events("voice_call_ended"))[0]["reason"] == "time_limit"


@pytest.mark.parametrize(("ending", "rings_again"), [("drop", True), ("hangup", False)])
async def test_a_dropped_call_can_be_joined_again(line: _Line, ending: str, rings_again: bool) -> None:
    await line.open()
    question = "Shall I send the payment link?"
    line.live.script = [_tool("propose_outcome", action="prepaid"), _said(question)]
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            while ws.receive_json().get("text") != question:
                pass
            ws.send_json({"type": "hangup"}) if ending == "hangup" else ws.close()
            for _ in range(300):  # leaving the block would cancel the server's side of the call
                if await line.events("voice_call_ended"):
                    break
                await asyncio.sleep(0.01)
        assert client.get(line.chat).json()["call_waiting"] is rings_again
        assert client.post(f"{line.chat}/call-pass").status_code == (200 if rings_again else 409)
    conv = await line.conversation()
    assert conv.pending_action["action"] == "prepaid"  # a yes in the chat still works


async def test_text_typed_during_a_call_reaches_the_model_without_the_stored_name(line: _Line) -> None:
    await line.open()
    with TestClient(line.app) as client:
        client.post(f"{line.chat}/call-pass")
        with client.websocket_connect(line.ws) as ws:
            ws.send_json({"type": "text", "text": "Yes, Aarav here, what now"})
            while len(line.live.texts) < 2:
                await asyncio.sleep(0.01)
            ws.send_json({"type": "hangup"})
            list(_frames(ws))
    assert "what now" in line.live.texts[1] and "Aarav" not in line.live.texts[1]
