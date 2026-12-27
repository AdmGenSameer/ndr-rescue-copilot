"""One message with both a time and an address: neither is lost, and the street stays clean."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent import parse_address_locally
from app.agent.delivery_time import split_delivery_time
from app.models.schema import ConversationState
from tests.test_perk_questions import _TOMORROW_MORNING, _chat, _turn
from tests.test_switching_requests import _assert_both_written, _propose, _tms

_SATURDAY, _MONDAY = "2026-12-26", "2026-12-28"
_MON, _SAT, _SUN = 0, 5, 6


@pytest.mark.parametrize(
    ("text", "line1", "landmark", "day", "slot"),
    [
        ("Flat 12, Rose Street, 411021, please deliver Monday morning", "Flat 12, Rose Street", None, ("weekday", _MON), "morning"),
        ("Please deliver Monday morning to Flat 12, Rose Street, 411021", "Flat 12, Rose Street", None, ("weekday", _MON), "morning"),
        ("Deliver it tomorrow evening at Flat 12, Rose Street, near City Mall, 411021", "Flat 12, Rose Street", "City Mall", ("offset", 1), "evening"),
        ("New address: Flat 12, Rose Street, near City Mall, 411021. Deliver on Monday", "Flat 12, Rose Street", "City Mall", ("weekday", _MON), None),
        ("Flat 12, Rose Street, near City Mall 411021 day after tomorrow", "Flat 12, Rose Street", "City Mall", ("offset", 2), None),
        ("Flat 12, Rose Street, 411021, Monday subah bhej dena", "Flat 12, Rose Street", None, ("weekday", _MON), "morning"),
        ("mera naya address Flat 12, Rose Street, 411021 hai, kal shaam ko bhej do", "Flat 12, Rose Street", None, ("offset", 1), "evening"),
        ("फ्लैट 12, रोज़ स्ट्रीट, 411021, सोमवार सुबह भेज दीजिए", "फ्लैट 12, रोज़ स्ट्रीट", None, ("weekday", _MON), "morning"),
        ("பிளாட் 12, ரோஸ் தெரு, 411021, திங்கட்கிழமை காலை அனுப்புங்கள்", "பிளாட் 12, ரோஸ் தெரு", None, ("weekday", _MON), "morning"),
        ("Flat 12, Rose Street, 411021. naalaikku kaalaila vaanga", "Flat 12, Rose Street", None, ("offset", 1), "morning"),
        ("Flat 12, Rose Street, 411021, naalai marunaal maalai anuppunga", "Flat 12, Rose Street", None, ("offset", 2), "evening"),
        ("Thingal kizhamai madhiyam anuppunga, Flat 12, Rose Street, 411021", "Flat 12, Rose Street", None, ("weekday", _MON), "afternoon"),
        ("பிளாட் 12, ரோஸ் தெரு, 411021, நாளைக்கு சாயங்காலம் வாங்க", "பிளாட் 12, ரோஸ் தெரு", None, ("offset", 1), "evening"),
    ],
)
def test_time_words_are_cut_out_of_the_address(text, line1, landmark, day, slot) -> None:
    parsed = parse_address_locally(text)
    assert (parsed.line1, parsed.landmark, parsed.pincode) == (line1, landmark, "411021")
    _, said = split_delivery_time(text)
    assert said is not None and (said.day, said.slot) == (day, slot)


@pytest.mark.parametrize(
    "line1",
    [
        "12, Morning Star Apartments, Rose Street",
        "4, Sunday Market Road",
        "Flat 3, Evening Heights, Friday Bazaar Lane",
        "7, Kal Bhairav Road",
        "B-2, Today Residency, Send Nagar",
        "5, Malai Kovil Street",
        "9, Velli Theru",
        "3, Kaalai Amman Nagar",
    ],
)
def test_street_names_with_such_words_are_kept(line1: str) -> None:
    text = f"New address: {line1}, 411021"
    assert parse_address_locally(text).line1 == line1
    assert split_delivery_time(text) == (text, None)


@pytest.mark.parametrize(
    ("text", "line1", "day", "slot"),
    [
        ("Please deliver to Morning Star Apartments, Rose Street, 560038", "Morning Star Apartments, Rose Street", None, None),
        ("Send it to Sunday Market Road, 560038", "Sunday Market Road", None, None),
        ("Deliver Monday to Morning Star Apartments, Rose Street, 560038", "Morning Star Apartments, Rose Street", ("weekday", _MON), None),
        ("Deliver tomorrow evening at Sunday Market Road, 560038", "Sunday Market Road", ("offset", 1), "evening"),
        ("Please reschedule to Monday Flat 12, Rose Street, 560038", None, ("weekday", _MON), None),
        ("Reschedule to Monday morning Rose Street, 560038", None, ("weekday", _MON), "morning"),
    ],
)
def test_a_place_named_after_to_keeps_its_first_word(text, line1, day, slot) -> None:
    rest, said = split_delivery_time(text)
    assert ((said.day, said.slot) if said else (None, None)) == (day, slot)
    if line1 is not None:
        assert line1 in rest
        assert line1 in parse_address_locally(text).line1


def test_two_different_days_are_not_guessed() -> None:
    _, said = split_delivery_time("Flat 12, Rose Street, 411021, send tomorrow, send Monday")
    assert said is None or said.day is None


async def test_address_and_time_in_one_message(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        reply = await chat.say("Please deliver tomorrow morning to Flat 12, Rose Street, near City Mall, 411021")
        assert "Rose Street" in reply and "tomorrow" not in reply
        assert _SATURDAY in await chat.say("Yes")
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_a_sunday_said_with_the_address_gets_an_offer(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say("Flat 12, Rose Street, 411021, please deliver Sunday morning")
        reply = await chat.say("Yes")
        assert _MONDAY in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value


async def test_time_with_a_wish_to_change_the_address(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        reply = await chat.say(
            "tomorrow morning, and I live somewhere else now",
            _turn("propose_reattempt", reattempt=_TOMORROW_MORNING, also_change_address=True),
        )
        assert _SATURDAY in reply and "address" in reply
        assert "pincode" in await chat.say("Yes")
        await chat.say("Flat 12, Rose Street, near City Mall, 411021")
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_address_wish_with_a_time_keeps_the_time(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(
            "I need another address, come tomorrow morning",
            _turn("propose_address_update", reattempt=_TOMORROW_MORNING),
        )
        await chat.say("Flat 12, Rose Street, near City Mall, 411021")
        assert _SATURDAY in await chat.say("Yes")
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_no_extra_address_question_without_the_wish(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _propose(**_TOMORROW_MORNING))
        await chat.say("Yes")
        assert chat.conv.state == ConversationState.RESOLVED.value
        assert _tms(chat)["next_attempt"]["date"] == _SATURDAY


async def test_an_address_does_not_switch_a_hinglish_chat_to_english(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        chat.conv.language = "hinglish"
        await db_session.commit()
        await chat.say("Flat 12, Rose Street, near City Mall, 411021")
        assert chat.conv.language == "hinglish"


@pytest.mark.parametrize("language", ["hi", "ta"])
@pytest.mark.parametrize(
    ("text", "switches"),
    [
        ("Flat 12, Rose Street, near City Mall, 411021", False),
        ("new address Flat 12, Rose Street, 411021", False),
        ("Please send it to my office, Flat 12, Rose Street, 411021", True),
    ],
)
async def test_only_an_english_sentence_switches_a_hindi_or_tamil_chat(
    db_session: AsyncSession, language: str, text: str, switches: bool
) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        chat.conv.language = language
        await db_session.commit()
        await chat.say(text)
        assert chat.conv.language == ("en" if switches else language)


async def test_romanised_tamil_time_with_an_address_is_kept(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say("Flat 12, Rose Street, near City Mall, 411021. naalaikku kaalaila vaanga")
        assert chat.conv.language == "ta"
        assert _SATURDAY in await chat.say("Yes")
        await chat.say("Yes")
        _assert_both_written(chat)
