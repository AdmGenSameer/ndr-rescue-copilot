"""Option A local address parser and defense-in-depth PII redactor for LLM prompts."""

from dataclasses import dataclass
import re
from typing import Any

from app.agent.delivery_time import split_delivery_time
from app.agent.name_redactor import mask_names, mask_spoken_phones
from app.agent.validators import is_valid_pincode_format
from app.core.logging import scrub_pii

# Indic-safe word boundary helpers (Python's \b splits around combining marks/matras).
_WORD_START = r"(?<![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])"
_WORD_END = r"(?![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])"

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ISO_DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_SLASH_DATE_RE = re.compile(r"\b\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}\b")
_CURRENCY_RE = re.compile(r"(?i)(?:₹|\brs\.?\s*|\binr\s*|\brupees?\s*)\d+(?:[.,]\d+)?")
_LONG_DIGITS_RE = re.compile(r"(?<![A-Za-z0-9])[0-9]{9,}(?![A-Za-z0-9])")

_LABELED_PINCODE_RE = re.compile(
    rf"(?i){_WORD_START}"
    r"(?:pincode|pin\s*code|postal\s*code|zip(?:\s*code)?|pin|पिन\s*कोड|पिन|பின்\s*கோடு|பின்)"
    r"(?:\s+is\s+|\s*[:=\-#]\s*|\s+)([0-9]{3}\s[0-9]{3}|[0-9]{3,10})(?![A-Za-z0-9])"
)
_BARE_PIN_6_RE = re.compile(r"(?<![A-Za-z0-9])([0-9]{6})(?![A-Za-z0-9])")
_BARE_PIN_BAD_RE = re.compile(r"(?<![A-Za-z0-9])([0-9]{4,5}|[0-9]{7,8})(?![A-Za-z0-9])")
_HOUSE_BEFORE_NUM_RE = re.compile(
    r"(?i)(?<![A-Za-z])(?:flat|house|h\.?\s*no\.?|plot|door|d\.?\s*no\.?|room|unit|apt|apartment|"
    r"block|blk|sector|sec|lane|phase|floor|ward|no\.?|number|order|awb|tracking|"
    r"shipment|invoice|ticket|code|ref|id|₹|rs\.?|inr)"
    r"[\s#:\-.]*$"
)
_CURRENCY_AFTER_NUM_RE = re.compile(r"(?i)^\s*(?:rs\.?|inr|rupees?|₹|/-)\b")

_ADDRESS_INTENT_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    r"address\s+is\s+wrong|wrong\s+address|new\s+address|change\s+(?:the\s+|my\s+)?address|"
    r"update\s+(?:the\s+|my\s+)?address|full\s+address|correct\s+address|my\s+address|"
    r"house\s+(?:no|number)\s+(?:is\s+)?missing|flat\s+(?:no|number)|different\s+address|"
    r"shifted\s+to|moved\s+to|deliver\s+(?:it\s+)?to|incomplete\s+address|missing\s+address|"
    r"address\s+galat|galat\s+address|naya\s+address|pata\s+galat|galat\s+pata|"
    r"naya\s+pata|mera\s+pata|ghar\s+ka\s+(?:no|number)|poora\s+(?:address|pata)|"
    r"pura\s+(?:address|pata)|address\s+badal|address\s+change|address\s+update|"
    r"address\s+missing|address\s+sahi\s+nahi|"
    r"पता\s+गलत|गलत\s+पता|नया\s+पता|पूरा\s+पता|मेरा\s+पता|मकान\s+(?:नंबर|नं)|"
    r"घर\s+का\s+(?:नंबर|नं)|पता\s+बदल|दूसरा\s+पता|सही\s+पता|पता\s+अधूरा|"
    r"முகவரி\s+தவறு|தவறான\s+முகவரி|புதிய\s+முகவரி|முழு\s+முகவரி|வீட்டு\s+எண்|"
    r"முகவரி\s+மாற்று|சரியான\s+முகவரி|என்\s+முகவரி"
    rf"){_WORD_END}"
)

_ADDRESS_STRUCT_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    r"flat\s*(?:no\.?|#)?\s*[0-9]|house\s*(?:no\.?|#)?\s*[0-9]|h\.?\s*no\.?\s*[:#\-]?\s*[0-9]|"
    r"plot\s*(?:no\.?|#)?\s*[0-9]|door\s*(?:no\.?|#)?\s*[0-9]|d\.?\s*no\.?\s*[:#\-]?\s*[0-9]|"
    r"sector\s*[0-9]|lane\s*[0-9]|phase\s*[0-9]|ward\s*[0-9]|block\s*[0-9]|"
    r"[0-9]+(?:st|nd|rd|th)\s+(?:cross|main|floor|block|stage|phase|sector|lane)\b|"
    r"[0-9]{1,5}[A-Za-z]?(?:/[0-9]+[A-Za-z]?)?\s+(?:[A-Za-z]+\s+){0,2}(?:street|st\.?|road|rd\.?|marg|gali|avenue|ave|salai|theru|veedhi)\b|"
    r"[0-9]{1,5}[A-Za-z]?(?:/[0-9]+[A-Za-z]?)?\s*,\s*[\u0900-\u097F\u0B80-\u0BFFa-zA-Z]|"
    r"[A-Z]{1,2}-[0-9]{1,4}[A-Z]?(?=[,\s]|$)|"
    r"[A-Za-z]*(?:apartments?|colony|nagar|extension|extn|enclave|residency|heights|layout|vihar|society|puram)|"
    r"(?:road|street|salai|theru|veedhi)|"
    r"नगर|कॉलोनी|गली|रोड|मार्ग|நகர்|தெரு|சாலை|காலனி|வீதி"
    r")"
)

_STREET_NOUN_RE = re.compile(
    rf"(?i)(?:"
    rf"{_WORD_START}(?:"
    r"flat|house|h\.?\s*no\.?|plot|door|d\.?\s*no\.?|room|unit|apt|apartments?|block|"
    r"sector|sec|lane|street|st\.?|road|rd\.?|marg|gali|mohalla|cross|main|floor|"
    r"phase|stage|ward|colony|nagar|vihar|enclave|layout|puram|bagh|park|garden|bazaar|"
    r"chowk|society|residency|heights|tower|villa|building|bldg|bhawan|extension|"
    r"extn|avenue|ave|plaza|complex|chawl|kothi|salai|theru|veedhi|kudiyiruppu|"
    r"नगर|कॉलोनी|गली|रोड|मार्ग|मकान|நகர்|தெரு|சாலை|காலனி|வீதி"
    rf"){_WORD_END}|"
    r"[A-Za-z]+(?:nagar|puram|vihar|colony|enclave|layout|extension|extn|residency|heights|apartments?|society)\b"
    r")"
)

_LANDMARK_PREFIX_RE = re.compile(
    rf"(?i){_WORD_START}"
    r"(?:landmark\s*[:\-]?\s*|near\s+by\s+|nearby\s+|in\s+front\s+of\s+|next\s+to\s+|"
    r"close\s+to\s+|adjacent\s+to\s+|opposite\s+|opp\.?\s+|behind\s+|beside\s+|"
    r"near\s+|nearest\s+|नज़दीक\s+|नजदीक\s+|पास\s+में\s+)"
    r"([^,।\n.;]+)"
)

_LANDMARK_SUFFIX_RE = re.compile(
    r"(?i)([^,।\n.;]+?)\s+"
    r"(?:ke\s+bagal\s+mein|ke\s+bagal\s+me|ke\s+paas|ke\s+pas|ke\s+saamne|ke\s+samne|"
    r"ke\s+piche|ke\s+peeche|ke\s+najdeek|ke\s+nazdeek|"
    r"के\s+बगल\s+में|के\s+आस\s*पास|के\s+पास|के\s+सामने|के\s+पीछे|के\s+नज़दीक|के\s+नजदीक|"
    r"அருகில்|பக்கத்தில்|எதிரில்|பின்னால்|அருகே)"
    rf"{_WORD_END}"
)

_LEADING_PREAMBLE_RE = re.compile(
    r"(?i)^\s*(?:"
    # "It has changed" / "please change it", said before the address itself. These come first,
    # because the shorter "my address" below would leave "has changed" in the street line.
    r"(?:(?:the|my)\s+)?address\s+(?:(?:has|is|was|have|been|got)\s+)*(?:changed|moved)\b[.।,:\-\s]*|"
    r"i(?:\s+have|'ve)?\s+(?:just\s+)?(?:moved|shifted)\b(?:\s+(?:house|home))?(?:\s+to\b)?[.।,:\-\s]*|"
    r"(?:the\s+|my\s+)?new\s+one\s+is\s*[:\-.,\s]*|"
    r"(?:mera\s+)?(?:address|pata)\s+(?:badal|change)\s+(?:ho\s+)?g(?:a)?ya\b(?:\s+hai\b)?[.।,:\-\s]*|"
    r"(?:mera\s+)?(?:address|pata)\s+(?:badal|change|update)\s+(?:kar\s*)?(?:do|dijiye|dena|dein|karo)\b[.।,:\-\s]*|"
    r"(?:मेरा\s+)?पता\s+(?:बदल|चेंज\s+हो)\s+(?:गया|चुका)(?:\s+है)?[.।,:\-\s]*|"
    r"(?:मेरा\s+)?पता\s+(?:बदल|(?:चेंज|अपडेट)\s+कर)\s+(?:दीजिए|दो|दें|देना)[.।,:\-\s]*|"
    r"(?:என்\s+)?முகவரி\s+(?:மாறிவிட்டது|மாறியுள்ளது|மாறிடுச்சு)[.।,:\-\s]*|"
    r"(?:நான்\s+|நாங்கள்\s+)?வீடு\s+(?:மாறிவிட்டேன்|மாறிவிட்டோம்|மாறிட்டேன்)[.।,:\-\s]*|"
    r"(?:the|my)\s+(?:address|old\s+address|current\s+address)\s+is\s+(?:wrong|incorrect|missing)[.।,:\s]*|"
    r"(?:house|flat)\s+(?:no\.?|number)\s+(?:is|was)\s+missing[.।,:\s]*|"
    r"(?:full|new|correct|updated|my(?:\s+new)?)\s+address(?:\s+is)?\s*[:\-.,\s]*|"
    r"address\s*[:\-]\s*|"
    r"(?:please\s+)?(?:change|update)\s+(?:the\s+|my\s+)?address\s+to\s*[:\-.,\s]*|"
    r"(?:please\s+)?deliver\s+(?:it\s+)?(?:to|at)\s*[:\-.,\s]*|"
    r"it\s+is\s+|"
    r"(?:mera\s+)?(?:address|pata)\s+galat\s+(?:hai|tha)[.।,:\s]*|"
    r"ghar\s+ka\s+(?:no\.?|number)\s+missing\s+(?:hai|tha)[.।,:\s]*|"
    r"(?:(?:mera\s+)?(?:naya|poora|pura|sahi)|mera)\s+(?:address|pata)(?:\s+hai)?\s*[:\-.,\s]*|"
    r"yeh?\s+hai\s*[:\-.,\s]*|"
    r"(?:मेरा\s+)?पता\s+गलत\s+(?:है|था)[.।,:\s]*|"
    r"(?:घर|मकान)\s+का\s+(?:नंबर|नं\.?)\s+नहीं\s+(?:है|था)[.।,:\s]*|"
    r"(?:नया|पूरा|सही|मेरा)\s+पता\s*[:\-.,।\s]*|"
    r"(?:என்\s+)?முகவரி\s+தவறு[.।,:\s]*|"
    r"வீட்டு\s+எண்\s+இல்லை[.।,:\s]*|"
    r"(?:புதிய|முழு|சரியான|என்)\s+முகவரி\s*[:\-.,\s]*|"
    r"(?:hi|hello|sorry|actually|please|pls)[,.\s]+"
    r")"
)

_TRAILING_FILLER_RE = re.compile(
    r"(?i)(?:[,\s]+(?:please|pls|hai|hain|है|bhaiya|bro|bhej\s+do|deliver\s+here|send\s+here|அனுப்புங்கள்|भेज\s+दीजिए))+\s*[.!।]*$"
)

# Canonical city mapping covering the 10 dataset cities plus common aliases and Indic scripts.
_CITY_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Bengaluru", re.compile(rf"(?i){_WORD_START}(?:bengaluru|bangalore|blr|बेंगलुरु|பெங்களூரு){_WORD_END}")),
    ("Chennai", re.compile(rf"(?i){_WORD_START}(?:chennai|madras|चेन्नई|சென்னை){_WORD_END}")),
    ("Coimbatore", re.compile(rf"(?i){_WORD_START}(?:coimbatore|கோயம்புத்தூர்|கோவை|कोयंबटूर){_WORD_END}")),
    ("Delhi", re.compile(rf"(?i){_WORD_START}(?:new\s+delhi|delhi|दिल्ली|டெல்லி){_WORD_END}")),
    ("Hyderabad", re.compile(rf"(?i){_WORD_START}(?:hyderabad|हैदराबाद|ஹைதராபாத்){_WORD_END}")),
    ("Jaipur", re.compile(rf"(?i){_WORD_START}(?:jaipur|जयपुर|ஜெய்ப்பூர்){_WORD_END}")),
    ("Lucknow", re.compile(rf"(?i){_WORD_START}(?:lucknow|लखनऊ|லக்னோ){_WORD_END}")),
    ("Mumbai", re.compile(rf"(?i){_WORD_START}(?:mumbai|bombay|मुंबई|மும்பை){_WORD_END}")),
    ("Patna", re.compile(rf"(?i){_WORD_START}(?:patna|पटना|பாட்னா){_WORD_END}")),
    ("Pune", re.compile(rf"(?i){_WORD_START}(?:pune|poona|पुणे|புனே){_WORD_END}")),
)

_PIN_CLAUSE_STRIP_RE = re.compile(
    rf"(?i)(?:[,\s]*){_WORD_START}"
    r"(?:pincode|pin\s*code|postal\s*code|zip(?:\s*code)?|pin|पिन\s*कोड|पिन|பின்\s*கோடு|பின்)"
    r"(?:\s+is\s+|\s*[:=\-#]\s*|\s+)(?:[0-9]{3}\s[0-9]{3}|[0-9]{3,10})(?![A-Za-z0-9])"
)

_NEW_ADDR_LABEL_RE = re.compile(
    r"(?i)(?:new|full|correct|updated|naya|poora|pura|sahi|नया|पूरा|सही|புதிய|முழு|சரியான)"
    r"\s*(?:address|pata|पता|முகவரி)\s*[:\-]\s*"
)

_CORRECTION_LEAD_RE = re.compile(
    rf"(?i){_WORD_START}(?:sorry|oops|actually|maaf|माफ़|माफ|மன்னிக்கவும்|correct|it\s+is|pin){_WORD_END}"
)

_NAME_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "not",
        "are",
        "was",
        "you",
        "your",
        "hai",
        "sir",
        "madam",
        "new",
        "old",
        "road",
        "near",
        "flat",
        "house",
        "pin",
        "code",
        "yes",
        "please",
        "sorry",
        "order",
        "call",
    }
)

# Defense-in-depth patterns for unparsed raw street address fragments in redact_for_llm().
# Negative lookbehind for '[' prevents matching inside placeholder tokens like "[LANDMARK]".
_DEFENSE_LANDMARK_PREFIX_RE = re.compile(
    r"(?i)(?<![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9\[])"
    r"((?:landmark\s*[:\-]?\s*|near\s+|opposite\s+|opp\.?\s+|behind\s+|beside\s+|next\s+to\s+|in\s+front\s+of\s+))"
    r"(?!\s*\[(?:LANDMARK|NEW_ADDRESS|CURRENT_ADDRESS)\])([^,।\n.;]+)"
)
_DEFENSE_LANDMARK_SUFFIX_RE = re.compile(
    r"(?i)([^,।\n.;]+?)(\s+"
    r"(?:ke\s+paas|ke\s+pas|ke\s+saamne|ke\s+samne|ke\s+piche|ke\s+peeche|"
    r"के\s+पास|के\s+सामने|के\s+पीछे|அருகில்|பக்கத்தில்|எதிரில்|பின்னால்))"
    rf"{_WORD_END}"
)
_DEFENSE_NUMBERED_UNIT_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9\[])(?:"
    r"(?:flat|house|h\.?\s*no\.?|plot|door|d\.?\s*no\.?|room|unit|apt\.?|block|blk|sector|sec|lane|phase|stage|floor|ward)\s*(?:no\.?|#)?\s*[:\-]?\s*(?=[A-Za-z0-9/\-]*[0-9])[A-Za-z0-9/\-]{1,10}|"
    r"(?:(?:(?!(?:to|at|in|is|my|the|on|of|deliver|please)\b)[A-Za-z]+\s+))?[0-9]+(?:st|nd|rd|th)\s+(?:cross|main|floor|block|stage|phase|sector|lane)(?:\s+road)?|"
    r"[A-Z]{1,2}-[0-9]{1,4}[A-Z]?(?=[,\s]|$)"
    r")"
)
_DEFENSE_HOUSE_COMMA_CLAUSE_RE = re.compile(
    r"(?i)(^|:\s+|deliver\s+(?:it\s+)?(?:to|at)\s+|address\s+is\s+)"
    r"[0-9]{1,5}[A-Za-z]?(?:/[0-9]+[A-Za-z]?)?\s*,\s*"
    r"(?!(?:yes|no|ok|okay|tomorrow|today|kal|parso|morning|afternoon|evening|please|pls|sorry|hi|hello|thank|thanks|i|it|we|you|haan|nahi|hai|\[)\b)"
    r"[^,।\n;]+"
)
_DEFENSE_STREET_CLAUSE_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9\[])(?:"
    r"(?:(?:(?!(?:the|my|at|in|to|is|was|no|a|an|on|of|and|or|from|for|by|near|deliver|please|new|old|full|correct|address|wrong|update|change)\b)[A-Za-z0-9.\-]+\s+){0,2}"
    r"[A-Za-z0-9.\-]*(?:apartments?|apartment|colony|nagar|vihar|enclave|layout|puram|society|"
    r"residency|heights|tower|villa|building|bldg|bhawan|extension|extn|salai|theru|veedhi))|"
    r"(?:(?:(?!(?:the|my|at|in|to|is|was|no|a|an|on|of|and|or|from|for|by|near|deliver|please|new|old|full|correct|address|wrong|update|change)\b)[A-Za-z0-9.\-]+\s+){1,2}"
    r"(?:road|rd\.?|street|st\.?|marg|gali))"
    r")(?![A-Za-z0-9])"
)
# A locality named without commas or labels, in any script. The Latin form needs a house number
# (or the pattern above); the Indic form also matches one word before the noun.
_INDIC_NOUN = r"(?:नगर|कॉलोनी|गली|रोड|मार्ग|विहार|मोहल्ला|चौक|நகர்|தெரு|சாலை|காலனி|வீதி)"
_INDIC_WORD = r"[\u0900-\u097F\u0B80-\u0BFF]+"
_DEFENSE_LOCALITY_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    rf"[0-9]{{1,5}}[A-Za-z]?\s+(?:{_INDIC_WORD}\s+){{0,3}}{_INDIC_NOUN}|"
    rf"{_INDIC_WORD}\s+{_INDIC_NOUN}|"
    r"[0-9]{1,5}[A-Za-z]?\s+(?:[A-Za-z]+\s+){0,3}"
    r"(?:chowk|bagh|park|garden|bazaar|mohalla|nagar|colony|vihar|gali|marg|road|street)"
    rf"){_WORD_END}"
)
_REPEATED_NEW_ADDR_RE = re.compile(r"\[NEW_ADDRESS\](?:\s*,\s*\[NEW_ADDRESS\])+")


@dataclass(frozen=True)
class ParsedAddress:
    """Structured address fields parsed strictly locally without invoking any LLM."""

    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    city_hint: str | None = None
    has_address_intent: bool = False
    invalid_pincode: str | None = None

    def to_partial_dict(self) -> dict[str, Any]:
        """Serialize extracted fields for storage in conversation state."""
        return {
            "line1": self.line1,
            "landmark": self.landmark,
            "pincode": self.pincode,
            "city_hint": self.city_hint,
            "has_address_intent": self.has_address_intent,
            "invalid_pincode": self.invalid_pincode,
        }


def _strip_decoys_for_pincode(text: str) -> str:
    """Mask phones, emails, dates, currency amounts, and 9+ digit sequences."""
    masked = scrub_pii(text)
    masked = _ISO_DATE_RE.sub(" [DATE] ", masked)
    masked = _SLASH_DATE_RE.sub(" [DATE] ", masked)
    masked = _CURRENCY_RE.sub(" [AMT] ", masked)
    masked = _LONG_DIGITS_RE.sub(" [NUM] ", masked)
    return masked


def _extract_pincode(
    sanitized_text: str,
    allow_unlabeled: bool,
    allow_unlabeled_malformed: bool,
) -> tuple[str | None, str | None]:
    """Return ``(valid_pincode, invalid_pincode)`` while avoiding house/phone/date decoys."""
    labeled_matches = list(_LABELED_PINCODE_RE.finditer(sanitized_text))
    if labeled_matches:
        raw_digits = re.sub(r"\s+", "", labeled_matches[-1].group(1))
        if is_valid_pincode_format(raw_digits):
            return raw_digits, None
        if 4 <= len(raw_digits) <= 8:
            return None, raw_digits
        return None, raw_digits if raw_digits else None

    if not allow_unlabeled:
        return None, None

    bare_6 = list(_BARE_PIN_6_RE.finditer(sanitized_text))
    for match in reversed(bare_6):
        prefix = sanitized_text[max(0, match.start() - 24) : match.start()]
        suffix = sanitized_text[match.end() : match.end() + 16]
        if _HOUSE_BEFORE_NUM_RE.search(prefix) or _CURRENCY_AFTER_NUM_RE.search(suffix):
            continue
        return match.group(1), None

    if allow_unlabeled_malformed:
        candidates = list(_BARE_PIN_BAD_RE.finditer(sanitized_text))
        for match in reversed(candidates):
            prefix = sanitized_text[max(0, match.start() - 24) : match.start()]
            suffix = sanitized_text[match.end() : match.end() + 16]
            if _HOUSE_BEFORE_NUM_RE.search(prefix) or _CURRENCY_AFTER_NUM_RE.search(suffix):
                continue
            return None, match.group(1)

    return None, None


def _extract_city_hint(text: str) -> str | None:
    """Extract canonical city name if one of the supported Indian cities appears."""
    for canonical, pattern in _CITY_PATTERNS:
        if pattern.search(text):
            return canonical
    return None


def _extract_landmark(text: str) -> tuple[str | None, tuple[int, int] | None]:
    """Extract landmark text and the span (including marker) to strip from line1."""
    # Check suffix/postposition style first for Hinglish/Hindi/Tamil ("SBI ATM ke paas").
    suffix_match = _LANDMARK_SUFFIX_RE.search(text)
    if suffix_match:
        landmark_raw = suffix_match.group(1).strip(" ,.:;-।")
        # If multiple clauses bled before the landmark, keep only the final phrase.
        landmark_raw = _LEADING_PREAMBLE_RE.sub("", landmark_raw).strip(" ,.:;-।")
        if landmark_raw and not _PIN_CLAUSE_STRIP_RE.fullmatch(landmark_raw):
            return landmark_raw, suffix_match.span()

    prefix_match = _LANDMARK_PREFIX_RE.search(text)
    if prefix_match:
        landmark_raw = prefix_match.group(1)
        # Stop if a pincode label leaked without a comma inside the same clause.
        landmark_raw = re.split(
            rf"(?i){_WORD_START}(?:pincode|pin\s*code|pin|पिन\s*कोड|पिन|பின்\s*கோடு|பின்){_WORD_END}",
            landmark_raw,
            maxsplit=1,
        )[0]
        landmark_raw = landmark_raw.strip(" ,.:;-।")
        if landmark_raw:
            return landmark_raw, (prefix_match.start(), prefix_match.start(1) + len(landmark_raw))

    return None, None


def _clean_line1_candidate(
    text: str,
    landmark_span: tuple[int, int] | None,
    extracted_pin: str | None,
    invalid_pin: str | None,
) -> str | None:
    """Remove preamble, landmark clause, pincode clause, and trailing filler to isolate line1."""
    working = text
    if landmark_span is not None:
        start, end = landmark_span
        working = f"{working[:start]} , {working[end:]}"

    # Strip labeled pincode clause (never match alphanumeric suffixes like "560038a").
    working = re.sub(
        rf"(?i),?\s*{_WORD_START}"
        r"(?:pincode|pin\s*code|postal\s*code|zip(?:\s*code)?|pin|पिन\s*कोड|पिन|பின்\s*கோடு|பின்)"
        r"(?:\s+is\s+|\s*[:=\-#]\s*|\s+)(?:[0-9]{3}\s[0-9]{3}|[0-9]{3,10})(?![A-Za-z0-9])",
        "",
        working,
    )

    # Strip extracted bare pincode (valid or malformed) when it appears as a standalone token.
    pin_token = extracted_pin or invalid_pin
    if pin_token:
        working = re.sub(rf"(?<![A-Za-z0-9]){re.escape(pin_token)}(?![A-Za-z0-9])", "", working)

    # If an explicit "new/full/correct address:" label exists, start from after the last such label
    # so prior sentences (like "Hi I am ..., my old address ... is wrong.") never bleed into line1.
    label_matches = list(_NEW_ADDR_LABEL_RE.finditer(working))
    if label_matches:
        working = working[label_matches[-1].end() :]

    # Strip embedded phone/email placeholders while preserving sentence-ending periods.
    working = re.sub(
        r"(?i)(?:\b(?:call|phone|mob|mobile|contact|email|mail)\s+)?\[(?:PHONE|EMAIL)\][,\s]*",
        " ",
        working,
    )

    # Strip leading conversational preambles repeatedly ("House no is missing. Full address: ...").
    for _ in range(5):
        stripped = _LEADING_PREAMBLE_RE.sub("", working, count=1)
        if stripped == working:
            break
        working = stripped

    # Also drop any remaining sentence before a colon if it clearly mentions address.
    if ":" in working:
        head, tail = working.split(":", 1)
        if len(head) <= 45 and re.search(r"(?i)(?:address|pata|पता|முகவரி)", head):
            working = tail

    # If a period/danda separates an intro sentence from the actual address, keep the address side.
    parts = [p.strip() for p in re.split(r"(?:[।]|\.(?=\s|$))", working) if p.strip()]
    if len(parts) > 1:
        address_parts = [p for p in parts if _ADDRESS_STRUCT_RE.search(p) or _STREET_NOUN_RE.search(p)]
        if address_parts:
            working = ", ".join(address_parts)

    # Remove trailing filler and normalize commas/spaces.
    working = _TRAILING_FILLER_RE.sub("", working)
    working = re.sub(r"\s*,\s*", ", ", working)
    working = re.sub(r"(?:,\s*){2,}", ", ", working)
    working = re.sub(r"\s{2,}", " ", working)
    working = working.strip(" ,.:;-।\t\n")

    # Strip trailing standalone city token if there is already a rich street line before it.
    if "," in working:
        segments = [seg.strip() for seg in working.split(",") if seg.strip()]
        while len(segments) > 1 and any(pat.fullmatch(segments[-1]) for _, pat in _CITY_PATTERNS):
            segments.pop()
        working = ", ".join(segments)

    # Validate that the candidate genuinely looks like a street address, not "Sorry" or "ok".
    if len(working) < 4:
        return None
    if not (
        re.search(r"[0-9]", working)
        or "," in working
        or _STREET_NOUN_RE.search(working)
    ):
        return None
    # Guard against bare apology/correction words or meta "address is wrong / order ID" sentences.
    if not _STREET_NOUN_RE.search(working) and not _ADDRESS_STRUCT_RE.search(working):
        if re.search(
            r"(?i)\b(?:address\s+is\s+wrong|wrong\s+address|please\s+update|order\s+[A-Za-z0-9]+|awb\s+[A-Za-z0-9]+)\b",
            working,
        ):
            return None
    if not _STREET_NOUN_RE.search(working) and not re.search(
        r"[\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9]{2,}\s*,\s*[\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9]{2,}",
        working,
    ):
        return None

    return working


def parse_address_locally(text: str, existing_partial: dict[str, Any] | None = None) -> ParsedAddress:
    """Parse Indian delivery address updates locally across en, hi, hinglish, and ta.

    Preserves ``line1``, ``landmark``, and ``city_hint`` from ``existing_partial`` on
    standalone follow-up pincode corrections (e.g., ``"Sorry, 411021 hai"``).
    """
    raw = _CONTROL_CHARS_RE.sub("", text or "").strip()
    existing = existing_partial or {}
    has_existing = bool(
        existing.get("line1")
        or existing.get("landmark")
        or existing.get("invalid_pincode")
        or existing.get("has_address_intent")
    )

    if not raw:
        return ParsedAddress(
            line1=existing.get("line1"),
            landmark=existing.get("landmark"),
            pincode=existing.get("pincode"),
            city_hint=existing.get("city_hint"),
            has_address_intent=has_existing,
            invalid_pincode=existing.get("invalid_pincode"),
        )

    sanitized = _strip_decoys_for_pincode(raw)
    explicit_intent = bool(_ADDRESS_INTENT_RE.search(raw))
    has_landmark_marker = bool(_LANDMARK_SUFFIX_RE.search(sanitized) or _LANDMARK_PREFIX_RE.search(sanitized))
    has_struct = bool(_ADDRESS_STRUCT_RE.search(sanitized))
    has_labeled_pin = bool(_LABELED_PINCODE_RE.search(sanitized))
    comma_count = sanitized.count(",")

    is_bare_pin_reply = bool(re.fullmatch(r"\s*[0-9]{4,8}\s*[.!।]*\s*", sanitized))
    is_correction_reply = bool(_CORRECTION_LEAD_RE.search(raw) and (_BARE_PIN_6_RE.search(sanitized) or _BARE_PIN_BAD_RE.search(sanitized)))

    address_intent = (
        explicit_intent
        or has_existing
        or has_labeled_pin
        or (has_landmark_marker and bool(_BARE_PIN_6_RE.search(sanitized)))
        or (has_struct and (has_landmark_marker or has_labeled_pin or comma_count >= 1))
        or (has_labeled_pin and comma_count >= 2)
        or (has_struct and bool(_BARE_PIN_6_RE.search(sanitized) or _BARE_PIN_BAD_RE.search(sanitized)))
    )

    allow_unlabeled = address_intent or has_existing or is_bare_pin_reply or is_correction_reply
    allow_unlabeled_malformed = (
        address_intent
        or has_existing
        or is_bare_pin_reply
        or is_correction_reply
    )

    pincode, invalid_pincode = _extract_pincode(
        sanitized,
        allow_unlabeled=allow_unlabeled,
        allow_unlabeled_malformed=allow_unlabeled_malformed,
    )

    # Standalone pincode only with no address context or existing partial should stay non-intent unless digits look explicit.
    if not address_intent and (pincode or invalid_pincode) and has_existing:
        address_intent = True

    city_hint = _extract_city_hint(sanitized) if address_intent else None
    landmark: str | None = None
    line1: str | None = None
    has_explicit_label = False

    if address_intent:
        # Clean phone/email out before extracting line1/landmark so raw phones never persist in state.
        pii_scrubbed = scrub_pii(split_delivery_time(raw)[0])
        has_explicit_label = bool(_NEW_ADDR_LABEL_RE.search(pii_scrubbed))
        landmark, landmark_span = _extract_landmark(pii_scrubbed)
        if landmark and pincode:
            landmark = re.sub(rf"[\s,\-]*{pincode}$", "", landmark) or None
        # Do not let a pure pincode correction turn pollute line1.
        if not is_bare_pin_reply:
            line1 = _clean_line1_candidate(pii_scrubbed, landmark_span, pincode, invalid_pincode)

    # Merge with existing_partial without overwriting an existing street line on follow-up replies
    # like "No, it's 411021", "नहीं, गलत है, 800012", or "இல்லை, தவறு, 641012".
    existing_line1 = existing.get("line1")
    if existing_line1:
        can_replace_line1 = bool(
            line1
            and (
                has_explicit_label
                or _ADDRESS_STRUCT_RE.search(line1)
                or _STREET_NOUN_RE.search(line1)
            )
        )
        merged_line1 = line1 if can_replace_line1 else existing_line1
    else:
        merged_line1 = line1
    merged_landmark = landmark or existing.get("landmark")
    merged_city = city_hint or existing.get("city_hint")

    if pincode is not None:
        merged_pincode: str | None = pincode
        merged_invalid: str | None = None
    elif invalid_pincode is not None:
        merged_pincode = None
        merged_invalid = invalid_pincode
    else:
        merged_pincode = existing.get("pincode")
        merged_invalid = existing.get("invalid_pincode")

    return ParsedAddress(
        line1=merged_line1,
        landmark=merged_landmark,
        pincode=merged_pincode,
        city_hint=merged_city,
        has_address_intent=address_intent,
        invalid_pincode=merged_invalid,
    )


def _replace_case_insensitive(text: str, needle: str, replacement: str, *, word_bound: bool = False) -> str:
    """Replace literal substring case-insensitively with optional Indic-safe boundaries."""
    cleaned = needle.strip()
    if not cleaned:
        return text
    escaped = re.escape(cleaned)
    if word_bound:
        pattern = re.compile(rf"(?i){_WORD_START}{escaped}{_WORD_END}")
    else:
        pattern = re.compile(rf"(?i){escaped}")
    return pattern.sub(replacement, text)


def redact_for_llm(
    text: str,
    customer_name: str = "",
    stored_address: str = "",
    parsed_addr: ParsedAddress | None = None,
) -> str:
    """Redact phones, emails, tokens, customer and typed names, stored addresses, and typed addresses/landmarks.

    Valid 6-digit pincodes remain visible as non-street routing metadata.
    """
    if not text:
        return ""

    # Strip NUL / ASCII control characters (preserving tabs/newlines and all Indic Unicode codepoints).
    redacted = _CONTROL_CHARS_RE.sub("", text)
    redacted = mask_spoken_phones(scrub_pii(redacted))

    # 1. Stored address (full string + comma segments >= 5 chars excluding bare 6-digit pincodes).
    if stored_address and stored_address.strip():
        full_stored = stored_address.strip()
        if len(full_stored) >= 4:
            redacted = _replace_case_insensitive(redacted, full_stored, "[CURRENT_ADDRESS]")
        for seg in full_stored.split(","):
            seg_clean = seg.strip()
            if len(seg_clean) >= 5 and not is_valid_pincode_format(seg_clean):
                redacted = _replace_case_insensitive(redacted, seg_clean, "[CURRENT_ADDRESS]")

    # 2. Locally extracted new address and landmark.
    if parsed_addr is not None:
        if parsed_addr.line1 and parsed_addr.line1.strip():
            line1_clean = parsed_addr.line1.strip()
            if len(line1_clean) >= 3:
                redacted = _replace_case_insensitive(redacted, line1_clean, "[NEW_ADDRESS]")
            for seg in line1_clean.split(","):
                seg_clean = seg.strip()
                if len(seg_clean) >= 4 and not is_valid_pincode_format(seg_clean):
                    redacted = _replace_case_insensitive(redacted, seg_clean, "[NEW_ADDRESS]")

        if parsed_addr.landmark and parsed_addr.landmark.strip():
            lm_clean = parsed_addr.landmark.strip()
            if len(lm_clean) >= 3:
                redacted = _replace_case_insensitive(redacted, lm_clean, "[LANDMARK]")

    # 3. Customer full name and non-trivial name tokens (length >= 3, excluding common stopwords).
    if customer_name and customer_name.strip():
        full_name = customer_name.strip()
        if len(full_name) >= 3:
            redacted = _replace_case_insensitive(redacted, full_name, "[CUSTOMER]")
        for part in re.split(r"[\s,.'\-]+", full_name):
            part_clean = part.strip()
            if len(part_clean) >= 3 and part_clean.lower() not in _NAME_STOPWORDS:
                redacted = _replace_case_insensitive(redacted, part_clean, "[CUSTOMER]", word_bound=True)

    # 3b. Names the customer typed that we don't have on file (their own or another person's).
    redacted = mask_names(redacted)

    # 4. Defense-in-depth scrubbing for partially parsed or unparsed raw street fragments.
    def _scrub_prefix_landmark(match: re.Match[str]) -> str:
        prefix = match.group(1)
        body = match.group(2)
        if any(tok in body for tok in ("[LANDMARK]", "[NEW_ADDRESS]", "[CURRENT_ADDRESS]")):
            return match.group(0)
        # Preserve trailing pincode metadata if attached without comma.
        pin_split = re.split(
            rf"(?i)(\s+{_WORD_START}(?:pincode|pin\s*code|pin|पिन\s*कोड|पिन|பின்\s*கோடு|பின்)\b.*)",
            body,
            maxsplit=1,
        )
        tail = pin_split[1] if len(pin_split) > 1 else ""
        return f"{prefix}[LANDMARK]{tail}"

    def _scrub_suffix_landmark(match: re.Match[str]) -> str:
        body = match.group(1)
        suffix = match.group(2)
        if any(tok in body for tok in ("[LANDMARK]", "[NEW_ADDRESS]", "[CURRENT_ADDRESS]")):
            return match.group(0)
        return f"[LANDMARK]{suffix}"

    redacted = _DEFENSE_LANDMARK_PREFIX_RE.sub(_scrub_prefix_landmark, redacted)
    redacted = _DEFENSE_LANDMARK_SUFFIX_RE.sub(_scrub_suffix_landmark, redacted)
    redacted = _DEFENSE_HOUSE_COMMA_CLAUSE_RE.sub(r"\1[NEW_ADDRESS]", redacted)
    redacted = _DEFENSE_NUMBERED_UNIT_RE.sub("[NEW_ADDRESS]", redacted)
    redacted = _DEFENSE_STREET_CLAUSE_RE.sub("[NEW_ADDRESS]", redacted)
    redacted = _DEFENSE_LOCALITY_RE.sub("[NEW_ADDRESS]", redacted)

    # Fail-closed masking for explicit "new/full/correct address:" labels when line1 wasn't extracted.
    label_matches = list(_NEW_ADDR_LABEL_RE.finditer(redacted))
    if label_matches and (parsed_addr is None or not parsed_addr.line1):
        prefix = redacted[: label_matches[-1].end()]
        body = redacted[label_matches[-1].end() :]
        masked_parts: list[str] = []
        for seg in body.split(","):
            seg_clean = seg.strip()
            if not seg_clean:
                continue
            if (
                seg_clean in ("[NEW_ADDRESS]", "[LANDMARK]", "[CURRENT_ADDRESS]", "[PHONE]", "[EMAIL]")
                or is_valid_pincode_format(seg_clean)
                or _PIN_CLAUSE_STRIP_RE.fullmatch(seg_clean)
                or any(pat.fullmatch(seg_clean) for _, pat in _CITY_PATTERNS)
            ):
                masked_parts.append(seg_clean)
            elif (
                lm_match := re.match(
                    rf"(?i)^({_WORD_START}(?:near|opposite|opp\.?|behind|beside|landmark)\s*[:\-]?\s*\[LANDMARK\])(.*)$",
                    seg_clean,
                )
            ) is not None:
                lm_head, lm_tail = lm_match.group(1), lm_match.group(2).strip()
                if not lm_tail:
                    masked_parts.append(lm_head)
                elif (
                    is_valid_pincode_format(lm_tail.lstrip(" .:-"))
                    or _PIN_CLAUSE_STRIP_RE.fullmatch(lm_tail.lstrip(" .:-"))
                    or any(pat.fullmatch(lm_tail.lstrip(" .:-")) for _, pat in _CITY_PATTERNS)
                ):
                    masked_parts.append(seg_clean)
                else:
                    masked_parts.append(f"{lm_head} [NEW_ADDRESS]")
            elif (
                lm_raw_match := re.match(
                    rf"(?i)^({_WORD_START}(?:near|opposite|opp\.?|behind|beside|landmark)\s*[:\-]?)\s+.+$",
                    seg_clean,
                )
            ) is not None:
                masked_parts.append(f"{lm_raw_match.group(1)} [LANDMARK]")
            else:
                masked_parts.append("[NEW_ADDRESS]")
        redacted = f"{prefix}{', '.join(masked_parts)}"

    redacted = _REPEATED_NEW_ADDR_RE.sub("[NEW_ADDRESS]", redacted)
    redacted = re.sub(r"\[CURRENT_ADDRESS\](?:\s*,\s*\[CURRENT_ADDRESS\])+", "[CURRENT_ADDRESS]", redacted)

    # Final PII pass in case any replacement exposed a concatenated credential/phone pattern.
    return scrub_pii(redacted)
