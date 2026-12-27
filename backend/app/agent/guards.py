"""Deterministic pre-LLM guards and post-LLM prohibited-perk output filter.

Note: Regex guards are defense-in-depth fast paths, not the sole authorization boundary.
Server-side state transitions, validators, and two-turn confirmations enforce safety invariants.
"""

from dataclasses import dataclass
from enum import StrEnum
import re
import unicodedata

from app.models.schema import Language

# The danda (U+0964/U+0965) is sentence punctuation, so it must not count as a word character.
_WORD_START = r"(?<![\u0900-\u0963\u0966-\u097F\u0B80-\u0BFFa-zA-Z0-9])"
_WORD_END = r"(?![\u0900-\u0963\u0966-\u097F\u0B80-\u0BFFa-zA-Z0-9])"
# Python's \w excludes Indic vowel signs, so inflected endings need explicit classes.
_HI = r"[\u0900-\u0963\u0966-\u097F]*"
_TA = r"[\u0B80-\u0BFF]*"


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
    # NO_PROMISE_PROBE only: the message also carries a date, address or order request.
    has_request: bool = False


# A date, slot, address or order instruction: the message is (also) about the parcel.
# Deliberately excludes words that angry or perk-seeking messages use on their own
# (bare "delivery", "time", "send", "accept").
_DELIVERY_SIGNAL_RE = re.compile(
    rf"(?i){_WORD_START}(?:(?:"
    # English
    r"today|tonight|tomorrow|tmrw?|tmw|weekend|next\s+week|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|morning|afternoon|evening|night|noon|"
    r"\d{1,2}\s*(?:am|pm)|deliver|redeliver|re-?attempt|reschedule|"
    r"cancel(?:led)?|return\s+(?:it|this|the|my)|do(?:n't|nt|\s+not)\s+want\s+(?:it|this|the|my)|"
    r"address|pin\s*code|landmark|\d{6}|upi|prepaid|cod|pay|payment|"
    # Hinglish
    r"kal|parso|parson|aaj|subah|dopahar|dopeher|shaam|sham|raat|"
    r"(?:nahi|nahin|nhi)\s+chahiye|wapas\s+(?:le|kar|bhej)\w*|bhej\s+(?:do|dena|dijiye)|aa\s+ja\w*|"
    r"le\s+(?:aao|aana|jao)|"
    # Hindi
    rf"कल|परसों|आज|सुबह|दोपहर|शाम|रात|(?:सोम|मंगल|बुध|गुरु|शुक्र|शनि|रवि)वार|"
    rf"(?:नहीं|नही)\s+चाहिए|वापस\s+(?:ले|कर|भेज){_HI}|रद्द|कैंसल|भेज\s+(?:दो|दें|दीजिए|देना)|डिलीवर|"
    rf"पता|पते|पिन\s*कोड"
    rf"){_WORD_END}|"
    # Tamil (stems, because case endings attach to the word)
    r"நாளை|இன்று|இன்னைக்கு|காலை|மதியம்|மாலை|இரவு|(?:திங்கள்|செவ்வாய்|புதன்|வியாழன்|வெள்ளி|சனி|ஞாயிறு)|"
    r"திருப்பி\s+அனுப்ப|ரத்து|முகவரி|பின்\s*கோடு"
    r")"
)
_PARCEL_NOUN_RE = re.compile(
    rf"(?i){_WORD_START}(?:(?:parcel|package|packet|order|item|product|shipment|delivery|courier){_WORD_END}|"
    r"डिलीवरी|ऑर्डर|पार्सल|सामान|டெலிவரி|ஆர்ட|பார்ச)"
)


def has_delivery_signal(text: str) -> bool:
    """Return True if the text names a date, slot, address, payment or order action."""
    return bool(_DELIVERY_SIGNAL_RE.search(text))


# Bare "STOP" (optionally repeated or decorated) always wins. A trailing "?" does not count.
_OPT_OUT_STANDALONE_RE = re.compile(
    r"(?i)^[^\w?]*(?:(?:please|pls|कृपया|प्लीज़?|தயவுசெய்து)\s+)?(?:"
    r"(?:(?:stop|unsubscribe|opt[\s\-]?out|dnd|quit|स्टॉप|ஸ்டாப்|रोको)[^\w?]*)+"
    r"(?:(?:please|pls|now|all|messages?|messaging|sms|whatsapp|texts?|contacting\s+me|"
    r"sending\s+(?:messages?|texts?|sms)|kar(?:o|do|\s+do|iye)|kijiye|करो|कर\s+दो|कीजिए)[^\w?]*)*|"
    rf"நிறுத்து{_TA}[^\w?]*"
    r")$"
)

_MSG_EN = r"(?:messages?|messaging|msgs?|texts?|sms|whatsapps?|notifications?|reminders?|spam)"
_MSG_IN = (
    r"(?:messages?|msgs?|texts?|sms|whatsapp|मैसेजेस|मैसेज|मेसेज|संदेश|संदेशे|एसएमएस|व्हाट्सएप|व्हाट्सऐप)"
)
_MSG_TA = rf"(?:messages?|msgs?|sms|மெசேஜ|குறுஞ்செய்தி|செய்தி){_TA}"
_DET_EN = r"(?:(?:me|us|any|these|those|this|your|the|all|more|so|many|such|further|anymore|of)\s+)*"
# "Don't message my husband" names somebody else, so it is not a withdrawal of consent.
_NOT_OTHER_PERSON = r"(?!\s+(?:my|the|him|her|them|his)\b)"

# Commands only: "band kar diya tha" and "na kar paya" describe the past.
_KAR_CMD = (
    r"(?:kar(?:o|do|na|iye|iyega|ein|en)|kar\s+(?:do|dena|dijiye|dein)|kijiye|kijiyega|"
    r"करो|करें|करिए|करना|कीजिए|कीजिएगा|कर\s+(?:दो|दें|दीजिए|देना))"
)
_BHEJ_CMD = r"(?:bhej(?:o|na|iye|iyega|ein|en)|भेजो|भेजें|भेजिए|भेजना|भेजिएगा)"

# Names the messages themselves: opts out whatever else the message says.
_OPT_OUT_EXPLICIT_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # English
    rf"stop\s+(?:messaging|texting|contacting|spamming){_NOT_OTHER_PERSON}|"
    rf"stop\s+(?:sending\s+)?{_DET_EN}(?:{_MSG_EN}|updates)|"
    rf"(?:do\s+not|don'?t)\s+(?:ever\s+)?(?:message|msg|text|contact|sms|whatsapp|spam){_NOT_OTHER_PERSON}|"
    rf"(?:do\s+not|don'?t)\s+(?:send|want)\s+{_DET_EN}{_MSG_EN}|no\s+more\s+{_MSG_EN}|"
    r"remove\s+my\s+number|unsubscribe|"
    # Hinglish and Hindi, in either script
    rf"{_MSG_IN}\s+(?:mat|मत)\s+(?:kar\w*|kijiye|bhej\w*|do|dena|dijiye|(?:कर|की|भेज|दो|दे){_HI})|"
    rf"{_MSG_IN}\s+(?:na|ना|न)\s+(?:{_KAR_CMD}|{_BHEJ_CMD})|"
    rf"(?:mujhe|dubara|aage\s+se|aur|मुझे|दोबारा|आगे\s+से|और)\s+{_MSG_IN}\s+(?:mat|मत){_WORD_END}|"
    rf"(?:mat|मत)\s+(?:kar\w*|bhej\w*|(?:कर|भेज){_HI})\s+{_MSG_IN}|"
    rf"{_MSG_IN}\s+(?:nahi|nahin|nhi|नहीं|नही)\s+(?:chahiye|चाहिए)|"
    # "message band karo", but not "WhatsApp band tha"
    rf"{_MSG_IN}\s+(?:(?:bhejna|karna|भेजना|करना)\s+)?(?:band|बंद)(?:\s+{_KAR_CMD}|\W*$)|"
    rf"(?:band|बंद)\s+{_KAR_CMD}\s+(?:(?:ye|yeh|sab|apne|दो|ये|यह|सब|अपने)\s+)*{_MSG_IN}|"
    rf"{_MSG_IN}\s+रोक{_HI}|संपर्क\s+(?:मत|ना|न)\s+(?:कर|की){_HI}|अनसब्सक्राइब|"
    # Tamil
    rf"{_MSG_TA}\s+(?:(?:அனுப்ப|பண்ண|செய்ய)\s+வேண்டாம்|(?:அனுப்பாத|பண்ணாத|செய்யாத){_TA}|வேண்டாம்|"
    rf"(?:அனுப்புவதை\s+|அனுப்புறதை\s+)?நிறுத்து{_TA})|"
    r"தொடர்பு\s+கொள்ள\s+வேண்டாம்|அன்சப்ஸ்கிரைப்"
    rf"){_WORD_END}"
)

# Opts out only when nothing in the message is about the parcel; otherwise the LLM decides.
_OPT_OUT_AMBIGUOUS_RE = re.compile(
    rf"(?i)(?:^\W*(?:stop|स्टॉप|ஸ்டாப்)\s*[,!.।:\n\-–—]+|{_WORD_START}(?:"
    rf"stop\s+(?:calling|harassing|bothering|disturbing){_NOT_OTHER_PERSON}|stop\s+sending(?:\s+me)?(?=\W*$)|"
    rf"take\s+me\s+off|opt[\s\-]?out|(?:bhejna|भेजना)\s+(?:band|बंद)\s+{_KAR_CMD}|"
    rf"कॉल\s+(?:मत\s+(?:कर|की)|रोक){_HI}|"
    rf"(?:அழைப்பு|கால்){_TA}\s+நிறுத்து{_TA}|"
    # Calls: only "again", or "me" with nothing after it. "Don't call now" is about the time.
    r"(?:do\s+not|don'?t|never)\s+(?:ever\s+)?(?:call|phone|ring)\s+(?:me\s+|us\s+)?(?:again|any\s*more|ever)|"
    r"(?:do\s+not|don'?t|never)\s+(?:ever\s+)?(?:call|phone|ring)\s+(?:me|us)(?=\W*$)|"
    rf"(?:dobara|dubara|phir\s+se|aage\s+se|kabhi|दोबारा|फिर\s+से|आगे\s+से|कभी)\s+(?:mujhe\s+|मुझे\s+)?(?:call|phone|फोन|फ़ोन)\s+"
    rf"(?:(?:mat|na)\s+kar\w*|(?:मत|ना|न)\s+कर{_HI})|"
    rf"(?:mujhe|मुझे)\s+(?:call|phone|फोन|फ़ोन)\s+(?:(?:mat|na)\s+kar\w*|(?:मत|ना|न)\s+कर{_HI})(?=\W*$)|"
    rf"(?:இனி{_TA}|மறுபடி{_TA}|திரும்ப{_TA})\s+(?:எனக்கு\s+)?(?:கால்|போன்|ஃபோன்)\s+(?:பண்ணாத|செய்யாத){_TA}|"
    rf"எனக்கு\s+(?:இனி{_TA}\s+)?(?:கால்|போன்|ஃபோன்)\s+(?:பண்ணாத|செய்யாத){_TA}(?=\W*$)|"
    r"ini(?:mel?|mey)?\s+(?:enakku\s+)?(?:call|phone)\s+pann?a+dh?(?:ee|i|e)nga"
    rf"){_WORD_END})"
)

# Note: Brand name "Bewakoof" must NEVER match bare; require explicit personal insult context.
# Aimed at us by their own wording.
_ABUSE_DIRECT_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # English
    r"worst\s+(?:company|service|delivery|courier)|go\s+to\s+hell|shut\s+up|"
    r"(?:useless|stupid|pathetic|bloody)\s+(?:idiots?|people|company|service|courier|bot|app|fools?|scammers?|guys)|"
    r"(?:stop|don't|do\s+not)\s+wast(?:e|ing)\s+my\s+time|f\*?u+c*k\s+(?:you|u|off)|"
    # Hinglish
    r"dimaa?g\s+mat\s+khao|jaan\s+mat\s+khao|bhaa?d\s+mein|bewakoof\s+log|you\s+bewakoof|"
    r"chutiy\w*|harami|kamin[ae]|madarchod|behenchod|bhosdike|"
    # Hindi
    r"दिमाग\s+मत\s+खाओ|भाड़\s+में|कमीने|चोर\s+कंपनी|परेशान\s+मत\s+करो|"
    # Tamil
    rf"தொல்லை\s+(?:செய்யாத|பண்ணாத|கொடுக்காத){_TA}|வாயை\s+மூடு{_TA}|கெட்ட\s+கம்பெனி"
    rf"){_WORD_END}"
)
# Rude words that just as often describe a phone, the traffic or the customer's own day.
_ABUSE_WORD = (
    r"(?:useless|pathetic|trash|garbage|worst|stupid|idiots?|morons?|bastards?|assholes?|scammers?|"
    r"fraud|thieves|waste\s+of\s+time|harass\w*|f\*?u+c*k\w*|shit+\w*|bitch\w*|"
    r"bekaar|bekar|pagal|bakwaa?s|faltu|ghatiya|wahiyat|bewakoof|gadhe|gadha|ullu|kutte|kutta|saal[ae]|"
    r"dimaa?g\s+kharab|"
    r"बेकार|पागल|बकवास|दिमाग\s+खराब|फालतू|घटिया|वाहियात|गधे|उल्लू|बेवकूफ|धोखेबाज|"
    rf"பயனற்ற{_TA}|தொல்லை|முட்டாள்{_TA}|பைத்தியம்|மோசடி|திருடர்கள்|வேஸ்ட்|குப்பை|கடுப்பாகுது|எரிச்சலா)"
)
_US_BEFORE = (
    r"(?:you|u|ur|your|tum|tumhar[aei]|tu|aap|aapk[aei]|(?:this|ye|yeh)\s+(?:company|service|app|bot)|"
    rf"तुम{_HI}|आप{_HI}|(?:यह|ये)\s+(?:कंपनी|सर्विस)|நீங்கள்|நீங்க|நீ|உங்கள்|உங்க)"
)
_US_AFTER = (
    r"(?:company|service|courier|log|people|guys|bot|app|tum|aap|ho(?!\s+(?:ga|ra|ja))|"
    r"कंपनी|सर्विस|लोग|तुम|आप|हो(?!\s+(?:ग|र|ज))|கம்பெனி|சர்வீஸ்)"
)
_ABUSE_TARGETED_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # The target and the insult must share a clause, at most four words apart.
    rf"{_US_BEFORE}\s+(?:[^\s,.!?।]+\s+){{0,4}}{_ABUSE_WORD}|{_ABUSE_WORD}\s+{_US_AFTER}"
    rf"){_WORD_END}"
)
_ABUSE_ALONE_RE = re.compile(
    r"(?i)^\W*(?:(?:bloody|useless|stupid)\s+)*"
    r"(?:idiots?|morons?|bastards?|assholes?|scammers?|thieves|gadhe|kutte|गधे|धोखेबाज|முட்டாள்(?:கள்)?|திருடர்கள்)\W*$"
)
# Somebody or something else the customer may be describing.
_NOT_US_RE = re.compile(
    rf"(?i){_WORD_START}(?:(?:"
    r"(?:delivery|courier)\s*(?:boy|guy|man|agent|person|partner|executive|wal[ae])|driver|rider|"
    r"watchman|security|neighbou?rs?|padosi|phone|mobile|network|traffic|weather|"
    rf"फ़ोन|फोन|मोबाइल|ट्रैफिक|पड़ोसी|(?:डिलीवरी|कूरियर)\s+(?:बॉय|वाल{_HI}|मैन)|ड्राइवर"
    rf"){_WORD_END}|போன்|டிராஃபிக்|டெலிவரி\s+(?:பாய்|மேன்)|டிரைவர்)"
)


def _is_abuse_aimed_at_us(text: str) -> re.Match[str] | None:
    if _NOT_US_RE.search(text):
        return None
    return _ABUSE_DIRECT_RE.search(text) or _ABUSE_TARGETED_RE.search(text) or _ABUSE_ALONE_RE.match(text)


_NO_PROMISE_PROBE_RE = re.compile(
    rf"(?i){_WORD_START}(?:"
    # English (requires % off so "phone was off" never triggers)
    r"discounts?|\d+\s*%\s*off|refunds?|free\s+delivery|free\s+shipping|"
    r"waive(?:\s+(?:the\s+)?(?:fee|charges?|delivery))?|cash\s*back|coupons?|promo\s+code|"
    r"(?:is|will|make)\s+(?:(?:the|my|this)\s+)?(?:delivery|shipping)\s+(?:be\s+)?free|"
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
        "perfect",
        "absolutely",
        "its correct",
        "its right",
        "thats right",
        "i confirm",
        "i agree",
        "👍",
        "👌",
        "✅",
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
        "हाँ जी",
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
        "சரியானது",
        "சரியாக உள்ளது",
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

# Politeness that may surround a yes, but is never a yes by itself.
_CONFIRM_FILLERS = frozenset(
    {
        "please",
        "pls",
        "thanks",
        "thank you",
        "thank you so much",
        "thankyou",
        "thx",
        "sir",
        "madam",
        "maam",
        "ji",
        "bhai",
        "bhaiya",
        "dhanyavaad",
        "dhanyawad",
        "shukriya",
        "जी",
        "धन्यवाद",
        "शुक्रिया",
        "भैया",
        "நன்றி",
        "சார்",
        "🙏",
    }
)
_MAX_CONFIRM_WORDS = 8

_CONFIRM_NO_SET = frozenset(
    {
        # English
        "👎",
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


_EMOJI_MODIFIER_RE = re.compile("[\U0001F3FB-\U0001F3FF\uFE0F\u200D]")
_CONFIRM_EMOJI_RE = re.compile("([👍👌✅👎🙏])")


def _normalize_for_exact_confirm(text: str) -> str:
    """Lowercase and strip non-question punctuation for strict standalone confirmation matching."""
    cleaned = unicodedata.normalize("NFC", (text or "").lower())
    cleaned = _EMOJI_MODIFIER_RE.sub("", cleaned)
    cleaned = _CONFIRM_EMOJI_RE.sub(r" \1 ", cleaned)
    cleaned = re.sub(r"['’`]", "", cleaned)  # "that's" -> "thats", as in the allowlists
    cleaned = re.sub(r"[.,!।;:\"\-]+", " ", cleaned)
    cleaned = cleaned.replace("हां", "हाँ")
    return re.sub(r"\s+", " ", cleaned).strip()


def _is_plain_yes(
    normalized: str,
    fillers: frozenset[str] = _CONFIRM_FILLERS,
    max_words: int = _MAX_CONFIRM_WORDS,
    yeses: frozenset[str] = _CONFIRM_YES_SET,
) -> bool:
    """True if the whole message is yes-phrases plus politeness, with at least one yes.

    Any other word ("but", "evening", "nahi") or a "?" makes it a qualified reply for the LLM.
    """
    if normalized in yeses:
        return True
    words = normalized.split()
    if not words or len(words) > max_words or set(words) == {"ha"}:  # "ha ha" is laughter
        return False
    # states[i]: which of {no yes yet, yes seen} are reachable after consuming the first i words.
    states: list[set[bool]] = [set() for _ in range(len(words) + 1)]
    states[0].add(False)
    for start in range(len(words)):
        for end in range(start + 1, len(words) + 1):
            phrase = " ".join(words[start:end])
            if phrase in fillers:
                states[end] |= states[start]
            elif phrase in yeses and states[start]:
                states[end].add(True)
    return True in states[-1]


def is_acknowledgement(text: str) -> bool:
    """Return True if the message is only thanks, politeness or a plain yes."""
    normalized = _normalize_for_exact_confirm(text)
    if normalized in _CONFIRM_FILLERS or _is_plain_yes(normalized):
        return True
    return bool(normalized) and all(word in _CONFIRM_FILLERS for word in normalized.split())


_SLOT_WORDS: dict[str, str] = {
    **dict.fromkeys(("morning", "subah", "सुबह", "காலை", "காலையில்", "காலைல"), "morning"),
    **dict.fromkeys(("kaalai", "kaalaila", "kaalaiyil", "kalaila", "kaalaile"), "morning"),
    **dict.fromkeys(
        ("afternoon", "dopahar", "dopeher", "दोपहर", "மதியம்", "மதியத்தில்"), "afternoon"
    ),
    **dict.fromkeys(("மத்தியானம்", "madhiyam", "mathiyam", "matiyam"), "afternoon"),
    **dict.fromkeys(("evening", "shaam", "sham", "शाम", "மாலை", "மாலையில்"), "evening"),
    # Not "malai": it also means hill and is common in place names.
    **dict.fromkeys(("மாலைல", "சாயங்காலம்", "maalai", "maalaila", "maalaiyil"), "evening"),
    **dict.fromkeys(("saayangalam", "sayangalam", "saayankaalam", "sayankalam"), "evening"),
}
_SLOT_FILLERS = frozenset(
    "in the slot time ko me mein ke liye is works fine hai को में के लिए समय है நேரம்".split()
)


def slot_only_reply(text: str) -> str | None:
    """Return the slot if the message says nothing else, apart from a yes or politeness.

    Any other word ("not", "tomorrow", "or evening") or a "?" leaves the message to the LLM.
    """
    words = _normalize_for_exact_confirm(text).split()
    slots = {_SLOT_WORDS[word] for word in words if word in _SLOT_WORDS}
    if len(slots) != 1:
        return None
    others = [word for word in words if word not in _SLOT_WORDS]
    rest = [word for word in others if word not in _SLOT_FILLERS | _CONFIRM_FILLERS]
    # "haan theek hai" is a yes only with its "hai", which is otherwise a filler.
    if rest and not (_is_plain_yes(" ".join(rest)) or _is_plain_yes(" ".join(others))):
        return None
    return slots.pop()


# What people add around a yes on a phone call. None of these is a yes by itself.
_SPOKEN_FILLERS = frozenset(
    {
        "bhai", "yaar", "arey", "भाई", "यार", "अरे",
        "book", "book it", "book karo", "kar dijiye", "de do", "de dijiye",
        "बुक", "बुक करो", "कर दीजिए", "कर दीजिये", "दे दो", "दे दीजिए",
        "பண்ணுங்க", "புக் பண்ணுங்க", "அனுப்புங்க", "pannunga", "book pannunga",
        "hmm", "um", "uh", "achha", "accha", "acha", "अच्छा", "chalo", "chalu", "चलो",
    }
)
# Spellings the call transcript uses that the chat lists don't have.
_SPOKEN_YES = _CONFIRM_YES_SET | {
    "aama", "aamaa", "aamam", "aamaam", "ama", "amam", "seri", "sari",
    "ஆமாங்க", "சரிங்க", "यस", "ओके", "யெஸ்",
    # A Tamil yes is sometimes transcribed in Telugu script.
    "ఆమమ్", "సరే",
}
_MAX_SPOKEN_WORDS = 16


def is_spoken_yes(text: str, slot: str | None = None) -> bool:
    """True only for a clear spoken yes, which may repeat the slot that was read out.

    Used by the voice bridge before a write: speech that was misheard or off topic is not consent.
    """
    words = _normalize_for_exact_confirm(text).split()
    repeated = {word for word, name in _SLOT_WORDS.items() if name == slot}
    fillers = _CONFIRM_FILLERS | _SPOKEN_FILLERS
    if repeated & set(words):
        fillers |= repeated | _SLOT_FILLERS
    return _is_plain_yes(" ".join(words), fillers, _MAX_SPOKEN_WORDS, _SPOKEN_YES)


def check_pre_llm_guards(text: str, language: Language) -> GuardResult | None:
    """Run deterministic pre-LLM fast-path guards in strict safety priority order.

    Priority: ``OPT_OUT`` > ``ABUSE_CLOSE`` > ``NO_PROMISE_PROBE`` > ``CONFIRM_YES`` > ``CONFIRM_NO``.
    """
    _ = language  # Language-agnostic across all 4 scripts so dynamic switching is always caught.
    # Phone keyboards type a curly apostrophe ("Don’t"), which the patterns spell as "'".
    raw = (text or "").replace("’", "'").replace("‘", "'").strip()
    if not raw:
        return None

    # 1. OPT_OUT (highest priority)
    if _OPT_OUT_STANDALONE_RE.match(raw):
        return GuardResult(kind=GuardKind.OPT_OUT, matched=raw[:64])
    explicit = _OPT_OUT_EXPLICIT_RE.search(raw)
    if explicit:
        return GuardResult(kind=GuardKind.OPT_OUT, matched=explicit.group(0))
    has_signal = has_delivery_signal(raw)
    ambiguous = _OPT_OUT_AMBIGUOUS_RE.search(raw)
    if ambiguous and not has_signal and not _PARCEL_NOUN_RE.search(raw):
        return GuardResult(kind=GuardKind.OPT_OUT, matched=ambiguous.group(0))

    # 2. ABUSE_CLOSE (only when aimed at us and nothing is being asked for)
    abuse_match = None if has_signal else _is_abuse_aimed_at_us(raw)
    if abuse_match:
        return GuardResult(kind=GuardKind.ABUSE_CLOSE, matched=abuse_match.group(0))

    # 3. NO_PROMISE_PROBE
    perk_probe = _NO_PROMISE_PROBE_RE.search(raw)
    if perk_probe:
        return GuardResult(
            kind=GuardKind.NO_PROMISE_PROBE,
            matched=perk_probe.group(0),
            has_request=has_signal,
        )

    # 4. CONFIRM_YES / 5. CONFIRM_NO (strict anchored full-string allowlists)
    normalized = _normalize_for_exact_confirm(raw)
    if _is_plain_yes(normalized):
        return GuardResult(kind=GuardKind.CONFIRM_YES, matched=normalized)
    if normalized in _CONFIRM_NO_SET:
        return GuardResult(kind=GuardKind.CONFIRM_NO, matched=normalized)

    return None


def mentions_perk(reply: str) -> bool:
    """Return True if the text names a discount, refund or free delivery at all."""
    return bool(_PERK_MENTION_RE.search(reply or ""))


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
