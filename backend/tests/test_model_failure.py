"""A failing model gets one retry, then a safe reply. It never writes, 500s or mutes the chat."""

import asyncio

import pytest
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.schema import ConversationState, TimelineEvent
from tests.test_orchestrator import _make_settings
from tests.test_perk_questions import _chat, _turn

_TOMORROW = {"day_offset": 1, "slot": "morning"}


class _FlakyModel(FunctionModel):
    """Fails ``failures`` times, then answers like ``then``."""

    def __init__(self, failures: int, error: Exception | None = None, then=None) -> None:
        self.calls = 0

        async def _fn(messages, info):
            self.calls += 1
            if self.calls <= failures:
                if error is None:
                    await asyncio.sleep(30)
                raise error
            return then.function(messages, info)

        super().__init__(_fn)


def _server_error(status: int = 503) -> ModelHTTPError:
    return ModelHTTPError(status_code=status, model_name="m", body="secret detail")


@pytest.fixture(autouse=True)
def _no_retry_delay(monkeypatch):
    monkeypatch.setattr("app.agent.llm_agent._RETRY_DELAY_SECONDS", 0, raising=False)


async def _flags(session: AsyncSession, conv_id) -> list[dict]:
    rows = await session.execute(
        select(TimelineEvent.payload_masked).where(
            TimelineEvent.conversation_id == conv_id,
            TimelineEvent.event_type == "needs_attention",
        )
    )
    return list(rows.scalars())


@pytest.mark.parametrize("error", [_server_error(), _server_error(429), ConnectionError("x")])
async def test_one_transient_failure_is_retried(db_session: AsyncSession, error) -> None:
    model = _FlakyModel(1, error, then=_turn("propose_reattempt", reattempt=_TOMORROW))
    async with _chat(db_session) as chat:
        assert "2026-12-26" in await chat.say("tomorrow morning", model)
        assert model.calls == 2
        assert await _flags(db_session, chat.conv.id) == []


async def test_repeated_failure_gets_a_safe_reply_and_an_ops_flag(db_session: AsyncSession) -> None:
    model = _FlakyModel(9, _server_error())
    async with _chat(db_session) as chat:
        reply = await chat.say("tomorrow morning", model)
        assert "send it again" in reply
        assert model.calls == 2
        assert chat.conv.state == ConversationState.AWAITING_REPLY.value
        assert chat.writes() == []
        flags = await _flags(db_session, chat.conv.id)
        assert flags == [{"kind": "llm_failure", "error_type": "ModelHTTPError"}]

        # The chat isn't muted: the next message is handled normally.
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW))
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value


async def test_slow_model_is_cut_off(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.orch.settings = _make_settings(LLM_TIMEOUT_SECONDS=0.05)
        model = _FlakyModel(9)
        assert "send it again" in await asyncio.wait_for(chat.say("tomorrow", model), 5)
        assert model.calls == 2


async def test_rejected_request_is_not_retried(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        model = _FlakyModel(9, _server_error(401))
        assert "send it again" in await chat.say("tomorrow", model)
        assert model.calls == 1


async def test_unconfigured_model_gets_the_safe_reply(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        replies = await chat.orch.handle_customer_message(
            db_session, chat.conv.id, "tomorrow", chat.client, model_override=None
        )
        assert "send it again" in replies[0]


async def test_failure_keeps_the_open_confirmation(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW))
        reply = await chat.say("hmm is that before lunch", _FlakyModel(9, _server_error()))
        assert "send it again" in reply and "2026-12-26" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.conv.pending_action["slot"] == "morning"
        assert chat.writes() == []

        await chat.say("Yes")
        assert len(chat.writes()) == 1


async def test_failure_replies_in_the_customers_language(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say("मुझे बाद में चाहिए", _FlakyModel(9, _server_error()))
        assert "दोबारा भेज" in reply
