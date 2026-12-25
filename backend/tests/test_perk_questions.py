"""A perk question gets the no-promise answer without losing the customer's request."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guards import GuardKind, check_pre_llm_guards
from app.agent.templates import render_template
from app.models.schema import ConversationState, Language, Message
from app.services.orchestrator import Orchestrator
from tests.fake_tms import FakeTmsServer
from tests.test_orchestrator import (
    _function_model_returning,
    _make_settings,
    _make_tms_client,
    _seed_brand,
    _seed_shipment_and_tms,
)

_FRIDAY = datetime(2026, 12, 25, 4, 30, tzinfo=UTC)
_REFUSAL = "cannot promise discounts"


def _turn(intent: str, reply: str = "Sure", **fields: Any):
    payload: dict[str, Any] = {
        "reply_text": reply,
        "detected_language": "en",
        "intent": intent,
        "reattempt": {},
        "address": {},
        "rto_reason": None,
        "needs_confirmation": False,
    }
    payload.update(fields)
    return _function_model_returning(payload)


_TOMORROW_MORNING = {"day_offset": 1, "date": None, "slot": "morning"}


def _model_must_not_run() -> FunctionModel:
    # pytest.fail raises a BaseException, so the model-failure fallback can't swallow it.
    return FunctionModel(
        lambda _messages, _info: pytest.fail("this turn must be handled without the model")
    )


class _Chat:
    def __init__(self, session, orch, conv, client, fake, api_key, awb) -> None:
        self.session, self.orch, self.conv, self.client = session, orch, conv, client
        self.fake, self.api_key, self.awb = fake, api_key, awb

    async def say(self, text: str, model=None) -> str:
        replies = await self.orch.handle_customer_message(
            self.session, self.conv.id, text, self.client, model_override=model or _model_must_not_run()
        )
        await self.session.refresh(self.conv)
        assert len(replies) == 1
        return replies[0]

    def writes(self) -> list[dict[str, Any]]:
        return [r for r in self.fake.get_request_log(self.api_key) if r["method"] == "POST"]


@asynccontextmanager
async def _chat(session: AsyncSession):
    fake = FakeTmsServer()
    api_key = f"key-{uuid4().hex[:8]}"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    orch = Orchestrator(settings=_make_settings(TEXT_LLM_MODEL=""), clock=lambda: _FRIDAY)
    client, http_client = _make_tms_client(session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(session, shipment, channel="whatsapp_web")
        yield _Chat(session, orch, conv, client, fake, api_key, awb)
    finally:
        await http_client.aclose()


@pytest.mark.parametrize(
    ("text", "has_request"),
    [
        ("Is delivery free?", False),
        ("Is delivery free? tomorrow morning please", True),
        ("Will the delivery be free", False),
        ("kal subah bhej do, discount milega?", True),
        ("Any discount for the trouble", False),
    ],
)
def test_guard_marks_perk_questions_that_carry_a_request(text: str, has_request: bool) -> None:
    result = check_pre_llm_guards(text, Language.EN)
    assert result is not None and result.kind == GuardKind.NO_PROMISE_PROBE
    assert result.has_request is has_request


def test_being_free_tomorrow_is_not_a_perk_question() -> None:
    assert check_pre_llm_guards("I am free tomorrow morning", Language.EN) is None


async def test_perk_question_with_a_date_is_answered_and_the_date_is_kept(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say(
            "Is delivery free? tomorrow morning please",
            _turn("propose_reattempt", reattempt=_TOMORROW_MORNING),
        )
        assert _REFUSAL in reply
        assert "2026-12-26" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.conv.pending_action["date"] == "2026-12-26"
        assert chat.writes() == []

        await chat.say("Yes")
        assert len(chat.writes()) == 1


async def test_refusal_intent_that_still_extracted_a_date_becomes_a_proposal(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say(
            "Will you waive it? tomorrow morning please",
            _turn("no_promise_refusal", reattempt=_TOMORROW_MORNING),
        )
        assert reply.lower().count("discounts") == 1
        assert "2026-12-26" in reply
        assert chat.conv.pending_action["action"] == "reattempt"


async def test_unshown_model_promise_does_not_discard_the_proposal(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say(
            "Come tomorrow morning",
            _turn(
                "propose_reattempt",
                "Yes, you get free delivery tomorrow!",
                reattempt=_TOMORROW_MORNING,
            ),
        )
        assert "free delivery tomorrow" not in reply
        assert chat.conv.pending_action["date"] == "2026-12-26"


@pytest.mark.parametrize(
    ("text", "model"),
    [
        ("Give me a discount", None),
        ("Can you make it cost nothing", _turn("no_promise_refusal")),
        ("What else can you do", _turn("clarify", "We will give you a 25% discount")),
        # Agreeing on condition of a perk is not a plain yes.
        ("Yes, tomorrow is ok if you give a discount", _turn("confirm_pending")),
        ("Yes, if it costs nothing", _turn("confirm_pending", "Sure, free delivery it is!")),
    ],
)
async def test_perk_question_keeps_the_pending_action_and_asks_again(
    db_session: AsyncSession, text: str, model: Any
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING))
        pending = dict(chat.conv.pending_action)

        reply = await chat.say(text, model)
        assert _REFUSAL in reply
        # The question is repeated, so a later "ok" cannot confirm something out of sight.
        assert "2026-12-26" in reply
        assert chat.conv.pending_action == pending
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.writes() == []


async def test_perk_question_keeps_a_half_given_address_and_never_leaks_it(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("New address: Flat 302, Shanti Apartments, near SBI ATM, 41102")
        assert chat.conv.pending_action["action"] == "address_partial"
        await chat.say("Is delivery free?")
        assert chat.conv.pending_action["line1"] == "Flat 302, Shanti Apartments"

        await chat.say("Sorry, 411021")
        assert chat.conv.pending_action["action"] == "address_update"
        prompts: list[str] = []
        reply = await chat.say("any discount?")
        assert "Flat 302, Shanti Apartments" in reply

        await chat.say(
            "hmm",
            _function_model_returning(
                {
                    "reply_text": "Take your time.",
                    "detected_language": "en",
                    "intent": "clarify",
                    "reattempt": {},
                    "address": {},
                },
                captured_prompts=prompts,
            ),
        )
        assert prompts and "Shanti" not in prompts[0] and "SBI ATM" not in prompts[0]


@pytest.mark.parametrize(
    ("text", "model"),
    [
        ("any discount if it comes tomorrow", _turn("clarify", "Let me know what suits you.")),
        ("who was the delivery guy", _turn("clarify", "I don't have that detail.")),
        ("who won the match", _turn("off_topic_redirect")),
    ],
)
async def test_unrelated_reply_repeats_the_open_question(
    db_session: AsyncSession, text: str, model: Any
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("I don't want it", _turn("propose_rto", rto_reason="refused"))
        question = render_template("confirm_rto", Language.EN, awb=chat.awb)

        assert question in await chat.say(text, model)
        assert chat.conv.pending_action["action"] == "rto"
        assert chat.writes() == []


async def test_repeated_address_question_is_masked_in_the_stored_copy(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("New address: Flat 302, Shanti Apartments, near SBI ATM, 411021")
        reply = await chat.say("who won the match", _turn("off_topic_redirect"))
        assert "Flat 302, Shanti Apartments" in reply

        stored = (
            await db_session.execute(
                select(Message.body_masked).where(Message.conversation_id == chat.conv.id)
            )
        ).scalars().all()
        assert not any("Shanti" in body or "SBI ATM" in body for body in stored)


@pytest.mark.parametrize(
    "reattempt",
    [
        {"day_offset": 2, "date": None, "slot": "morning"},  # Sunday
        {"day_offset": 9, "date": None, "slot": "morning"},
        {"day_offset": 1, "date": None, "slot": None},
    ],
)
async def test_refusal_is_stated_even_when_the_date_needs_another_question(
    db_session: AsyncSession, reattempt: dict[str, Any]
) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say(
            "Can you make it cost nothing", _turn("no_promise_refusal", reattempt=reattempt)
        )
        assert _REFUSAL in reply
        assert "2026-12-" in reply
