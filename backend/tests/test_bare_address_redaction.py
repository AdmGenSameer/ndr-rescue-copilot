"""A house number and locality with no comma, label or landmark is still an address."""

import pytest

from app.agent.address_parser import parse_address_locally, redact_for_llm


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("पार्सल 5 आदर्श नगर 226004 पर भेजिए", "आदर्श"),
        ("முகவரி மாத்துங்க 8 பாரதி நகர் 60001", "பாரதி"),
        # No pincode at all.
        ("5 आदर्श नगर भेज दो", "आदर्श"),
        ("8 பாரதி நகர் அனுப்புங்க", "பாரதி"),
        ("12 Sadar Chowk bhej do", "Sadar"),
        ("parcel 4 Moti Bagh pe lana", "Moti"),
    ],
)
def test_bare_address_never_reaches_the_prompt(text: str, secret: str) -> None:
    redacted = redact_for_llm(text, parsed_addr=parse_address_locally(text))
    assert secret not in redacted, redacted


@pytest.mark.parametrize("text", ["पार्सल 5 आदर्श नगर 226004 पर भेजिए", "8 பாரதி நகர் 600017"])
def test_street_and_pincode_are_parsed_as_an_address(text: str) -> None:
    parsed = parse_address_locally(text)
    assert parsed.has_address_intent and parsed.line1 and parsed.pincode


@pytest.mark.parametrize(
    "text",
    ["कल सुबह 10 बजे आना", "2 din baad bhejna", "நாளைக்கு 10 மணிக்கு வாங்க", "deliver after 5 pm"],
)
def test_times_are_left_alone(text: str) -> None:
    assert redact_for_llm(text, parsed_addr=parse_address_locally(text)) == text
