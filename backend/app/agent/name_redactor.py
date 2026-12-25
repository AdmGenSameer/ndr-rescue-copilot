"""Mask names and spelled-out phone numbers a customer types, before any LLM sees them.

Names are found by the words around them ("my name is ...", "neighbour ..."), so an unusual
name works and an ordinary sentence is left alone. When unsure we mask: losing one word costs a
clarifying question, while leaking a name breaks the zero-PII rule.
"""

import re
import unicodedata

from app.agent.guards import has_delivery_signal

_CUSTOMER = "[CUSTOMER]"
_THIRD_PARTY = "[NAME]"

# The danda (U+0964/U+0965) is punctuation, not part of a word.
_LETTER = r"A-Za-z\u00C0-\u024F\u0900-\u0963\u0970-\u097F\u0B80-\u0BE5"
_START = rf"(?<![{_LETTER}0-9\[])"
_END = rf"(?![{_LETTER}0-9])"
_NAME_WORD = rf"[{_LETTER}][{_LETTER}'\-]*"
_NEXT_WORD_RE = re.compile(rf"(?:\s+|\s*\.\s*(?=[A-Z][A-Za-z]))?({_NAME_WORD})")
_MAX_NAME_WORDS = 3

# Words that can follow a cue but are not a name. A name ends at the first of these.
_NOT_A_NAME = frozenset(
    """
    a an the and or but so if as at in on of to by for from with near after before till until around
    i me my mine we us our you your he him his she her they them their it its this that these those
    is am are was were be been being will would can could shall should may might must do does did
    has have had not no nor yes ok okay please pls thanks thank sorry hi hello hey sir madam ji
    here there now then today tomorrow later soon again also only just back when where what who
    why how which because since while still already once anyone someone somebody anybody nobody
    everyone any some all both either other another same new old
    said says told took take takes taken receive received receives collect collected collects pick
    picks picked accept accepted accepts refused refuse want wants need needs know knows come comes
    came coming go goes going gone give gives gave send sends sent call calls called calling
    deliver delivers delivered delivery deliveries reschedule cancel return keep keeps leave leaves
    left got get gets let make makes try tries hold wait stop speak speaking talk
    wrong incorrect correct right different missing changed spelled written printed mentioned
    busy free away out home available unavailable sick ill unwell late ready sure fine good happy
    angry upset waiting travelling traveling working sleeping interested not
    house home flat door place shop office building gate address side number phone mobile order
    parcel package item items product customer support care reception desk staff
    neighbour neighbor neighbours neighbors wife husband brother sister mother father mom mum dad
    son daughter friend uncle aunty aunt roommate flatmate colleague cousin maid family parents
    watchman guard security driver rider boy guy man person agent
    hai hain h tha thi the ho hoon hu hun hoga hogi rahega rahegi raha rahi rahe ka ke ki ko se ne
    par pe mein me main mera meri mere aap aapka aapki tum hum ham woh wo ye yeh koi kisi usko unko
    isko inko mujhe unke uske iske apne apna aur ya lekin magar toh to bhi hi na nahi nahin nhi haan
    galat sahi ghar kal parso aaj abhi baad pehle subah dopahar shaam sham raat wala wale
    bol bolo baat kar karo karna karke de do dena dijiye le lo lena lega legi lenge bhej bhejo
    aa aao aana jao jaana chahiye wapas parcel saaman bhai bhaiya behen didi papa mummy mumma maa
    padosi sab
    है हैं था थी थे हो हूँ हूं होगा होगी रहेगा रहेगी रहा रही रहे का के की को से ने पर में और या
    लेकिन भी ही तो न ना नहीं नही मत मैं मेरा मेरी मेरे मुझे आप आपका आपकी तुम हम वह वो यह ये कोई
    किसी उसको उनको उसे उन्हें उनके उसके इसे इसको अपने गलत ग़लत सही घर दुकान ऑफिस गेट पास साहब जी
    बोल बात कर करो करना दे दो देना दीजिए ले लो लेना लेगा लेगी लेंगे भेज भेजो आ आओ आना आइए जाओ
    चाहिए वापस पार्सल सामान ऑर्डर अभी बाद पहले भाई भैया बहन पापा मम्मी माँ मां पति पत्नी बेटा बेटी
    दोस्त चाचा चाची पड़ोसी गार्ड वॉचमैन सिक्योरिटी सब
    என் எனது எனக்கு என்னை நான் நீங்கள் அவர் அவள் அவன் இது அது இல்லை இல்ல ஆம் ஆனால் மற்றும் தவறு
    வேண்டும் வேண்டாம் வீடு வீட்டில் கொடுங்கள் கொடு அனுப்புங்கள் வாருங்கள் வாங்க இப்போது பிறகு
    பேசுகிறேன் பேசறேன் பார்சல் ஆர்டர் முகவரி தயவுசெய்து
    """.split()
)
_NOT_A_NAME_NFC = frozenset(unicodedata.normalize("NFC", word) for word in _NOT_A_NAME)

_RELATION = (
    r"(?:wife|husband|brother|sister|mother|father|mom|mum|dad|son|daughter|friend|uncle|aunty|aunt|"
    r"roommate|flatmate|colleague|cousin|maid|watchman|guard|bhai|behen|didi|papa|mummy|maa)"
)
_NEIGHBOUR = (
    r"(?:neighbou?rs?|padosi|(?:पड\u093Cोसी|प\u095Cोसी)|பக்கத்து\s+வீட்டு(?:க்காரர்)?)"
)
_NAMED = r"(?:'s)?\s+(?:name\s+is|named|called|ka\s+na+m|का\s+नाम)"

# After these cues the next words are a name in any letter case.
_SELF_ANY_CASE_RE = re.compile(
    rf"(?i){_START}(?:"
    r"(?:my\s+(?:full\s+|good\s+)?name(?:\s+is|'s)?|mera\s+(?:poora\s+|pura\s+)?na+m|"
    r"मेरा\s+(?:पूरा\s+)?नाम|என்\s+(?:பெயர்|பேர்)|எனது\s+பெயர்)\s*[:\-]?(?:\s*not\b)?"
    rf"){_END}"
)
_OTHER_ANY_CASE_RE = re.compile(
    rf"(?i){_START}(?:(?:{_RELATION}|{_NEIGHBOUR}){_NAMED}|{_NEIGHBOUR}\s*,?|"
    r"(?:his|her|their|uska|unka|iska|उसका|उनका)\s+(?:name\s+is|na+m|नाम))"
    rf"{_END}"
)
# After these cues only a capitalised word is taken as a name.
_OTHER_CAPITAL_RE = re.compile(
    rf"(?i){_START}(?:"
    rf"{_RELATION}\s*,?|"
    r"(?:give|hand|leave)\s+(?:(?:it|this|the\s+(?:parcel|package|order))\s+)?(?:over\s+)?(?:to|with)|"
    r"ask\s+for|call|contact|(?:speak|talk)\s+(?:to|with)|mr|mrs|ms|dr|shri|smt"
    rf"){_END}\.?"
)

_CAP_NAME = rf"[A-Z][{_LETTER}'\-]*(?:\s+[A-Z][{_LETTER}'\-]*){{0,2}}"
# "I am Farhan, ..." / "This is Sunita speaking": only when nothing else can follow a name.
_SELF_INTRO_RE = re.compile(
    rf"{_START}((?i:i\s+am|i'm|this\s+is)\s+)({_CAP_NAME})"
    r"(?=\s*(?:[,.!।]|$|(?i:speaking|here|from|his|her)\b))"
)
_SPEAKING_RE = re.compile(
    rf"{_START}((?i:main|mai|मैं|நான்)\s+)({_NAME_WORD}(?:\s+{_NAME_WORD})?)"
    r"(?=\s+(?:(?i:bol|baat\s+kar)|बोल|बात\s+कर|பேசு|பேசற))"
)
# The name comes first: "Dinesh ko de dena", "Ramesh will collect it".
_HAND_TO_RE = re.compile(
    rf"{_START}({_CAP_NAME}|[\u0900-\u0963]+)"
    r"(?=\s+(?:(?i:ko\s+(?:de|dena|dijiye)|le\s+leg[ai]|lega|legi|will\s+(?:take|receive|collect|pick|accept))\b|"
    r"को\s+(?:दे|दीजिए)|ले\s+लेग))"
)
_TA_HAND_TO_RE = re.compile(rf"{_START}([\u0B80-\u0BE5]+(?:ிடம்|கிட்ட))(?=\s+கொடு)")
_TA_PRONOUN_RE = re.compile(r"^(?:என்|அவ|இவ|உங்க|எங்க|யார்|மனைவி|கணவ|அம்மா|அப்பா|அண்ண|தம்பி|வாட்ச்)")


def _is_name(word: str) -> bool:
    lowered = unicodedata.normalize("NFC", word.lower()).strip("'-")
    if lowered.endswith("'s"):
        lowered = lowered[:-2]
    return bool(lowered) and lowered not in _NOT_A_NAME_NFC and not has_delivery_signal(word)


def _mask_after_cue(text: str, cue_re: re.Pattern[str], placeholder: str, *, capital_only: bool) -> str:
    """Mask up to three name words that directly follow each cue."""
    out: list[str] = []
    pos = 0
    for cue in cue_re.finditer(text):
        if cue.start() < pos:
            continue
        cursor = cue.end()
        # A stored name part may already be masked: "my name is [CUSTOMER] Reddy".
        already = re.compile(r"(?:\s*\[(?:CUSTOMER|NAME)\])+").match(text, cursor)
        begin = already.end() if already else cursor
        end = begin
        for _ in range(_MAX_NAME_WORDS):
            word = _NEXT_WORD_RE.match(text, end)
            if word is None or not _is_name(word.group(1)):
                break
            if capital_only and not word.group(1)[0].isupper():
                break
            end = word.end(1)
        if end == begin:
            continue
        lead = " " if text[begin : begin + 1].isspace() else ""
        out += [text[pos:begin], "" if already else f"{lead}{placeholder}"]
        pos = end
    out.append(text[pos:])
    return "".join(out)


def _mask_group(text: str, pattern: re.Pattern[str], placeholder: str) -> str:
    """Mask the pattern's last group when every word in it could be a name."""

    def _replace(match: re.Match[str]) -> str:
        name = match.group(match.lastindex or 0)
        if not all(_is_name(word) for word in name.split()):
            return match.group(0)
        return match.group(0)[: -len(name)] + placeholder

    return pattern.sub(_replace, text)


def mask_names(text: str) -> str:
    """Mask self-introductions as ``[CUSTOMER]`` and other people's names as ``[NAME]``."""
    masked = text.replace("’", "'")
    masked = _mask_after_cue(masked, _SELF_ANY_CASE_RE, _CUSTOMER, capital_only=False)
    masked = _mask_group(masked, _SELF_INTRO_RE, _CUSTOMER)
    masked = _mask_group(masked, _SPEAKING_RE, _CUSTOMER)
    masked = _mask_after_cue(masked, _OTHER_ANY_CASE_RE, _THIRD_PARTY, capital_only=False)
    masked = _mask_after_cue(masked, _OTHER_CAPITAL_RE, _THIRD_PARTY, capital_only=True)
    masked = _mask_group(masked, _HAND_TO_RE, _THIRD_PARTY)
    return _TA_HAND_TO_RE.sub(
        lambda m: m.group(0) if _TA_PRONOUN_RE.match(m.group(1)) else _THIRD_PARTY, masked
    )


_DIGIT_WORDS = (
    "zero|oh|one|two|three|four|five|six|seven|eight|nine|"
    "shunya|ek|do|teen|tin|char|chaar|paanch|panch|che|chhe|chhah|chah|saat|sat|aath|ath|nau|"
    "शून्य|ज़ीरो|जीरो|एक|दो|तीन|चार|पांच|पाँच|छह|छः|छे|सात|आठ|नौ|"
    "वन|टू|थ्री|फोर|फाइव|सिक्स|सेवन|एट|नाइन|"
    "பூஜ்யம்|பூஜ்ஜியம்|ஜீரோ|ஒன்று|ஒண்ணு|இரண்டு|ரெண்டு|மூன்று|மூணு|நான்கு|நாலு|ஐந்து|அஞ்சு|"
    "ஆறு|ஏழு|எட்டு|ஒன்பது"
)
_REPEAT_WORDS = {"double": 2, "डबल": 2, "டபுள்": 2, "triple": 3, "ट्रिपल": 3}
_PHONE_TOKEN = rf"(?:{_DIGIT_WORDS}|{'|'.join(_REPEAT_WORDS)}|\d{{1,3}})"
_PHONE_RUN_RE = re.compile(
    rf"(?i)(?<![{_LETTER}0-9])\+?{_PHONE_TOKEN}(?:[\s,.\-]+{_PHONE_TOKEN}){{3,}}(?![{_LETTER}0-9])"
)
_INDIC_DIGITS_RE = re.compile(r"[०-९௦-௯](?:[\s\-]?[०-९௦-௯]){7,}")


def mask_spoken_phones(text: str) -> str:
    """Mask phone numbers written as words or spaced-out digits; a six-digit pincode survives."""

    def _replace(match: re.Match[str]) -> str:
        digits, repeat, spelled = 0, 1, False
        for token in re.split(r"[\s,.\-+]+", match.group(0).lower()):
            if not token:
                continue
            if token in _REPEAT_WORDS:
                repeat = _REPEAT_WORDS[token]
                continue
            if token.isdigit():
                digits += len(token)
            else:
                digits += repeat
                spelled = True
            repeat = 1
        return "[PHONE]" if digits >= (8 if spelled else 10) else match.group(0)

    return _INDIC_DIGITS_RE.sub("[PHONE]", _PHONE_RUN_RE.sub(_replace, text))
