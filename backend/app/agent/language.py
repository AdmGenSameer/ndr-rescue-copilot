"""Language selection and dynamic switching for English, Hindi, Hinglish, and Tamil."""

import re

from app.models.schema import Language

# Exact dataset city -> default language mapping (with common aliases).
CITY_LANGUAGE_MAP: dict[str, Language] = {
    "chennai": Language.TA,
    "madras": Language.TA,
    "coimbatore": Language.TA,
    "delhi": Language.HI,
    "new delhi": Language.HI,
    "jaipur": Language.HI,
    "lucknow": Language.HI,
    "mumbai": Language.HI,
    "bombay": Language.HI,
    "patna": Language.HI,
    "bengaluru": Language.EN,
    "bangalore": Language.EN,
    "hyderabad": Language.EN,
    "pune": Language.EN,
}

_LANGUAGE_ALIASES: dict[str, Language] = {
    "en": Language.EN,
    "english": Language.EN,
    "hi": Language.HI,
    "hindi": Language.HI,
    "hinglish": Language.HINGLISH,
    "ta": Language.TA,
    "tamil": Language.TA,
}

_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_TAMIL_RE = re.compile(r"[\u0B80-\u0BFF]")
_LATIN_WORD_RE = re.compile(r"[a-zA-Z]+")

# Unambiguous Roman-script Hindi lexical markers (excludes short English collisions like "no", "do", "hi").
_HINGLISH_MARKERS = frozenset(
    {
        "hai",
        "hain",
        "nahi",
        "nahin",
        "nhi",
        "haan",
        "han",
        "hanji",
        "hoon",
        "hun",
        "kal",
        "parso",
        "aaj",
        "subah",
        "dopahar",
        "shaam",
        "mera",
        "meri",
        "mere",
        "pata",
        "galat",
        "sahi",
        "paas",
        "saamne",
        "samne",
        "piche",
        "peeche",
        "karo",
        "karna",
        "karke",
        "karta",
        "karti",
        "bhej",
        "bhejo",
        "bhejna",
        "chahiye",
        "dijiye",
        "dejiye",
        "lunga",
        "lungi",
        "wapas",
        "jao",
        "jaao",
        "aao",
        "bhaiya",
        "kya",
        "kyun",
        "kyu",
        "toh",
        "phir",
        "pehle",
        "abhi",
        "bekaar",
        "bekar",
        "pagal",
        "dimaag",
        "dimag",
        "khao",
        "accha",
        "achha",
        "batao",
        "jeeta",
        "kaun",
        "theek",
        "thik",
        "sakta",
        "sakti",
        "sakte",
        "maine",
        "mujhe",
        "aap",
        "aapko",
        "tum",
        "ghar",
        "paise",
        "paisa",
        "shukriya",
        "dhanyawad",
        "kripya",
        "yeh",
        "woh",
        "mein",
        "mat",
        "baar",
        "maaf",
        "kijiye",
        "tha",
        "thi",
        "chhoot",
        "chhut",
        "ruko",
        "pakka",
        "bilkul",
        "lekin",
        "magar",
        "wala",
        "wali",
        "gaya",
        "gayi",
        "aaya",
        "aayi",
        "raha",
        "rahi",
        "bakwas",
        "bakwaas",
        "faltu",
        "ghatiya",
        "nagad",
    }
)

# Tamil typed in Latin letters. Words that are also Hindi or part of place names are left out.
_ROMAN_TAMIL_MARKERS = frozenset(
    "naalai naalaikku naalaiku naalaki naalaikki nalaikku nalaiku innaikku innaiku innikku "
    "marunaal kaalaila kaalaiyil maalaila saayangalam sayangalam madhiyam mathiyam "
    "vaanga anuppunga anupunga venum vendam vendaam illai irukku enakku enga pannunga mudiyuma "
    "mugavari kodunga romba aama seri".split()
)

# Words of an English sentence, as opposed to a street line written in Latin letters.
_ENGLISH_SENTENCE_RE = re.compile(
    r"(?i)\b(?:please|pls|my|i|i'm|is|it|this|the|to|send|deliver|change|update|correct|wrong|"
    r"moved|live|can|you|will|want|need)\b"
)

_HINGLISH_PHRASE_RE = re.compile(
    r"(?i)\b(?:band\s+karo|kar\s+do|de\s+do|le\s+lo|ke\s+paas|ke\s+saamne|ke\s+samne|ke\s+piche|ke\s+peeche|ghar\s+pe|poora\s+address|pura\s+address)\b"
)

# Short neutral tokens that should preserve the active conversation language.
_NEUTRAL_TOKENS = frozenset(
    {
        "yes",
        "yeah",
        "yep",
        "y",
        "ok",
        "okay",
        "k",
        "sure",
        "fine",
        "correct",
        "right",
        "confirm",
        "confirmed",
        "no",
        "nope",
        "n",
        "wrong",
        "cancel",
        "stop",
        "unsubscribe",
        "hi",
        "hello",
        "hey",
        "thanks",
        "thank",
        "you",
        "sorry",
        "pls",
        "please",
        "morning",
        "afternoon",
        "evening",
        "upi",
        "cod",
        "cash",
        "it",
        "is",
        "done",
        "pin",
        "pincode",
    }
)


def initial_language_for_shipment(preferred_language: str | None, city: str) -> Language:
    """Resolve initial language from explicit preference, falling back to dataset city map."""
    if preferred_language is not None:
        normalized_pref = str(preferred_language).strip().lower()
        if normalized_pref in _LANGUAGE_ALIASES:
            return _LANGUAGE_ALIASES[normalized_pref]

    if city:
        normalized_city = " ".join(city.strip().lower().split())
        if normalized_city in CITY_LANGUAGE_MAP:
            return CITY_LANGUAGE_MAP[normalized_city]

    return Language.EN


def detect_language(text: str, fallback: Language) -> Language:
    """Detect customer language from script/markers, preserving fallback on short neutral turns."""
    cleaned = (text or "").strip()
    if not cleaned:
        return fallback

    if _TAMIL_RE.search(cleaned):
        return Language.TA
    if _DEVANAGARI_RE.search(cleaned):
        return Language.HI

    words = [w.lower() for w in _LATIN_WORD_RE.findall(cleaned)]
    if not words:
        return fallback

    if _HINGLISH_PHRASE_RE.search(cleaned) or any(w in _HINGLISH_MARKERS for w in words):
        return Language.HINGLISH

    if any(w in _ROMAN_TAMIL_MARKERS for w in words):
        return Language.TA

    # Preserve fallback on short neutral acknowledgements (e.g. "yes", "ok", "STOP", "Sorry, 400021").
    if len(words) <= 3 and all(w in _NEUTRAL_TOKENS for w in words):
        return fallback

    return Language.EN


def keeps_language_with_address(text: str, current: Language) -> bool:
    """Tell whether a street line in Latin letters leaves the chat's language as it was.

    Hindi and Tamil may be only a guess from the city, so an English sentence still switches them.
    """
    if current == Language.HINGLISH:
        return True
    return current in (Language.HI, Language.TA) and not _ENGLISH_SENTENCE_RE.search(text)
