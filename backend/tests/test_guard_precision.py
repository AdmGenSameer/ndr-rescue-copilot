"""Guards decide alone only on unambiguous messages; everything else goes to the LLM."""

import pytest

from app.agent.guards import GuardKind, check_pre_llm_guards
from app.models.schema import Language


def _kind(text: str) -> GuardKind | None:
    result = check_pre_llm_guards(text, Language.EN)
    return result.kind if result else None


@pytest.mark.parametrize(
    "text",
    [
        "Do not send it, I don't want it anymore",
        "Don't send it tomorrow, send it on Monday",
        "Stop, deliver it tomorrow instead",
        "Stop sending it to the old place",
        "Please stop calling me, just deliver tomorrow evening",
        "Don't text my husband, he is travelling",
        "mujhe mat bhejo, nahi chahiye",
        "parcel bhejna band karo, mujhe nahi chahiye",
        "mera whatsapp band tha, kal bhej do",
        "sorry message band hai mere phone mein",
        "मेरा मैसेज बंद था, कल भेज दीजिए",
        "डिलीवरी मत रोको, कल भेजो",
        "பார்சலை அனுப்ப வேண்டாம்",
        # Describing the past is not a request to us.
        "maine whatsapp band kar diya tha, kal bhej do",
        "whatsapp band karke so gaya tha, kal aana",
        "maine message band kar rakha hai",
        "sorry, message na kar paya, kal bhej do",
        "मैसेज बंद कर दिया था, कल भेज दीजिए",
        "मैसेज न कर पाया, कल भेज दीजिए",
    ],
)
def test_delivery_instructions_are_not_opt_outs(text: str) -> None:
    assert _kind(text) != GuardKind.OPT_OUT


@pytest.mark.parametrize(
    "text",
    [
        "STOP",
        "stop!!",
        "Stop stop stop",
        "STOP 🙏",
        "stop karo",
        "स्टॉप",
        "ஸ்டாப்",
        "STOP, give me a discount",
        "Stop harassing me",
        "Stop calling me",
        "Don’t message me",
        "dont text me again",
        "Do not contact me anymore",
        "Stop messaging me, deliver tomorrow",
        "I don't want these messages",
        "Please stop sending me these messages",
        "message mat karo",
        "mujhe msg mat karna",
        "message na bhejein",
        "ye messages band karo",
        "message nahi chahiye",
        "ab bhejna band karo",
        "message band kar do",
        "sms band kar dijiye",
        "message na karo",
        "मैसेज बंद कर दो",
        "मैसेज न भेजें",
        "मुझे मैसेज मत करो",
        "मैसेज मत भेजो",
        "मुझसे संपर्क मत करो",
        "मुझे मैसेज नहीं चाहिए",
        "मैसेज भेजना बंद कीजिए",
        "மெசேஜ் பண்ணாதீங்க",
        "எனக்கு செய்தி அனுப்பாதீர்கள்",
        "மெசேஜ் அனுப்புவதை நிறுத்துங்கள்",
        "நிறுத்துங்கள்",
    ],
)
def test_explicit_stop_requests_opt_out_by_rule(text: str) -> None:
    assert _kind(text) == GuardKind.OPT_OUT


@pytest.mark.parametrize(
    "text",
    [
        "The delivery boy was harassing me, please send tomorrow morning",
        "My phone is bekar, that is why I missed you. Deliver tomorrow evening",
        "pagal traffic tha",
        "mera phone bekar hai",
        "delivery boy pagal tha",
        "Your delivery boy is an idiot",
        "The watchman told him to shut up",
        "घर पर कुत्ता है, मेरा फ़ोन बेकार है",
        "You idiots, deliver it tomorrow morning",
        "worst service, cancel my order",
        "Oh shit I forgot about it",
        "main pagal ho gaya tha traffic mein",
        "என் போன் வேஸ்ட்",
    ],
)
def test_complaints_and_requests_do_not_close_the_chat(text: str) -> None:
    assert _kind(text) != GuardKind.ABUSE_CLOSE


@pytest.mark.parametrize(
    "text",
    [
        "You people are pathetic",
        "You are all scammers",
        "idiots",
        "Bloody idiots!!",
        "Go to hell",
        "Fuck off",
        "Your company is bekaar",
        "tum log pagal ho",
        "Pagal ho kya",
        "faltu company",
        "dimaag mat khao",
        "परेशान मत करो।",
        "आप लोग पागल हो",
        "घटिया कंपनी",
        "தொல்லை செய்யாதீர்கள்",
        "நீங்கள் முட்டாள்",
        "வாயை மூடு",
    ],
)
def test_insults_aimed_at_us_close_the_chat(text: str) -> None:
    assert _kind(text) == GuardKind.ABUSE_CLOSE


@pytest.mark.parametrize(
    "text",
    [
        "haan ji sahi hai",
        "yes thank you",
        "Yes, that's correct",
        "yes please confirm",
        "ok thanks",
        "Theek hai bhaiya",
        "yes sir 🙏",
        "👍",
        "👍🏽👍🏽",
        "👍️",
        "yes 👍",
        "हाँ जी",
        "हां जी, सही है।",
        "जी हाँ धन्यवाद",
        "ஆம், சரியானது",
        "சரி நன்றி",
    ],
)
def test_plain_yes_variants_confirm_locally(text: str) -> None:
    assert _kind(text) == GuardKind.CONFIRM_YES


@pytest.mark.parametrize(
    "text",
    [
        "yes but in the evening",
        "yes, tomorrow evening",
        "Yes?",
        "ok, confirm?",
        "yes no",
        "haan sahi nahi hai",
        "cancel kar do",
        "ha ha",
        "ha ha ha",
        "thank you",
        "thanks ji",
        "🙏",
        "please",
        "ok wait",
        "👍👎",
        "ஆம் ஆனால் மாலை",
    ],
)
def test_qualified_or_unclear_replies_do_not_confirm(text: str) -> None:
    assert _kind(text) != GuardKind.CONFIRM_YES


@pytest.mark.parametrize("text", ["don't confirm", "No, that's wrong", "👎"])
def test_plain_no_variants_reject_locally(text: str) -> None:
    assert _kind(text) == GuardKind.CONFIRM_NO
