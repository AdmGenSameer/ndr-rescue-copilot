"""Option A: names and spelled-out phone numbers typed by the customer never reach the LLM."""

import pytest

from app.agent.address_parser import parse_address_locally, redact_for_llm


@pytest.mark.parametrize(
    ("text", "forbidden", "kept"),
    [
        ("My name is Ravi Kumar", ["Ravi", "Kumar"], []),
        ("my name is ravi deliver tomorrow morning", ["ravi"], ["deliver tomorrow morning"]),
        ("my name is not Kavya, it is a wrong order", ["Kavya"], ["wrong order"]),
        ("Hi, this is Sunita speaking, come tomorrow", ["Sunita"], ["come tomorrow"]),
        ("I am Farhan, his brother. Come on Monday", ["Farhan"], ["his brother. Come on Monday"]),
        ("mera naam suresh hai, kal shaam bhej do", ["suresh"], ["hai, kal shaam bhej do"]),
        ("main Pooja bol rahi hoon, kal aana", ["Pooja"], ["bol rahi hoon, kal aana"]),
        ("मेरा नाम रवि शर्मा है, कल सुबह भेज दीजिए", ["रवि", "शर्मा"], ["है, कल सुबह भेज दीजिए"]),
        ("मेरा नाम कीर्ति।", ["कीर्ति", "ति"], []),
        ("मैं सुनीता बोल रही हूँ", ["सुनीता"], ["बोल रही हूँ"]),
        ("என் பெயர் கவிதா, நாளை காலை வாருங்கள்", ["கவிதா"], ["நாளை காலை வாருங்கள்"]),
        ("நான் முருகன் பேசுகிறேன்", ["முருகன்"], ["பேசுகிறேன்"]),
        ("Leave it with my neighbour Ramesh tomorrow", ["Ramesh"], ["neighbour", "tomorrow"]),
        ("give to neighbour ramesh in the evening", ["ramesh"], ["in the evening"]),
        ("my wife Anita will be home tomorrow", ["Anita"], ["wife", "will be home tomorrow"]),
        ("my brother's name is arjun", ["arjun"], ["brother"]),
        ("Please give it to Mahesh in the morning", ["Mahesh"], ["in the morning"]),
        ("padosi Dinesh ko de dena kal", ["Dinesh"], ["ko de dena kal"]),
        ("Dinesh ko de dena kal", ["Dinesh"], ["ko de dena kal"]),
        ("पड़ोसी रमेश को दे दीजिए", ["रमेश"], ["को दे दीजिए"]),
        ("பக்கத்து வீட்டு ரமேஷிடம் கொடுங்கள்", ["ரமேஷ"], ["கொடுங்கள்"]),
        ("Ask for Mr. Iyer at the gate", ["Iyer"], ["at the gate"]),
    ],
)
def test_names_are_masked_and_the_request_survives(
    text: str, forbidden: list[str], kept: list[str]
) -> None:
    for masked in (
        redact_for_llm(text),
        redact_for_llm(text, parsed_addr=parse_address_locally(text)),
    ):
        for token in forbidden:
            assert token not in masked, masked
        for token in kept:
            assert token in masked, masked


def test_name_after_a_stored_first_name_is_masked() -> None:
    assert "Reddy" not in redact_for_llm("My name is Kavya Reddy", customer_name="Kavya Sharma")


@pytest.mark.parametrize(
    "text",
    [
        "I am travelling, deliver tomorrow evening",
        "I am Not at home today",
        "This is not my order",
        "This is Wrong",
        "my name is wrong on the parcel",
        "leave with my neighbour tomorrow",
        "neighbour ko de dena",
        "My brother will take it in the evening",
        "Give it to security",
        "Give it to Security tomorrow",
        "Call me before coming",
        "Call Me After 5",
        "main ghar se bol raha hoon",
        "kal ko de dena",
        "Usko de dena",
        "He will collect it tomorrow",
        "मेरा भाई घर पर रहेगा, कल भेज दीजिए",
        "पड़ोसी को दे दीजिए",
        "பக்கத்து வீட்டில் கொடுங்கள்",
        "What is your name?",
        "Yes, tomorrow morning or day after tomorrow",
        "pincode is five six zero zero three eight",
        "ek do din baad aana",
        "2026-12-26 or 2026-12-28",
    ],
)
def test_messages_without_a_name_or_phone_are_unchanged(text: str) -> None:
    assert redact_for_llm(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "call nine eight seven six five four three two one zero after 5",
        "call nine eight double seven five four three two one zero after 5",
        "call 98 seven six five 43 two one zero after 5",
        "call 9 8 7 6 5 4 3 2 1 0 after 5",
        "call 98 76 54 32 10 after 5",
        "call nau aath saat chhe paanch char teen do ek zero after 5",
        "call नौ आठ सात छह पांच चार तीन दो एक शून्य after 5",
        "call ९८७६५४३२१० after 5",
        "call ஒன்பது எட்டு ஏழு ஆறு ஐந்து நான்கு மூன்று இரண்டு ஒன்று பூஜ்யம் after 5",
    ],
)
def test_spelled_out_and_spaced_phone_numbers_are_masked(text: str) -> None:
    assert redact_for_llm(text) == "call [PHONE] after 5"
