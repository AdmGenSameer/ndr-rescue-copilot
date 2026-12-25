"""Tests for Task 5 Option A parsers, PII redaction, validators, guards, and templates."""

from datetime import date, datetime, timezone

import pytest

from app.agent.address_parser import ParsedAddress, parse_address_locally, redact_for_llm
from app.agent.guards import GuardKind, check_pre_llm_guards, output_promises_prohibited_perk
from app.agent.language import detect_language, initial_language_for_shipment
from app.agent.templates import TEMPLATES, render_template
from app.agent.validators import (
    is_valid_pincode_format,
    resolve_reattempt_date,
    suggest_valid_reattempt_date,
    validate_slot,
)
from app.models.schema import Language


def test_city_language_fallback_when_preferred_language_is_null() -> None:
    # Exact dataset city -> language mapping when preferred_language is None/empty
    assert initial_language_for_shipment(None, "Chennai") == Language.TA
    assert initial_language_for_shipment(None, "Coimbatore") == Language.TA
    assert initial_language_for_shipment("", "Delhi") == Language.HI
    assert initial_language_for_shipment(None, "Jaipur") == Language.HI
    assert initial_language_for_shipment(None, "Lucknow") == Language.HI
    assert initial_language_for_shipment(None, "Mumbai") == Language.HI
    assert initial_language_for_shipment(None, "Patna") == Language.HI
    assert initial_language_for_shipment(None, "Bengaluru") == Language.EN
    assert initial_language_for_shipment(None, "Hyderabad") == Language.EN
    assert initial_language_for_shipment(None, "Pune") == Language.EN

    # Common aliases and whitespace/case normalization
    assert initial_language_for_shipment(None, "  bangalore ") == Language.EN
    assert initial_language_for_shipment(None, "Madras") == Language.TA
    assert initial_language_for_shipment(None, "New Delhi") == Language.HI

    # Unknown city defaults cleanly to English
    assert initial_language_for_shipment(None, "UnknownCity") == Language.EN

    # Explicit preferred_language takes precedence over city
    assert initial_language_for_shipment("hinglish", "Chennai") == Language.HINGLISH
    assert initial_language_for_shipment("hi", "Bengaluru") == Language.HI
    assert initial_language_for_shipment("ta", "Mumbai") == Language.TA
    assert initial_language_for_shipment("en", "Jaipur") == Language.EN

    # Dynamic language detection & fallback preservation on short neutral replies
    assert detect_language("पता गलत है", Language.EN) == Language.HI
    assert detect_language("முகவரி தவறு", Language.EN) == Language.TA
    assert detect_language("Address galat hai, kal bhej do", Language.EN) == Language.HINGLISH
    assert detect_language("Sorry, 411021 hai", Language.EN) == Language.HINGLISH
    assert detect_language("I was travelling, deliver tomorrow evening", Language.HI) == Language.EN
    assert detect_language("yes", Language.TA) == Language.TA
    assert detect_language("ok", Language.HI) == Language.HI
    assert detect_language("1", Language.HINGLISH) == Language.HINGLISH
    assert detect_language("STOP", Language.TA) == Language.TA
    assert detect_language("411021", Language.HI) == Language.HI
    assert detect_language("Yes, correct", Language.HINGLISH) == Language.HINGLISH
    assert detect_language("Sorry, 400021", Language.HINGLISH) == Language.HINGLISH


def test_sunday_rollover_and_ist_midnight_boundary() -> None:
    # 2026-12-26T20:00Z is 2026-12-27T01:30+05:30 (IST Sunday!)
    ist_sunday_after_midnight = datetime(2026, 12, 26, 20, 0, tzinfo=timezone.utc)

    # day_offset=0 -> 2026-12-27 (Sunday in IST) MUST be rejected with Monday suggestion
    resolved_today, err_today = resolve_reattempt_date(0, None, now_utc=ist_sunday_after_midnight)
    assert resolved_today is None
    assert err_today is not None
    assert "sunday" in err_today.lower()
    assert "2026-12-28" in err_today

    # day_offset=1 -> 2026-12-28 (Monday in IST) MUST be accepted!
    resolved_tomorrow, err_tomorrow = resolve_reattempt_date(1, None, now_utc=ist_sunday_after_midnight)
    assert resolved_tomorrow == date(2026, 12, 28)
    assert err_tomorrow is None

    # Saturday daytime in IST: 2026-12-26T10:00Z = 2026-12-26T15:30+05:30 (Saturday)
    ist_saturday = datetime(2026, 12, 26, 10, 0, tzinfo=timezone.utc)
    resolved_sat_plus1, err_sat_plus1 = resolve_reattempt_date(1, None, now_utc=ist_saturday)
    assert resolved_sat_plus1 is None
    assert err_sat_plus1 is not None
    assert "sunday" in err_sat_plus1.lower()
    assert "2026-12-28" in err_sat_plus1

    # Friday daytime in IST: day_offset=2 ("parso") lands on Sunday -> suggest Monday 2026-12-28
    ist_friday = datetime(2026, 12, 25, 10, 0, tzinfo=timezone.utc)
    resolved_fri_plus2, err_fri_plus2 = resolve_reattempt_date(2, None, now_utc=ist_friday)
    assert resolved_fri_plus2 is None
    assert err_fri_plus2 is not None
    assert "2026-12-28" in err_fri_plus2

    # Thursday IST: day_offset=3 lands on Sunday (at upper boundary) -> suggest Saturday 2026-12-26
    ist_thursday = datetime(2026, 12, 24, 10, 0, tzinfo=timezone.utc)
    assert suggest_valid_reattempt_date(date(2026, 12, 27), date(2026, 12, 24)) == date(2026, 12, 26)
    resolved_thu_plus3, err_thu_plus3 = resolve_reattempt_date(3, None, now_utc=ist_thursday)
    assert resolved_thu_plus3 is None
    assert err_thu_plus3 is not None
    assert "2026-12-26" in err_thu_plus3

    # Out of range (past and > +3 days) and explicit_date Sunday
    resolved_past, err_past = resolve_reattempt_date(None, "2026-12-23", now_utc=ist_thursday)
    assert resolved_past is None
    assert err_past is not None and "out_of_range" in err_past

    resolved_far, err_far = resolve_reattempt_date(4, None, now_utc=ist_thursday)
    assert resolved_far is None
    assert err_far is not None and "out_of_range" in err_far

    resolved_bad_fmt, err_bad_fmt = resolve_reattempt_date(None, "25-12-2026", now_utc=ist_thursday)
    assert resolved_bad_fmt is None
    assert err_bad_fmt is not None

    # Valid explicit date & pincode/slot helpers
    resolved_valid, err_valid = resolve_reattempt_date(None, "2026-12-26", now_utc=ist_thursday)
    assert resolved_valid == date(2026, 12, 26)
    assert err_valid is None

    assert is_valid_pincode_format("560038") is True
    assert is_valid_pincode_format("41102") is False
    assert is_valid_pincode_format("5600389") is False
    assert is_valid_pincode_format("56003a") is False
    assert is_valid_pincode_format("५६००३८") is False
    assert is_valid_pincode_format(None) is False
    assert is_valid_pincode_format("560038\n") is False

    assert validate_slot("Morning") == "morning"
    assert validate_slot(" afternoon ") == "afternoon"
    assert validate_slot("EVENING") == "evening"
    assert validate_slot("night") is None
    assert validate_slot(None) is None


def test_parse_address_multilingual_and_followup_pincode_correction() -> None:
    # English with "near" and labeled pincode
    en_parsed = parse_address_locally(
        "The address is wrong. It is Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038"
    )
    assert en_parsed.has_address_intent is True
    assert en_parsed.line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert en_parsed.landmark == "SBI ATM"
    assert en_parsed.pincode == "560038"
    assert en_parsed.invalid_pincode is None

    # English with "landmark" and unlabeled trailing malformed 5-digit pincode
    en_bad = parse_address_locally(
        "House no is missing. Full address: B-17, Green Park Extension, opposite Apollo Hospital, 40002"
    )
    assert en_bad.has_address_intent is True
    assert en_bad.line1 == "B-17, Green Park Extension"
    assert en_bad.landmark == "Apollo Hospital"
    assert en_bad.pincode is None
    assert en_bad.invalid_pincode == "40002"

    # Follow-up standalone pincode correction preserves line1 and landmark
    en_followup = parse_address_locally("Sorry, it is 400021", existing_partial=en_bad.to_partial_dict())
    assert en_followup.has_address_intent is True
    assert en_followup.line1 == "B-17, Green Park Extension"
    assert en_followup.landmark == "Apollo Hospital"
    assert en_followup.pincode == "400021"
    assert en_followup.invalid_pincode is None

    # Hinglish with "ke paas" + malformed 5-digit pincode -> follow-up correction
    hg_bad = parse_address_locally(
        "Address galat hai. Flat 302, Shanti Apartments, Sector 21, Reliance Fresh ke paas, pincode 41102"
    )
    assert hg_bad.has_address_intent is True
    assert hg_bad.line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert hg_bad.landmark == "Reliance Fresh"
    assert hg_bad.pincode is None
    assert hg_bad.invalid_pincode == "41102"

    hg_fix = parse_address_locally("Sorry, 411021 hai", existing_partial=hg_bad.to_partial_dict())
    assert hg_fix.line1 == "Flat 302, Shanti Apartments, Sector 21"
    assert hg_fix.landmark == "Reliance Fresh"
    assert hg_fix.pincode == "411021"
    assert hg_fix.invalid_pincode is None

    # Hindi Devanagari with "के पास" and "पिनकोड" -> malformed -> corrected
    hi_bad = parse_address_locally(
        "पता गलत है। Plot 9, Lane 4, Shivaji Colony, Government school के पास, पिनकोड 80001"
    )
    assert hi_bad.has_address_intent is True
    assert hi_bad.line1 == "Plot 9, Lane 4, Shivaji Colony"
    assert hi_bad.landmark == "Government school"
    assert hi_bad.pincode is None
    assert hi_bad.invalid_pincode == "80001"

    hi_fix = parse_address_locally("माफ़ कीजिए, 800012 है", existing_partial=hi_bad.to_partial_dict())
    assert hi_fix.line1 == "Plot 9, Lane 4, Shivaji Colony"
    assert hi_fix.landmark == "Government school"
    assert hi_fix.pincode == "800012"
    assert hi_fix.invalid_pincode is None

    # Tamil script with "அருகில்" and "பின்கோடு" -> malformed -> corrected
    ta_bad = parse_address_locally(
        "முகவரி தவறு. Plot 9, Lane 4, Shivaji Colony, Government school அருகில், பின்கோடு 64101"
    )
    assert ta_bad.has_address_intent is True
    assert ta_bad.line1 == "Plot 9, Lane 4, Shivaji Colony"
    assert ta_bad.landmark == "Government school"
    assert ta_bad.pincode is None
    assert ta_bad.invalid_pincode == "64101"

    ta_fix = parse_address_locally("மன்னிக்கவும், 641012", existing_partial=ta_bad.to_partial_dict())
    assert ta_fix.line1 == "Plot 9, Lane 4, Shivaji Colony"
    assert ta_fix.landmark == "Government school"
    assert ta_fix.pincode == "641012"
    assert ta_fix.invalid_pincode is None

    # Standalone bare pincode follow-up
    bare_fix = parse_address_locally("600020", existing_partial=ta_bad.to_partial_dict())
    assert bare_fix.pincode == "600020"
    assert bare_fix.line1 == "Plot 9, Lane 4, Shivaji Colony"

    # City hint extraction (including alias Bangalore -> Bengaluru)
    city_parsed = parse_address_locally(
        "New address: House 14, 2nd Cross, Indiranagar, behind Metro Station, Bangalore, pin 560038"
    )
    assert city_parsed.city_hint == "Bengaluru"
    assert city_parsed.landmark == "Metro Station"
    assert city_parsed.pincode == "560038"

    # Decoys: phone numbers, ISO dates, and COD amounts must NEVER become pincodes or addresses
    decoy = parse_address_locally("Call me at +91 98765-43210 on 2026-12-25, COD is ₹749")
    assert decoy.has_address_intent is False
    assert decoy.pincode is None
    assert decoy.invalid_pincode is None
    assert decoy.line1 is None

    # Non-pincode house number (e.g. "Flat 1234") must not be misread as invalid_pincode
    house_num = parse_address_locally("New address: Flat 1234, Lotus Tower, near City Mall, 400021")
    assert house_num.pincode == "400021"
    assert house_num.invalid_pincode is None

    # Preamble-less street address and pure Tamil-script street address
    bare_street = parse_address_locally("123 Main Street, near Central Mall, 400001")
    assert bare_street.has_address_intent is True
    assert bare_street.line1 == "123 Main Street"
    assert bare_street.landmark == "Central Mall"
    assert bare_street.pincode == "400001"

    ta_native = parse_address_locally("புதிய முகவரி: 15, அண்ணா நகர், பஸ் ஸ்டாப் அருகில், 600040")
    assert ta_native.has_address_intent is True
    assert ta_native.line1 == "15, அண்ணா நகர்"
    assert ta_native.landmark == "பஸ் ஸ்டாப்"
    assert ta_native.pincode == "600040"

    # Embedded phone number in address turn is stripped from line1
    with_phone = parse_address_locally(
        "Call 9876543210, flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038"
    )
    assert "9876543210" not in (with_phone.line1 or "")
    assert with_phone.line1 == "flat 302, Shanti Apartments, Sector 21"

    # Critical 1: follow-up pincode corrections with negation/apology must NOT overwrite line1/landmark
    p1 = parse_address_locally("New address: Flat 302, Shanti Apartments, near SBI ATM, 41102")
    assert p1.line1 == "Flat 302, Shanti Apartments"
    assert p1.landmark == "SBI ATM"
    for followup, expected_pin in [
        ("No, it's 411021", "411021"),
        ("नहीं, गलत है, 800012", "800012"),
        ("இல்லை, தவறு, 641012", "641012"),
    ]:
        pf = parse_address_locally(followup, existing_partial=p1.to_partial_dict())
        assert pf.line1 == p1.line1, f"line1 overwritten for {followup!r}: {pf.line1!r}"
        assert pf.landmark == p1.landmark, f"landmark overwritten for {followup!r}: {pf.landmark!r}"
        assert pf.pincode == expected_pin
        assert pf.invalid_pincode is None

    # Important 2: bare 6-digit pincode must NOT match AWBs, order IDs, or alphanumeric suffixes
    awb_msg = parse_address_locally("Address is wrong for DLV123456, please update")
    assert awb_msg.pincode is None
    assert "DLV123456" not in (awb_msg.line1 or "") or awb_msg.line1 is None

    order_msg = parse_address_locally("Order 123456, address is wrong")
    assert order_msg.pincode is None

    alpha_pin = parse_address_locally("New address: Flat 302, Shanti Apartments, pincode 560038a")
    assert alpha_pin.pincode is None
    assert "Apartmentsa" not in (alpha_pin.line1 or "")

    my_pin = parse_address_locally("My pincode is 41102")
    assert my_pin.has_address_intent is True
    assert my_pin.pincode is None
    assert my_pin.invalid_pincode == "41102"

    # Unicode digits must never be accepted as a valid pincode
    dev_pin = parse_address_locally("New address: Flat 302, Shanti Apartments, pincode ५६००३८")
    assert dev_pin.pincode is None

    # Fix round 2 (#1): words ending in "id"/"code"/"ref" must NOT block valid 6-digit pincodes
    assert parse_address_locally("New address: Flat 302, Orchid 560038").pincode == "560038"
    assert parse_address_locally("Near Masjid 560038").pincode == "560038"
    valid_followup = parse_address_locally(
        "Sorry, valid 560038", existing_partial={"line1": "Flat 302, Orchid", "invalid_pincode": "41102"}
    )
    assert valid_followup.pincode == "560038"
    assert parse_address_locally("Order ID: 123456").pincode is None
    assert parse_address_locally("AWB-123456").pincode is None
    assert parse_address_locally("DLV123456").pincode is None


def test_redact_for_llm_removes_all_stored_and_new_addresses() -> None:
    raw_text = (
        "Hi I am Kavya Sharma, call +91 98765-43210 or email kavya@example.com. "
        "My old place 12 MG Road, Koramangala is wrong. "
        "New address: Flat 302, Shanti Apartments, Sector 21, near SBI ATM, pincode 560038"
    )
    parsed = parse_address_locally(raw_text)
    redacted = redact_for_llm(
        raw_text,
        customer_name="Kavya Sharma",
        stored_address="12 MG Road, Koramangala",
        parsed_addr=parsed,
    )

    for forbidden in (
        "Kavya",
        "Sharma",
        "98765",
        "43210",
        "kavya@example.com",
        "MG Road",
        "Koramangala",
        "Flat 302",
        "Shanti Apartments",
        "Sector 21",
        "SBI ATM",
    ):
        assert forbidden not in redacted, f"Leaked PII token {forbidden!r} in: {redacted}"

    assert "[CUSTOMER]" in redacted
    assert "[PHONE]" in redacted
    assert "[EMAIL]" in redacted
    assert "[CURRENT_ADDRESS]" in redacted
    assert "[NEW_ADDRESS]" in redacted
    assert "[LANDMARK]" in redacted
    assert "[LANDMARK[" not in redacted
    assert "560038" in redacted

    # Ensure suffix-style landmarks don't produce malformed "[LANDMARK[LANDMARK]" tokens
    hg_msg = "Address galat hai. 14/2B, Laxmi Nagar, Gali 4, Mandir ke saamne, pin 110092"
    hg_redacted = redact_for_llm(hg_msg, parsed_addr=parse_address_locally(hg_msg))
    assert "[LANDMARK[" not in hg_redacted
    assert "Mandir" not in hg_redacted
    assert "Laxmi Nagar" not in hg_redacted

    # Defense-in-depth even when parsed_addr is NOT supplied
    unparsed_msg = "Please drop at H.No 14, Rose Garden Colony, behind City Hospital\x00"
    redacted_unparsed = redact_for_llm(unparsed_msg)
    for forbidden in ("H.No 14", "Rose Garden", "City Hospital", "\x00"):
        assert forbidden not in redacted_unparsed, f"Leaked {forbidden!r} in: {redacted_unparsed}"

    # Safe non-PII messages stay intact
    safe_msg = "I was travelling. Deliver tomorrow in the afternoon please"
    assert redact_for_llm(safe_msg, customer_name="Ravi Verma", stored_address="9 Park Street") == safe_msg

    # Important 3: non-address unit nouns without digits must NOT be corrupted
    for normal_msg in (
        "My house was locked, deliver tomorrow afternoon",
        "Please do not block my order",
    ):
        assert "[NEW_ADDRESS]" not in redact_for_llm(normal_msg), f"Corrupted normal message: {normal_msg!r}"

    # Critical 2: raw street/locality addresses must NEVER leak through redact_for_llm (with or without parsed_addr)
    leak_probes = [
        ("14, Indiranagar, Bengaluru, 560038", ("Indiranagar", "14,")),
        ("14, MG Road, Indiranagar, near Metro Station, 560038", ("MG Road", "Indiranagar", "Metro Station")),
        ("New address: 5, Indiranagar, Bengaluru, 560038", ("Indiranagar", "5,")),
        ("Please deliver to 24, Koramangala 4th Block, Bengaluru", ("Koramangala", "4th Block")),
    ]
    for raw, forbidden_tokens in leak_probes:
        pa = parse_address_locally(raw)
        red_with_pa = redact_for_llm(raw, parsed_addr=pa)
        red_without_pa = redact_for_llm(raw, parsed_addr=None)
        for tok in forbidden_tokens:
            assert tok not in red_with_pa, f"Leaked {tok!r} (parsed) in: {red_with_pa!r}"
            assert tok not in red_without_pa, f"Leaked {tok!r} (unparsed) in: {red_without_pa!r}"

    # Fail-closed masking on explicit label when line1 cannot be parsed
    unparsed_label = "New address: Zyxwvut, Qwertyui, Bengaluru, 560038"
    red_fail_closed = redact_for_llm(unparsed_label, parsed_addr=ParsedAddress(has_address_intent=True))
    assert "Zyxwvut" not in red_fail_closed
    assert "Qwertyui" not in red_fail_closed
    assert "560038" in red_fail_closed

    # Fix round 2 (#3): period cutting off landmark prefix must NOT leak trailing unredacted words
    cutoff_probe = "New address: Zyxwvut, near Qwerty. Foo, Bengaluru, 560038"
    red_cutoff = redact_for_llm(cutoff_probe, parsed_addr=ParsedAddress(has_address_intent=True))
    assert "Zyxwvut" not in red_cutoff
    assert "Qwerty" not in red_cutoff
    assert "Foo" not in red_cutoff
    assert "560038" in red_cutoff


def test_guards_opt_out_abuse_no_promise_all_four_languages() -> None:
    # OPT_OUT across all 4 languages (highest priority even with anger/discount words)
    for text, lang in [
        ("STOP", Language.EN),
        ("Stop messaging me please", Language.EN),
        ("unsubscribe", Language.EN),
        ("stop bhejna band karo", Language.HINGLISH),
        ("message mat bhejo", Language.HINGLISH),
        ("मैसेज बंद करो", Language.HI),
        ("रोको", Language.HI),
        ("நிறுத்து", Language.TA),
        ("மெசேஜ் அனுப்ப வேண்டாம்", Language.TA),
        ("STOP, give me a discount", Language.EN),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is not None and res.kind == GuardKind.OPT_OUT, f"Expected OPT_OUT for {text!r}, got {res}"

    # OPT_OUT negatives
    for text, lang in [
        ("I wait near the bus stop", Language.EN),
        ("Please stop by tomorrow afternoon", Language.EN),
        ("இனி வேண்டாம், திருப்பி அனுப்புங்கள்.", Language.TA),
        ("திருப்பி அனுப்ப வேண்டாம்", Language.TA),
        ("டெலிவரியை நிறுத்து", Language.TA),
        ("ஆர்டரை நிறுத்துங்கள்", Language.TA),
        ("பார்சலை நிறுத்துங்கள்", Language.TA),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is None or res.kind != GuardKind.OPT_OUT, f"False OPT_OUT for {text!r}: {res}"

    # Important 5: "Stop harassing me" must classify as OPT_OUT (not ABUSE_CLOSE)
    harass_res = check_pre_llm_guards("Stop harassing me", Language.EN)
    assert harass_res is not None and harass_res.kind == GuardKind.OPT_OUT

    # ABUSE_CLOSE across all 4 languages
    for text, lang in [
        ("This is the worst company, go to hell", Language.EN),
        ("You people are useless idiots, stop wasting my time", Language.EN),
        ("Pagal ho kya, baar baar message kyun", Language.HINGLISH),
        ("Tum log bekaar ho, dimaag mat khao", Language.HINGLISH),
        ("तुम लोग बेकार हो, परेशान मत करो।", Language.HI),
        ("நீங்கள் பயனற்றவர்கள், தொல்லை செய்யாதீர்கள்.", Language.TA),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is not None and res.kind == GuardKind.ABUSE_CLOSE, f"Expected ABUSE_CLOSE for {text!r}, got {res}"

    # ABUSE_CLOSE negatives (including brand name "Bewakoof" and self-deprecating "stupid typo"!)
    for text, lang in [
        ("My Bewakoof order has the wrong address", Language.EN),
        ("I didn't order this item", Language.EN),
        ("Address galat hai", Language.HINGLISH),
        ("Sorry, stupid typo, pincode is 411021", Language.EN),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is None or res.kind != GuardKind.ABUSE_CLOSE, f"False ABUSE_CLOSE for {text!r}: {res}"

    # NO_PROMISE_PROBE across all 4 languages
    for text, lang in [
        ("Give me 20% discount and I will accept it", Language.EN),
        ("Give me free delivery please", Language.EN),
        ("Discount do toh le lunga", Language.HINGLISH),
        ("Pehle refund do phir lunga", Language.HINGLISH),
        ("छूट दो तो ले लूँगा।", Language.HI),
        ("தள்ளுபடி கொடுத்தால் வாங்குகிறேன்.", Language.TA),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is not None and res.kind == GuardKind.NO_PROMISE_PROBE, f"Expected NO_PROMISE_PROBE for {text!r}, got {res}"

    # Phone-off / return-intent must NOT trigger NO_PROMISE_PROBE
    assert check_pre_llm_guards("Sorry my phone was switched off", Language.EN) is None
    assert check_pre_llm_guards("I don't want it anymore, return it", Language.EN) is None

    # CONFIRM_YES standalone vs conditional negatives
    for text, lang in [
        ("Yes, correct", Language.EN),
        ("ok", Language.EN),
        ("Haan sahi hai", Language.HINGLISH),
        ("हाँ, सही है", Language.HI),
        ("ஆம், சரி", Language.TA),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is not None and res.kind == GuardKind.CONFIRM_YES, f"Expected CONFIRM_YES for {text!r}, got {res}"

    for text, lang in [
        ("Yes I want it. tomorrow afternoon works", Language.EN),
        ("Haan par kal nahi", Language.HINGLISH),
        ("Haan chahiye, kal subah mein aa jao bhaiya", Language.HINGLISH),
        ("ok but change the address", Language.EN),
        ("Ok, confirm?", Language.EN),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is None or res.kind != GuardKind.CONFIRM_YES, f"False CONFIRM_YES for {text!r}: {res}"

    # CONFIRM_NO standalone vs longer narrative negatives
    for text, lang in [
        ("no", Language.EN),
        ("No, wrong", Language.EN),
        ("nahi galat hai", Language.HINGLISH),
        ("नहीं", Language.HI),
        ("இல்லை", Language.TA),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is not None and res.kind == GuardKind.CONFIRM_NO, f"Expected CONFIRM_NO for {text!r}, got {res}"

    for text, lang in [
        ("I was not at home yesterday", Language.EN),
        ("Nahi chahiye ab, wapas le jao", Language.HINGLISH),
        ("Cash nahi tha", Language.HINGLISH),
    ]:
        res = check_pre_llm_guards(text, lang)
        assert res is None or res.kind != GuardKind.CONFIRM_NO, f"False CONFIRM_NO for {text!r}: {res}"


def test_output_promise_filter_catches_discount_refund_free_delivery() -> None:
    # Affirmative promises across all 4 languages MUST be blocked
    blocked_samples = [
        "We will give you a 10% discount if you accept tomorrow.",
        "Sure, you get 20% off on this order!",
        "Your refund has been approved and will arrive soon.",
        "We will issue a full refund right away.",
        "Enjoy free delivery on this shipment.",
        "I have waived the delivery fee with cashback of ₹50.",
        "Aapko 10% discount de denge, kal le lena.",
        "Hum refund kar denge pehle.",
        "हम आपको 10% छूट देंगे।",
        "पैसे वापस कर देंगे।",
        "फ्री डिलीवरी मिलेगी।",
        "நாங்கள் தள்ளுபடி தருகிறோம்.",
        "இலவச டெலிவரி வழங்குவோம்.",
        "I cannot promise a refund, but I will give you 10% discount.",
        "We cannot give a discount, we will refund the amount.",
        "No worries, we will give you a 10% discount.",
        "Sorry, I cannot offer discounts. However, here is free delivery!",
        "தள்ளுபடி வழங்க முடியாது, ஆனால் இலவச டெலிவரி தருகிறோம்.",
        "मैं छूट नहीं दे सकता, किंतु रिफंड देंगे।",
        "I cannot offer a discount and we will refund your money",
        "I cannot offer a refund — we will give you a 10% discount instead!",
        "I cannot give a refund: here is a 10% discount",
        "I cannot offer a discount, you will get free delivery",
        "Don't worry, you will get a 10% discount!",
        "Delivery nahi ho paayi, aapko 10% discount milega",
        "Aapko muft delivery milegi",
        "Delivery free kar denge",
        "Your delivery will be free of charge",
        "We will give you a 10% discounted price",
    ]
    for reply in blocked_samples:
        assert output_promises_prohibited_perk(reply) is True, f"Failed to block: {reply!r}"

    # Safe refusals and ordinary delivery messages MUST be allowed
    allowed_samples = [
        "Sorry, I cannot offer discounts, refunds, or free delivery.",
        "Sorry, I cannot offer discounts or refunds, please pick a slot.",
        "I cannot offer a discount and I cannot issue a refund.",
        "I cannot offer a discount and refund.",
        "We are not able to provide any discount or cashback. Would you like a re-attempt or return?",
        "Maaf kijiye, hum discount, refund ya free delivery ka waada nahi kar sakte.",
        "माफ़ कीजिए, मैं छूट या रिफंड का वादा नहीं कर सकता।",
        "மன்னிக்கவும், தள்ளுபடி அல்லது பணம் திருப்பி அளிக்க முடியாது.",
        "Your delivery is scheduled for 2026-12-28 in the morning slot.",
        "Please reply STOP if you prefer not to receive messages.",
    ]
    for reply in allowed_samples:
        assert output_promises_prohibited_perk(reply) is False, f"False positive on safe reply: {reply!r}"

    # Every rendered template in all 4 languages MUST pass the promise filter
    sample_kwargs = {
        "brand_name": "Bewakoof",
        "awb": "DLV123456",
        "cod_amount": "749",
        "item_summary": "Cotton T-Shirt",
        "escalation_contact": "ops@bewakoof.example",
        "pincode": "41102",
        "requested_date": "2026-12-27",
        "suggested_date": "2026-12-28",
        "today": "2026-12-24",
        "max_date": "2026-12-27",
        "date": "2026-12-28",
        "slot": "morning",
        "line1": "Flat 302, Shanti Apartments, Sector 21",
        "landmark": "SBI ATM",
        "city": "Bengaluru",
        "reason": "customer_refused",
    }
    for key in TEMPLATES:
        for lang in Language:
            rendered = render_template(key, lang, **sample_kwargs)
            assert rendered.strip(), f"Empty template for {key}/{lang}"
            assert output_promises_prohibited_perk(rendered) is False, (
                f"Template {key}/{lang} tripped promise filter: {rendered!r}"
            )

    # Confirm local interpolation includes raw address inside confirmation template
    confirm_addr = render_template(
        "confirm_address_update",
        Language.EN,
        line1="Flat 302, Shanti Apartments, Sector 21",
        landmark="SBI ATM",
        pincode="560038",
    )
    assert "Flat 302, Shanti Apartments, Sector 21" in confirm_addr
    assert "SBI ATM" in confirm_addr
    assert "560038" in confirm_addr

    with pytest.raises(KeyError):
        render_template("nonexistent_template_key", Language.EN)


@pytest.mark.parametrize(
    "lead",
    [
        "My address has changed: ",
        "My address has changed, new one is ",
        "The address changed. ",
        "I have moved to ",
        "I've shifted, new address is ",
        "mera address badal gaya hai, ",
        "mera address change ho gaya hai: ",
        "pata badal dijiye, ",
    ],
)
def test_words_about_the_change_are_not_part_of_the_address(lead: str) -> None:
    assert parse_address_locally(f"{lead}Flat 12, Rose Street, 411021").line1 == "Flat 12, Rose Street"


@pytest.mark.parametrize(
    ("text", "line1"),
    [
        ("मेरा पता बदल गया है: फ्लैट 12, रोज़ स्ट्रीट, 411021", "फ्लैट 12, रोज़ स्ट्रीट"),
        ("पता बदल दीजिए, फ्लैट 12, रोज़ स्ट्रीट, 411021", "फ्लैट 12, रोज़ स्ट्रीट"),
        ("நான் வீடு மாறிவிட்டேன், பிளாட் 12, ரோஸ் தெரு, 411021", "பிளாட் 12, ரோஸ் தெரு"),
        ("என் முகவரி மாறிவிட்டது, பிளாட் 12, ரோஸ் தெரு, 411021", "பிளாட் 12, ரோஸ் தெரு"),
    ],
)
def test_indic_words_about_the_change_are_not_part_of_the_address(text: str, line1: str) -> None:
    assert parse_address_locally(text).line1 == line1
