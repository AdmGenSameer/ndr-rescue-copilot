"""Cut a delivery time out of a message that also holds an address.

The address never reaches the LLM, so a day said in the same message has to be read here.
Otherwise it is lost, or "deliver Monday morning to" ends up in the street line.
"""

from dataclasses import dataclass
from datetime import date, timedelta
import re

from app.agent.guards import _SLOT_WORDS

_WEEKDAYS = (
    ("monday", "somvar", "somwar", "सोमवार", "திங்கட்கிழமை", "திங்கள்கிழமை", "thingal", "thingalkizhamai"),
    ("tuesday", "mangalvar", "mangalwar", "मंगलवार", "செவ்வாய்க்கிழமை", "செவ்வாய்கிழமை", "sevvai", "chevvai"),
    ("wednesday", "budhvar", "budhwar", "बुधवार", "புதன்கிழமை", "budhan", "pudhan"),
    ("thursday", "guruvar", "guruwar", "गुरुवार", "வியாழக்கிழமை", "வியாழன்", "viyazhan", "vyazhan"),
    ("friday", "shukravar", "shukrawar", "शुक्रवार", "வெள்ளிக்கிழமை", "velli"),
    ("saturday", "shanivar", "shaniwar", "शनिवार", "சனிக்கிழமை", "sani"),
    ("sunday", "ravivar", "raviwar", "itvaar", "itwar", "रविवार", "इतवार", "ஞாயிற்றுக்கிழமை", "nyayiru", "gnayiru"),
)
# Tamil is also typed in Latin letters, with no fixed spelling.
_TAMIL_TOMORROW = (
    *("நாளை", "நாளைக்கு", "naalai", "naalaikku", "naalaiku", "naalaki", "naalaikki"),
    *("nalai", "nalaikku", "nalaiku", "nalaki", "nalaikki"),
)
_TAMIL_DAY_AFTER = ("மறுநாள்", "marunaal", "marunal")
_OFFSETS = {
    0: ("today", "aaj", "आज", "இன்று", "இன்றைக்கு", "இன்னைக்கு", "innaikku", "innaiku", "innikku", "inniku"),
    1: ("tomorrow", "tmrw", "tmw", "kal", "कल", *_TAMIL_TOMORROW),
    2: ("parso", "parson", "परसों", *_TAMIL_DAY_AFTER, "நாளன்னைக்கு", "naalannaikku", "nalannaikku"),
}
_DAYS: dict[str, tuple[str, int]] = {
    **{word: ("weekday", i) for i, words in enumerate(_WEEKDAYS) for word in words},
    **{word: ("offset", offset) for offset, words in _OFFSETS.items() for word in words},
}
_DELIVERY_WORDS = frozenset(
    "deliver delivery redeliver send bring come schedule reschedule "
    "bhej bhejo bhejna bhejiye bhijwa aao aana lao lana le "
    "भेज भेजो भेजें भेजिए भेजना डिलीवर डिलीवरी लाइए लाना "
    "அனுப்பு அனுப்புங்கள் அனுப்பவும் அனுப்பி டெலிவரி கொண்டு கொடுங்கள் "
    "வாங்க அனுப்புங்க கொடுங்க vaanga vanga vaangal vaarunga anuppunga anupunga anuppu "
    "kondu kodunga".split()
)
_FILLERS = frozenset(
    "please pls it this the my order parcel on in by at to for and also can could you slot time day "
    "after before around between am pm "
    "do dena dijiye dijiyega kar karna karo dein ko mein me tak aur ke baad pehle ji baje "
    "दो दें देना दीजिए दीजिएगा कर करें करना करो को में तक और के बाद पहले जी कृपया बजे "
    "வையுங்கள் வாருங்கள் வரவும் செய்யுங்கள் செய்யவும் அன்று தயவுசெய்து மற்றும் நேரத்தில் மணிக்கு "
    "kizhamai kilamai kizhama annikku panna pannunga manikku".split()
)
_DIRECTION_WORDS = frozenset({"to", "at"})
_HOUSE_WORDS = frozenset("flat house plot door room shop no h.no new my old".split())
_CLOCK_WORDS = frozenset({"am", "pm", "baje", "बजे", "மணிக்கு", "manikku"})
_TOKEN_RE = re.compile(r"[A-Za-z0-9\u0900-\u0963\u0966-\u097F\u0B80-\u0BFF][^\s,.;:!?।()]*")
_BREAK_RE = re.compile(r"[,.;:!?।()\n]")
_CLOCK_RE = re.compile(r"\d{1,2}(?:am|pm)")


@dataclass(frozen=True)
class DeliveryTime:
    """A day (``("offset", 1)`` or ``("weekday", 0)``) and a slot, as far as they were said."""

    day: tuple[str, int] | None
    slot: str | None

    def date_from(self, today: date) -> date | None:
        """Return the day meant, which may be a Sunday or out of range."""
        if self.day is None:
            return None
        kind, value = self.day
        return today + timedelta(days=value if kind == "offset" else (value - today.weekday()) % 7)


def _is_time_word(words: list[str], i: int) -> bool:
    word = words[i]
    if word in _DAYS or word in _SLOT_WORDS or word in _DELIVERY_WORDS or word in _FILLERS:
        return True
    if _CLOCK_RE.fullmatch(word):
        return True
    return word.isdigit() and len(word) <= 2 and i + 1 < len(words) and words[i + 1] in _CLOCK_WORDS


def _names_a_time(words: list[str]) -> bool:
    return any(word in _DAYS or word in _SLOT_WORDS for word in words)


def _place_start(words: list[str], lead: int) -> int:
    """Where the place begins: "deliver to Morning Star ..." names one, "to Monday Flat 12" doesn't."""
    after = max((i + 1 for i in range(lead) if words[i] in _DIRECTION_WORDS), default=lead)
    named = words[after:lead]
    if (
        not named
        or not all(word in _DAYS or word in _SLOT_WORDS for word in named)
        or (any(word in _DAYS for word in named) and any(word in _SLOT_WORDS for word in named))
        or words[lead] in _HOUSE_WORDS
        or words[lead][0].isdigit()
    ):
        return lead
    return after


def _is_separate(run: list[str], follows_pincode: bool) -> bool:
    """Tell "deliver Monday to ..." from a street name such as "Sunday Market Road"."""
    has_day = any(word in _DAYS for word in run)
    return _names_a_time(run) and (
        follows_pincode
        or any(word in _DELIVERY_WORDS for word in run)
        or (has_day and any(word in _SLOT_WORDS for word in run))
    )


def _read(words: list[str]) -> tuple[set[tuple[str, int]], set[str]]:
    days = set()
    for i, word in enumerate(words):
        if word == "tomorrow" and words[max(0, i - 2) : i] == ["day", "after"]:
            days.add(("offset", 2))
        elif word in _TAMIL_TOMORROW and i + 1 < len(words) and words[i + 1] in _TAMIL_DAY_AFTER:
            continue
        elif word in _DAYS:
            days.add(_DAYS[word])
    return days, {_SLOT_WORDS[word] for word in words if word in _SLOT_WORDS}


def split_delivery_time(text: str) -> tuple[str, DeliveryTime | None]:
    """Return the text without its delivery-time phrases, and the time they named.

    A phrase is cut only from the edge of a comma- or sentence-separated part. Two different
    days or slots give None for that field instead of a guess.
    """
    tokens = list(_TOKEN_RE.finditer(text))
    parts: list[list[re.Match[str]]] = []
    for token in tokens:
        if not parts or _BREAK_RE.search(text[parts[-1][-1].end() : token.start()]):
            parts.append([])
        parts[-1].append(token)

    cuts: list[tuple[int, int]] = []
    days: set[tuple[str, int]] = set()
    slots: set[str] = set()
    for part in parts:
        words = [token.group().lower() for token in part]
        known = [_is_time_word(words, i) for i in range(len(words))]
        lead = next((i for i, ok in enumerate(known) if not ok), len(words))
        tail = len(words) - next((i for i, ok in enumerate(reversed(known)) if not ok), len(words))
        if lead == len(words):
            runs = [(0, lead)] if _names_a_time(words) else []
        else:
            lead = _place_start(words, lead)
            runs = [
                (a, b)
                for a, b in ((0, lead), (tail, len(words)))
                if a < b
                and _is_separate(words[a:b], a > 0 and bool(re.fullmatch(r"\d{6}", words[a - 1])))
            ]
        for a, b in runs:
            cuts.append((part[a].start(), part[b - 1].end()))
            found_days, found_slots = _read(words[a:b])
            days |= found_days
            slots |= found_slots
    if not cuts:
        return text, None

    rest = ""
    position = 0
    for start, end in cuts:
        rest = f"{rest}{text[position:start]}".rstrip(" ,")
        position = end
    rest = f"{rest}{text[position:]}".strip(" ,")
    return rest, DeliveryTime(
        day=days.pop() if len(days) == 1 else None, slot=slots.pop() if len(slots) == 1 else None
    )
