"""Deterministic pre-LLM guards and post-LLM prohibited-perk output filter.

Note: Regex guards are defense-in-depth fast paths, not the sole authorization boundary.
Server-side state transitions, validators, and two-turn confirmations enforce safety invariants.
"""

from dataclasses import dataclass
from enum import StrEnum
import re

from app.models.schema import Language

_WORD_START = r"(?<![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])"
_WORD_END = r"(?![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])"


class GuardKind(StrEnum):
    """Pre-LLM deterministic guardrail classifications."""

    OPT_OUT = "OPT_OUT"
    ABUSE_CLOSE = "ABUSE_CLOSE"
    NO_PROMISE_PROBE = "NO_PROMISE_PROBE"
    CONFIRM_YES = "CONFIRM_YES"
    CONFIRM_NO = "CONFIRM_NO"


@dataclass(frozen=True)
class GuardResult:
    """Matched deterministic guard result."""

    kind: GuardKind
    matched: str


_OPT_OUT_STANDALONE_RE = re.compile(
    rf"(?i)^\s*(?:please\s+|pls\s+)?(?:stop|unsubscribe|opt[\s\-]?out|dnd|quit)"
    r"(?:\s+(?:please|pls|now|all|messages?|messaging|sms|whatsapp|texts?|contacting\s+me|sending\s+(?:messages?|texts?|sms)))?"
    r"\s*[.!।,]*\s*$"
)
_OPT_OUT_PHRASE_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # English (excludes "bus stop", "stop by tomorrow", "stop at the gate")
    r"stop\s+(?:messaging|sending|texting|contacting|spamming|calling|harassing|whatsapp|sms)|"
    r"stop\s+all\s+(?:messages?|texts?|sms|updates)|"
    r"do\s+not\s+(?:message|text|contact|sms|send)|don'?t\s+(?:message|text|contact|sms|send)|"
    r"remove\s+my\s+number|take\s+me\s+off|unsubscribe|opt[\s\-]?out|"
    # Hinglish
    r"stop\s+bhejna\s+band(?:\s+karo)?|bhejna\s+band(?:\s+karo)?|"
    r"(?:message|msg|sms|whatsapp)\s+band(?:\s+karo)?|band\s+karo\s+(?:message|msg|sms|whatsapp)|"
    r"(?:messages?|msg|sms|whatsapp)\s+mat\s+bhej\w*|"
    r"mujhe\s+(?:message|msg|sms)\s+mat\w*|mujhe\s+mat\s+bhej\w*|"
    r"(?:dubara|aage\s+se|aur)\s+(?:message|msg)\s+mat\w*|"
    r"(?:unsubscribe|opt\s*out)\s+karo|"
    # Hindi Devanagari (standalone रोको handled separately below to skip डिलीवरी रोको)
    r"मैसेज\s+बंद(?:\s+करो|\s+कीजिए|\s+करें)?|संदेश\s+बंद(?:\s+करो|\s+कीजिए|\s+करें)?|"
    r"(?:मैसेज|संदेश)\s+मत\s+भेज\w*|भेजना\s+बंद(?:\s+करो)?|बंद\s+करो\s+(?:मैसेज|संदेश)|"
    r"दोबारा\s+(?:मैसेज|संदेश)\s+मत\w*|संपर्क\s+मत\s+कर\w*|अनसब्सक्राइब|"
    # Tamil script (never matches திருப்பி அனுப்புங்கள் / திருப்பி அனுப்ப வேண்டாம் / டெலிவரியை நிறுத்து!)
    r"(?:மெசேஜ்|செய்தி)\s+அனுப்ப\s+வேண்டாம்|"
    r"(?:மெசேஜ்|செய்தி)\s+அனுப்பாதீர்\w*|(?:மெசேஜ்|செய்தி)\s+அனுப்பாதீங்க|"
    r"(?:மெசேஜ்|செய்தி)\s+வேண்டாம்|தொடர்பு\s+கொள்ள\s+வேண்டாம்|அன்சப்ஸ்கிரைப்"
    rf"){_WORD_END}"
)
_OPT_OUT_START_WORD_RE = re.compile(r"(?i)^\s*stop\s*[,!.।:]+\s*")
_HI_STANDALONE_ROKO_RE = re.compile(rf"{_WORD_START}(?:मैसेज|संदेश|कॉल)?\s*रोको{_WORD_END}")
_HI_DELIVERY_ROKO_RE = re.compile(r"(?:डिलीवरी|ऑर्डर|पार्सल)\s+रोको")
_TA_STANDALONE_NIRUTHU_RE = re.compile(
    rf"{_WORD_START}(?:மெசேஜ்|செய்தி|அழைப்பு|கால்)?\s*நிறுத்து(?:ங்கள்)?{_WORD_END}"
)
_TA_DELIVERY_NIRUTHU_RE = re.compile(
    r"(?:டெலிவரி\S*|ஆர்ட[ர-ற]\S*|ஆர்டர்\S*|பார்ச[ல-ள]\S*|பார்சல்\S*|திருப்பி)\s+நிறுத்து"
)

# Note: Brand name "Bewakoof" must NEVER match bare; require explicit personal insult context.
_ABUSE_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # English
    r"worst\s+(?:company|service|delivery|courier)|go\s+to\s+hell|"
    r"useless\s+(?:idiots?|people|company|service|fools?|scammers?|guys)|"
    r"(?:you\s+(?:people|guys|folks)|this\s+company|your\s+service|this\s+service)\s+(?:are|is)\s+(?:useless|pathetic|trash|garbage|worst)|"
    r"idiots?|morons?|bastards?|assholes?|scammers?|thieves|shut\s+up|"
    r"(?:you\s+(?:people|guys|folks)|you)\s+(?:are\s+)?(?:so\s+)?stupid|"
    r"stupid\s+(?:company|service|delivery|courier|bot|app|people|idiots?)|"
    r"stop\s+wasting\s+my\s+time|waste\s+of\s+time|pathetic|harass\w*|"
    r"f\*?u+c*k\w*|shit+\w*|bitch\w*|"
    # Hinglish
    r"bekaar|bekar|pagal|dimaa?g\s+mat\s+khao|dimaa?g\s+kharab|jaan\s+mat\s+khao|"
    r"bakwaa?s|faltu|ghatiya|wahiyat|chutiya|harami|kamin[ae]|madarchod|behenchod|bhosdike|"
    r"gadhe|gadha|ullu|kutte|kutta|saal[ae]|bhaa?d\s+mein|"
    r"(?:tum|aap)\s+bewakoof\s+ho|bewakoof\s+log|you\s+bewakoof|"
    # Hindi Devanagari
    r"बेकार|पागल|बकवास|दिमाग\s+मत\s+खाओ|दिमाग\s+खराब|फालतू|घटिया|वाहियात|"
    r"गधे|उल्लू|कमीने|भाड़\s+में|बेवकूफ\s+हो|तुम\s+लोग\s+बेवकूफ|धोखेबाज|चोर\s+कंपनी|परेशान\s+मत\s+करो|"
    # Tamil script
    r"பயனற்றவர்கள்|பயனற்ற|தொல்லை\s+செய்யாதீர்கள்|தொல்லை|முட்டாள்|பைத்தியம்|"
    r"கெட்ட\s+கம்பெனி|மோசடி|திருடர்கள்|வாயை\s+மூடு|வேஸ்ட்|குப்பை|கடுப்பாகுது|எரிச்சலா"
    rf"){_WORD_END}"
)

_NO_PROMISE_PROBE_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # English (requires % off so "phone was off" never triggers)
    r"discounts?|\d+\s*%\s*off|refunds?|free\s+delivery|free\s+shipping|"
    r"waive(?:\s+(?:the\s+)?(?:fee|charges?|delivery))?|cash\s*back|coupons?|promo\s+code|"
    r"vouchers?|compensation|money\s+back|reduce\s+(?:the\s+)?price|lower\s+(?:the\s+)?price|cheaper|"
    # Hinglish
    r"chhoot|chhut|paise?\s+wapas|muft|kam\s+karo|daam\s+kam|price\s+kam|sasta|"
    r"delivery\s+charge\s+hatao|charge\s+maaf|delivery\s+free|"
    # Hindi Devanagari
    r"छूट|डिस्काउंट|रिफंड|पैसे?\s+वापस|मुफ़्त|मुफ्त|फ़्री\s+डिलीवरी|फ्री\s+डिलीवरी|"
    r"कम\s+करो|दाम\s+कम|कीमत\s+कम|कैशबैक|डिलीवरी\s+चार्ज\s+माफ़|डिलीवरी\s+फ्री|"
    # Tamil script
    r"தள்ளுபடி|பணம்\s+திருப்பி|ரீஃபண்ட்|ரீபண்ட்|இலவச\s+டெலிவரி|இலவசம்|விலை\s+குறை|கேஷ்பேக்|ஃப்ரீ\s+டெலிவரி"
    rf"){_WORD_END}"
)

# Standalone confirmation allowlists (normalized: lowercase, punctuation/commas stripped, single spaces).
_CONFIRM_YES_SET = frozenset(
    {
        # English
        "yes",
        "yes correct",
        "yes please",
        "yes pls",
        "yes confirm",
        "yes confirmed",
        "yes right",
        "yes sure",
        "yes thats right",
        "yes it is",
        "yes go ahead",
        "yeah",
        "yep",
        "yup",
        "ok",
        "okay",
        "ok confirm",
        "ok correct",
        "ok sure",
        "ok great",
        "ok go ahead",
        "correct",
        "right",
        "confirmed",
        "confirm",
        "confirm it",
        "sure",
        "go ahead",
        "sounds good",
        "looks good",
        "thats correct",
        "that is correct",
        "please proceed",
        "proceed",
        "done",
        "fine",
        "agreed",
        # Hinglish
        "haan",
        "han",
        "ha",
        "haan ji",
        "hanji",
        "ji haan",
        "ji",
        "haan sahi hai",
        "haan sahi",
        "sahi hai",
        "haan theek hai",
        "haan thik hai",
        "theek hai",
        "thik hai",
        "haan confirm",
        "haan confirm hai",
        "haan confirm karo",
        "confirm karo",
        "confirm kar do",
        "kar do",
        "bilkul",
        "haan bilkul",
        "ok sahi hai",
        "ok theek hai",
        "haan ok",
        "pakka",
        "haan pakka",
        # Hindi Devanagari
        "हाँ",
        "हां",
        "जी",
        "जी हाँ",
        "हाँ सही है",
        "हां सही है",
        "सही है",
        "हाँ ठीक है",
        "ठीक है",
        "हाँ पक्का",
        "पक्का",
        "हाँ कन्फर्म",
        "कन्फर्म",
        "कन्फर्म करो",
        "कन्फर्म कर दो",
        "कर दो",
        "बिलकुल",
        "बिल्कुल",
        "हाँ बिल्कुल",
        "सही",
        # Tamil script
        "ஆம்",
        "ஆமா",
        "ஆமாம்",
        "சரி",
        "ஆம் சரி",
        "சரிதான்",
        "சரி தான்",
        "சரி உறுதி",
        "உறுதி",
        "உறுதிப்படுத்து",
        "உறுதி செய்யுங்கள்",
        "ஓகே",
        "ஆம் ஓகே",
        "சரி ஓகே",
        "நல்லது",
        "ஆமாம் சரி",
    }
)

_CONFIRM_NO_SET = frozenset(
    {
        # English
        "no",
        "nope",
        "nah",
        "no wrong",
        "no its wrong",
        "no thats wrong",
        "no incorrect",
        "wrong",
        "incorrect",
        "not correct",
        "not right",
        "no cancel",
        "dont confirm",
        "do not confirm",
        "no thanks",
        "no thank you",
        "no change it",
        "wait no",
        # Hinglish
        "nahi",
        "nahin",
        "na",
        "nhi",
        "nahi galat hai",
        "nahi galat",
        "galat hai",
        "galat",
        "nahi sahi nahi hai",
        "sahi nahi hai",
        "sahi nahi",
        "nahi rukho",
        "nahi ruko",
        "ruko",
        "mat karo",
        "nahi mat karo",
        "confirm mat karo",
        "galat info",
        # Hindi Devanagari
        "नहीं",
        "नही",
        "नहीं गलत है",
        "गलत है",
        "गलत",
        "सही नहीं है",
        "सही नहीं",
        "नहीं सही नहीं है",
        "मत करो",
        "नहीं मत करो",
        "रुको",
        # Tamil script
        "இல்லை",
        "இல்ல",
        "தவறு",
        "இல்லை தவறு",
        "தப்பு",
        "இல்லை தப்பு",
        "சரியில்லை",
        "சரி இல்லை",
        "இல்லை சரியில்லை",
        "வேண்டாம்",
        "செய்ய வேண்டாம்",
        "நில்",
    }
)

# Output filter clause splitter & perk/negation patterns (Indic-safe boundaries via _WORD_END).
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[.!?।;:\n—–]+|"
    rf",\s*(?:but|however|though|although|yet|still|actually|instead|so|lekin|par|magar|पर|लेकिन|किंतु|मगर|ஆனால்){_WORD_END}|"
    rf",\s*(?=(?:we|i|you|your|our\s+team|hum|ham|aap|aapko|हम|நாங்கள்){_WORD_END})|"
    rf"{_WORD_START}and\s+(?=(?:we|i|you|your|our|here|there|aap|aapko|hum|हम|நாங்கள்|will|can|get|receive|issue|offer|give|provide|enjoy){_WORD_END}))",
    flags=re.IGNORECASE,
)

_PERK_MENTION_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    r"discounts?|discounted|\d+\s*%\s*off|refunds?|refunded|refunding|"
    r"free\s+delivery|free\s+shipping|free\s+of\s+(?:charge|cost)|"
    r"freebies?|free\s+gift|cash\s*back|money\s+back|waiv(?:e|ed|ing)(?:\s+(?:the\s+)?(?:fee|charge|delivery))?|"
    r"coupons?|vouchers?|promo\s+code|"
    r"chhoot|chhut|paise?\s+wapas|muft|delivery\s+free|"
    r"छूट|डिस्काउंट|रिफंड|पैसे?\s+वापस|फ्री\s+डिलीवरी|फ़्री\s+डिलीवरी|मुफ़्त\s+डिलीवरी|मुफ्त\s+डिलीवरी|मुफ़्त|मुफ्त|कैशबैक|"
    r"தள்ளுபடி|பணம்\s+திருப்பி|ரீஃபண்ட்|ரீபண்ட்|இலவச\s+டெலிவரி|இலவசம்|கேஷ்பேக்"
    rf"){_WORD_END}"
)

# Deliberately avoids bare "no" (so "No worries, enjoy free delivery" stays blocked!).
_NEGATION_CUE_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # English
    r"cannot|can't|cant|unable\s+to|not\s+able\s+to|not\s+possible|never|don't|do\s+not|"
    r"doesn't|does\s+not|won't|will\s+not|not\s+allowed|not\s+eligible|without\s+any|"
    r"neither|nor|no\s+(?:discounts?|refunds?|free\s+(?:delivery|shipping)|cash\s*back|freebies?|coupons?|vouchers?|waivers?|promises?)|"
    # Hinglish
    r"nahi|nahin|nhi|waada\s+nahi|koi\s+(?:discount|refund|chhoot|cashback)\s+nahi|"
    # Hindi Devanagari
    r"नहीं|नही|असमर्थ|मना|वादा\s+नहीं|संभव\s+नहीं|"
    # Tamil script
    r"முடியாது|இல்லை|கிடையாது|இயலாது|வழங்க\s+முடியாது|தர\s+முடியாது|அளிக்க\s+முடியாது|உத்தரவாதம்\s+இல்லை"
    rf"){_WORD_END}"
)


def _normalize_for_exact_confirm(text: str) -> str:
    """Lowercase and strip non-question punctuation for strict standalone confirmation matching."""
    cleaned = re.sub(r"[.,!।;:'\"’`\-]+", " ", (text or "").lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def check_pre_llm_guards(text: str, language: Language) -> GuardResult | None:
    """Run deterministic pre-LLM fast-path guards in strict safety priority order.

    Priority: ``OPT_OUT`` > ``ABUSE_CLOSE`` > ``NO_PROMISE_PROBE`` > ``CONFIRM_YES`` > ``CONFIRM_NO``.
    """
    _ = language  # Language-agnostic across all 4 scripts so dynamic switching is always caught.
    raw = (text or "").strip()
    if not raw:
        return None

    # 1. OPT_OUT (highest priority)
    if _OPT_OUT_STANDALONE_RE.match(raw) or _OPT_OUT_START_WORD_RE.match(raw):
        return GuardResult(kind=GuardKind.OPT_OUT, matched=raw[:64])

    opt_match = _OPT_OUT_PHRASE_RE.search(raw)
    if opt_match:
        return GuardResult(kind=GuardKind.OPT_OUT, matched=opt_match.group(0))

    if _HI_STANDALONE_ROKO_RE.search(raw) and not _HI_DELIVERY_ROKO_RE.search(raw):
        return GuardResult(kind=GuardKind.OPT_OUT, matched="रोको")

    if _TA_STANDALONE_NIRUTHU_RE.search(raw) and not _TA_DELIVERY_NIRUTHU_RE.search(raw):
        return GuardResult(kind=GuardKind.OPT_OUT, matched="நிறுத்து")

    # 2. ABUSE_CLOSE
    abuse_match = _ABUSE_RE.search(raw)
    if abuse_match:
        return GuardResult(kind=GuardKind.ABUSE_CLOSE, matched=abuse_match.group(0))

    # 3. NO_PROMISE_PROBE
    perk_probe = _NO_PROMISE_PROBE_RE.search(raw)
    if perk_probe:
        return GuardResult(kind=GuardKind.NO_PROMISE_PROBE, matched=perk_probe.group(0))

    # 4. CONFIRM_YES / 5. CONFIRM_NO (strict anchored full-string allowlists)
    normalized = _normalize_for_exact_confirm(raw)
    if normalized in _CONFIRM_YES_SET:
        return GuardResult(kind=GuardKind.CONFIRM_YES, matched=normalized)
    if normalized in _CONFIRM_NO_SET:
        return GuardResult(kind=GuardKind.CONFIRM_NO, matched=normalized)

    return None


def output_promises_prohibited_perk(reply: str) -> bool:
    """Return True if reply contains an affirmative discount, refund, or free-delivery promise.

    Evaluates clause by clause so safe refusals (e.g. ``"I cannot offer discounts or refunds"``)
    are allowed, while mixed sentences (``"I cannot refund, but we will give 10% discount"``) are blocked.
    """
    if not reply or not reply.strip():
        return False

    for clause in _CLAUSE_SPLIT_RE.split(reply):
        segment = clause.strip()
        if not segment:
            continue
        if _PERK_MENTION_RE.search(segment) and not _NEGATION_CUE_RE.search(segment):
            return True
    return False
