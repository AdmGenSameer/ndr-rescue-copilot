"""When the TMS can't check a pincode we say so and keep the address, instead of rejecting it."""

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.templates import render_template
from app.models.schema import ConversationState, Language, TimelineEvent
from tests.test_perk_questions import _chat, _turn

_ADDRESS = "New address: Flat 7 Lotus Residency, near Clock Tower, pincode 411021"


async def _events(session: AsyncSession, conv_id) -> list[tuple[str, dict]]:
    rows = await session.execute(
        select(TimelineEvent.event_type, TimelineEvent.payload_masked).where(
            TimelineEvent.conversation_id == conv_id
        )
    )
    return [(kind, payload) for kind, payload in rows]


def _outage(chat) -> None:
    chat.fake.fail_next_5xx(chat.client.max_retries + 1, status_code=503)


async def test_outage_keeps_the_address_and_yes_checks_again(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        _outage(chat)
        reply = await chat.say(_ADDRESS)
        assert "couldn't check pincode 411021" in reply
        assert "valid" not in reply
        assert chat.conv.state == ConversationState.AWAITING_REPLY.value
        held = chat.conv.pending_action
        assert "Flat 7" in held["line1"] and held["pincode"] == "411021"
        assert held["clarify_attempts"] == 0

        events = await _events(db_session, chat.conv.id)
        assert not any(kind == "pincode_checked" for kind, _ in events)
        flags = [payload for kind, payload in events if kind == "needs_attention"]
        assert flags == [
            {
                "kind": "pincode_check_failed",
                "pincode": "411021",
                "error_type": "TmsRetryableError",
            }
        ]

        # The first yes only repeats the check; the address still needs its own confirmation.
        reply = await chat.say("Yes")
        assert "Flat 7" in reply and "411021" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.writes() == []

        await chat.say("Yes")
        assert len(chat.writes()) == 1
        remote = chat.fake.get_shipment_state(chat.api_key, chat.awb)
        assert remote["pincode"] == "411021"


async def test_outage_can_repeat_without_losing_the_address(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        for text in (_ADDRESS, "Yes", "Yes"):
            _outage(chat)
            assert "couldn't check" in await chat.say(text)
        assert "Flat 7" in chat.conv.pending_action["line1"]
        assert chat.conv.state == ConversationState.AWAITING_REPLY.value
        assert "Flat 7" in await chat.say("Yes")


@pytest.mark.parametrize("intent", ["propose_address_update", "confirm_pending"])
async def test_free_text_retry_also_checks_again(db_session: AsyncSession, intent: str) -> None:
    async with _chat(db_session) as chat:
        _outage(chat)
        await chat.say(_ADDRESS)
        reply = await chat.say("can you try that once more", _turn(intent))
        assert "Flat 7" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value


async def test_corrected_pincode_after_an_outage_is_used(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        _outage(chat)
        await chat.say(_ADDRESS)
        reply = await chat.say("Sorry, pincode is 560038")
        assert "560038" in reply and "Flat 7" in reply


async def test_no_after_an_outage_drops_the_address(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        _outage(chat)
        await chat.say(_ADDRESS)
        await chat.say("No")
        assert chat.conv.pending_action is None


async def test_recheck_that_says_unserviceable_rejects_the_pincode(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        _outage(chat)
        await chat.say(_ADDRESS)
        chat.fake.seed_pincode("411021", serviceable=False)
        reply = await chat.say("Yes")
        assert "doesn't seem valid or serviceable" in reply
        assert "Flat 7" in chat.conv.pending_action["line1"]


async def test_pincode_the_tms_does_not_know_is_rejected(
    db_session: AsyncSession, monkeypatch
) -> None:
    async with _chat(db_session) as chat:
        original = chat.client._client.request

        async def _not_found(method, url, **kwargs):
            if "/pincodes/" in str(url):
                return httpx.Response(404, json={"error": {"code": "NOT_FOUND", "message": "x"}})
            return await original(method, url, **kwargs)

        monkeypatch.setattr(chat.client._client, "request", _not_found)
        assert "doesn't seem valid or serviceable" in await chat.say(_ADDRESS)


@pytest.mark.parametrize(
    ("language", "yes"),
    [
        (Language.EN, "Yes"),
        (Language.HINGLISH, "Haan"),
        (Language.HI, "हाँ"),
        (Language.TA, "ஆம்"),
    ],
)
def test_reply_names_the_word_that_checks_again(language: Language, yes: str) -> None:
    text = render_template("pincode_check_failed", language, pincode="411021")
    assert yes in text and "411021" in text
