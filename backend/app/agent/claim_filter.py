"""Detect model text that says something was booked, changed or cancelled.

Only a successful TMS write may say that, and it uses a local template. The check leans towards
flagging: a false alarm costs a slightly generic reply, a miss tells the customer something untrue.
"""

import re

from app.agent.guards import _HI, _TA, _WORD_END, _WORD_START

_DONE_EN = (
    r"(?:re-?)?(?:booked|scheduled|arranged|confirmed|updated|changed|saved|cancell?ed|switched|"
    r"registered|processed|finali[sz]ed|fixed|locked\s+in|set\s+up|marked\s+(?:for|as)|sorted)"
)
_DOING_EN = r"(?:re-?)?(?:book|schedul|arrang|updat|chang|cancell?|switch|register|process)(?:e|ing)?"
_ADV_EN = r"(?:(?:now|already|just|also|successfully|all|been|being|go(?:ing)?\s+(?:ahead\s+and|to))\s+)*"
_DAY_EN = (
    r"(?:today|tonight|tomorrow|(?:mon|tues|wednes|thurs|fri|satur|sun)day|morning|afternoon|"
    r"evening|soon|shortly|\d{4}-\d{2}-\d{2})"
)
_VERB_IN = (
    r"(?:book|schedule|reschedule|confirm|cancel|update|change|save|register|fix|set|pakk[ai]|"
    r"tay|arrange|switch|rakh|badal)"
)
_VERB_HI = (
    r"(?:बुक|शेड्यूल|रीशेड्यूल|री-शेड्यूल|कन्फर्म|कंफर्म|पक्की|पक्का|रद्द|कैंसिल|कैंसल|अपडेट|"
    r"बदल|सेव|दर्ज|तय|निर्धारित|रख)"
)

_CLAIM_RE = re.compile(
    rf"(?i){_WORD_START}(?:(?:"
    # English: "is booked", "I've updated", "will be scheduled"
    rf"(?:is|are|was|were|has|have|had|it's|its|that's|got|will\s+be|i've|we've|you're)\s+{_ADV_EN}{_DONE_EN}|"
    # "I will cancel it", "we're booking"
    rf"(?:i|we)(?:'ll|\s+will|'m|'re|\s+am|\s+are)\s+{_ADV_EN}{_DOING_EN}|"
    # "we'll deliver it tomorrow", "it will arrive on Monday"
    rf"(?:[a-z]+'ll|will)\s+(?:be\s+)?(?:deliver(?:ed|ing)?|re-?deliver(?:ed)?|arrive|arriving|reach|come)\b[^.!?]*?\b{_DAY_EN}|"
    # Hinglish: "book ho gayi", "cancel kar diya", "kal pahunch jayega"
    rf"{_VERB_IN}\s+(?:ho\s+(?:ga?y[aei]+|chuk[aei]|jaa?ye?g[aei])|"
    r"kar\s+(?:di+|diya|diye|li|liya|chuk[aei]|doo?ng[aei]|deng[ei])|hai)|"
    r"(?:pah?unch|deliver\s+ho|aa|mil)\s+jaa?ye?g[aei]|"
    rf"rakh\s+di(?:ya)?|"
    # Hindi
    rf"{_VERB_HI}\s+(?:हो\s+(?:ग{_HI}|चुक{_HI}|जाए?ग{_HI})|कर\s+(?:दी|दिया|दिए|ली|लिया|चुक{_HI}|दूँगा|दूंगा|दूँगी|दूंगी|देंगे)|दी|दिया|दिए|है)|"
    rf"(?:पहुँच|पहुंच|आ|मिल|डिलीवर\s+हो)\s+जा(?:ए|ये)ग{_HI}"
    rf"){_WORD_END}|"
    # Tamil: noun or stem followed by a completed ending
    rf"(?:பதிவு|புக்|ரத்து|உறுதி|ஏற்பாடு|கேன்சல்|அப்டேட்|மாற்றம்|ஷெட்யூல்){_TA}\s*"
    rf"(?:செய்யப்பட்ட|செய்து\s*விட்ட|செய்துள்ள|செய்யப்படும்|ஆகிவிட்ட|ஆகியுள்ள){_TA}|"
    rf"(?:புதுப்பிக்க|மாற்ற|உறுதிப்படுத்த|திட்டமிட|சேமிக்க|உறுதிசெய்ய){_TA}ப்?பட்ட{_TA}|"
    rf"(?:மாற்றி|புதுப்பித்து)(?:விட்ட|யுள்ள|ள்ள){_TA}|"
    r"(?:வந்துவிடும்|வந்து\s+சேரும்|டெலிவரி\s+செய்யப்படும்)"
    r")"
)
# A whole fragment that reads as "it's done" by itself.
_DONE_FRAGMENT_RE = re.compile(
    rf"(?i)^\W*(?:(?:all\s+)?(?:done|set|sorted)|{_DONE_EN}{_WORD_END}.*|"
    r"(?:ye\s+|yeh\s+)?ho\s+ga?ya(?:\s+(?:hai|ji))*|(?:यह\s+)?हो\s+गया(?:\s+(?:है|जी))*|முடிந்தது)\W*$"
)
_NEGATED_RE = re.compile(
    rf"(?i){_WORD_START}(?:nothing|not|never|none|no|cannot|\w+n't|nahi|nahin|nhi|नहीं|नही|"
    rf"எதுவும்){_WORD_END}"
)
# Counts only in front of the claim: "it's booked, let me know if ..." is still a claim.
_CONDITION_RE = re.compile(
    rf"(?i){_WORD_START}(?:(?:once|if|when|after|until|unless|before|as\s+soon\s+as|agar|jab|"
    rf"ke\s+baad|karne\s+par|karte\s+hi|अगर|यदि|जब|के\s+बाद|करने\s+पर|करते\s+ही){_WORD_END}|"
    rf"{_TA}(?:பிறகு|பின்|செய்தால்))"
)
_SENTENCE_RE = re.compile(r"[.!?।\n]+")
_FRAGMENT_RE = re.compile(
    r"(?i)[,;:—–]|\s-\s|\b(?:but|and|lekin|par|magar|aur)\b|(?<=\s)(?:लेकिन|मगर|पर|और|ஆனால்)(?=\s)"
)


def output_claims_completed_action(reply: str) -> bool:
    """Return True if the text says a booking, update or cancellation is done or certain."""
    text = (reply or "").replace("’", "'").replace("‘", "'")
    for sentence in _SENTENCE_RE.split(text):
        conditional = _CONDITION_RE.search(sentence)
        position = 0
        for fragment in _FRAGMENT_RE.split(sentence):
            start = sentence.index(fragment, position)
            position = start + len(fragment)
            if _DONE_FRAGMENT_RE.match(fragment):
                return True
            for claim in _CLAIM_RE.finditer(fragment):
                if _NEGATED_RE.search(fragment[: claim.end()]):
                    continue
                if conditional is None or conditional.start() > start + claim.start():
                    return True
    return False
