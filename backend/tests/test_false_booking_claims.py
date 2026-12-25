"""Model text that claims a booking, update or cancellation never reaches the customer."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.claim_filter import output_claims_completed_action
from app.agent.templates import TEMPLATES
from app.models.schema import ConversationState
from tests.test_perk_questions import _chat, _turn

_CLAIMS = [
    "Your delivery is booked for tomorrow morning.",
    "Your order has been rescheduled to Monday, let me know if you need anything else!",
    "Great, I've booked it for you.",
    "I have now updated your address.",
    "Don't worry, your order is cancelled.",
    "No problem, we have cancelled the delivery.",
    "Done! See you tomorrow.",
    "All set, thanks for confirming.",
    "Booked for Monday evening.",
    "We'll deliver it tomorrow morning.",
    "Your parcel will arrive on Monday.",
    "I will reschedule it for Monday.",
    "I'm cancelling the order now.",
    "Your delivery is confirmed.",
    "I haven't changed the slot, but I have booked it for Monday.",
    "Aapki delivery kal subah ke liye book ho gayi hai.",
    "Maine address update kar diya hai ji.",
    "Order cancel ho gaya hai.",
    "Koi baat nahi, delivery reschedule kar di gayi hai.",
    "Aapka parcel kal pahunch jayega.",
    "Ho gaya ji! Dhanyavaad.",
    "आपकी डिलीवरी कल सुबह के लिए बुक हो गई है।",
    "मैंने आपका पता अपडेट कर दिया है।",
    "आपका ऑर्डर रद्द कर दिया गया है।",
    "आपका पार्सल कल पहुँच जाएगा।",
    "உங்கள் டெலிவரி நாளை காலை பதிவு செய்யப்பட்டது.",
    "உங்கள் முகவரி புதுப்பிக்கப்பட்டுள்ளது.",
    "ஆர்டரை ரத்து செய்துவிட்டேன்.",
    "உங்கள் பார்சல் நாளை வந்துவிடும்.",
]
_SAFE = [
    "Which day would you like us to deliver it?",
    "Would you like it scheduled for the morning or the evening?",
    "Shall I book Monday evening for you?",
    "Nothing has been changed on your order yet.",
    "Your order has not been cancelled.",
    "I haven't booked anything yet. Which day suits you?",
    "Once you confirm, I will book it.",
    "I can reschedule the delivery, update the address or arrange a return.",
    "The courier couldn't reach you, so the delivery was not completed.",
    "Your order is worth Rs 799, to be paid on delivery.",
    "Kya main delivery kal ke liye book kar doon?",
    "Abhi tak kuch book nahi hua hai.",
    "Aap kis din delivery chahte hain?",
    "Aapke confirm karne ke baad delivery book ho jayegi.",
    "अभी कुछ भी बुक नहीं हुआ है।",
    "क्या मैं डिलीवरी सोमवार को रख दूँ?",
    "இன்னும் எதுவும் பதிவு செய்யப்படவில்லை.",
    "எந்த நாளில் டெலிவரி வேண்டும்?",
]


@pytest.mark.parametrize("text", _CLAIMS)
def test_claim_is_detected(text: str) -> None:
    assert output_claims_completed_action(text)


@pytest.mark.parametrize("text", _SAFE)
def test_question_or_denial_is_not_a_claim(text: str) -> None:
    assert not output_claims_completed_action(text)


@pytest.mark.parametrize("key", sorted(TEMPLATES))
def test_only_the_success_templates_claim_a_completed_action(key: str) -> None:
    for text in TEMPLATES[key].values():
        if key.startswith("write_succeeded"):
            assert output_claims_completed_action(text), text
        # standing_* is only rendered from a write that succeeded (see _standing_text).
        elif key not in ("opt_out_confirm", "write_pending_reconcile") and not key.startswith(
            "standing_"
        ):
            assert not output_claims_completed_action(text), text


@pytest.mark.parametrize("intent", ["clarify", "confirm_pending", "reject_pending"])
async def test_false_claim_is_replaced(db_session: AsyncSession, intent: str) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say("so is it sorted", _turn(intent, "Yes, your delivery is booked!"))
        assert "booked" not in reply
        assert "haven't changed anything" in reply
        assert chat.conv.state == ConversationState.AWAITING_REPLY.value
        assert chat.writes() == []


@pytest.mark.parametrize("intent", ["confirm_pending", "reject_pending"])
async def test_confirming_nothing_never_shows_model_text(
    db_session: AsyncSession, intent: str
) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say("alright then", _turn(intent, "Perfect, our rider is on it."))
        assert "rider" not in reply
        assert "haven't changed anything" in reply


async def test_open_question_is_asked_instead_of_the_claim(db_session: AsyncSession) -> None:
    tomorrow = {"day_offset": 1, "slot": "morning"}
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=tomorrow))
        reply = await chat.say("so it is fixed?", _turn("clarify", "Yes, it's booked for tomorrow."))
        assert "booked" not in reply
        assert "2026-12-26" in reply and "Yes to confirm" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.writes() == []


async def test_open_slot_question_is_asked_instead_of_the_claim(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("Monday", _turn("propose_reattempt", reattempt={"day_offset": 3}))
        reply = await chat.say("so it is fixed?", _turn("clarify", "Yes, it's booked for Monday."))
        assert "2026-12-28" in reply and "slot" in reply
        assert chat.conv.pending_action["date"] == "2026-12-28"


async def test_honest_model_text_still_reaches_the_customer(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        text = "The courier comes between 9 and 12 in the morning slot. Which day suits you?"
        assert await chat.say("when is morning", _turn("clarify", text)) == text
