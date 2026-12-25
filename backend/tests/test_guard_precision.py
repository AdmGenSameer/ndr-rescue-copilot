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
        "stop bhejna band karo",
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
