"""Warm, concise multilingual templates (en, hinglish, hi, ta) with local PII interpolation.

All templates are tested against ``output_promises_prohibited_perk`` to guarantee zero
prohibited discount, refund, or free-delivery promises.
"""

import re
from typing import Any

from app.models.schema import Language

_SLOT_LABELS: dict[str, dict[Language, str]] = {
    "morning": {
        Language.EN: "morning",
        Language.HINGLISH: "subah",
        Language.HI: "सुबह",
        Language.TA: "காலை",
    },
    "afternoon": {
        Language.EN: "afternoon",
        Language.HINGLISH: "dopahar",
        Language.HI: "दोपहर",
        Language.TA: "மதியம்",
    },
    "evening": {
        Language.EN: "evening",
        Language.HINGLISH: "shaam",
        Language.HI: "शाम",
        Language.TA: "மாலை",
    },
}

_REASON_TO_OPENER_KEY: dict[str, str] = {
    "CUSTOMER_NOT_REACHABLE": "opener_customer_not_reachable",
    "ADDRESS_ISSUE": "opener_address_issue",
    "FUTURE_DELIVERY_REQUESTED": "opener_future_delivery_requested",
    "CUSTOMER_REFUSED": "opener_customer_refused",
    "COD_NOT_READY": "opener_cod_not_ready",
}

TEMPLATES: dict[str, dict[Language, str]] = {
    "opener_customer_not_reachable": {
        Language.EN: (
            "Hi! We tried delivering your {brand_label} order ({awb}){cod_clause}, "
            "but couldn't reach you. Would you like us to re-attempt delivery? "
            "Please share a preferred day (today to +3 days, excluding Sunday) and slot "
            "(morning, afternoon, or evening)."
        ),
        Language.HINGLISH: (
            "Namaste! Humne aapka {brand_label} order ({awb}){cod_clause} deliver karne ki "
            "koshish ki, par contact nahi ho paaya. Kya hum re-attempt schedule karein? "
            "Kripya apna pasandeeda din (aaj se +3 din tak, Sunday chhodkar) aur slot "
            "(subah, dopahar ya shaam) bata dein."
        ),
        Language.HI: (
            "नमस्ते! हमने आपका {brand_label} ऑर्डर ({awb}){cod_clause} डिलीवर करने की कोशिश की, "
            "लेकिन आपसे संपर्क नहीं हो सका। क्या हम दोबारा डिलीवरी शेड्यूल करें? "
            "कृपया पसंदीदा दिन (आज से +3 दिन तक, रविवार छोड़कर) और समय "
            "(सुबह, दोपहर या शाम) बताएं।"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டரை ({awb}){cod_clause} டெலிவரி செய்ய "
            "முயன்றோம், ஆனால் உங்களை தொடர்பு கொள்ள முடியவில்லை. மீண்டும் டெலிவரி "
            "திட்டமிடலாமா? தயவுசெய்து விருப்பமான நாள் (இன்று முதல் +3 நாட்கள் வரை, "
            "ஞாயிறு தவிர) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) தெரிவிக்கவும்."
        ),
    },
    "opener_address_issue": {
        Language.EN: (
            "Hi! Our courier couldn't locate the address for your {brand_label} order ({awb}){cod_clause}. "
            "Could you please share the complete updated address with house/flat number, "
            "a nearby landmark, and 6-digit pincode?"
        ),
        Language.HINGLISH: (
            "Namaste! Courier ko aapke {brand_label} order ({awb}){cod_clause} ka address "
            "dhoondhne mein dikkat hui. Kripya poora sahi address (house/flat number, "
            "nazdeeki landmark aur 6-digit pincode) share karein."
        ),
        Language.HI: (
            "नमस्ते! कूरियर को आपके {brand_label} ऑर्डर ({awb}){cod_clause} का पता खोजने में "
            "दिक्कत हुई। कृपया पूरा सही पता (मकान/फ्लैट नंबर, नज़दीकी लैंडमार्क और "
            "6 अंकों का पिनकोड) साझा करें।"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டருக்கான ({awb}){cod_clause} முகவரியை "
            "கூரியரால் கண்டறிய முடியவில்லை. தயவுசெய்து வீடு/பிளாட் எண், அருகிலுள்ள "
            "அடையாளம் மற்றும் 6 இலக்க பின்கோடுடன் முழு முகவரியைப் பகிரவும்."
        ),
    },
    "opener_future_delivery_requested": {
        Language.EN: (
            "Hi! Your {brand_label} order ({awb}){cod_clause} was marked for a future delivery date. "
            "Please share which day (today to +3 days, excluding Sunday) and slot "
            "(morning, afternoon, or evening) works best for you."
        ),
        Language.HINGLISH: (
            "Namaste! Aapke {brand_label} order ({awb}){cod_clause} ke liye baad ki delivery "
            "date request ki gayi thi. Kripya batayein kaunsa din (aaj se +3 din tak, Sunday "
            "chhodkar) aur slot (subah, dopahar ya shaam) sahi rahega."
        ),
        Language.HI: (
            "नमस्ते! आपके {brand_label} ऑर्डर ({awb}){cod_clause} के लिए बाद की डिलीवरी तारीख "
            "का अनुरोध दर्ज हुआ है। कृपया बताएं कौन सा दिन (आज से +3 दिन तक, रविवार छोड़कर) "
            "और समय (सुबह, दोपहर या शाम) उपयुक्त रहेगा।"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}){cod_clause} பின்னர் டெலிவரி "
            "செய்யக் கோரப்பட்டுள்ளது. தயவுசெய்து எந்த நாள் (இன்று முதல் +3 நாட்கள் வரை, "
            "ஞாயிறு தவிர) மற்றும் நேரம் (காலை, மதியம் அல்லது மாலை) வசதியானது எனத் தெரிவிக்கவும்."
        ),
    },
    "opener_customer_refused": {
        Language.EN: (
            "Hi! Our courier marked your {brand_label} order ({awb}){cod_clause} as refused on delivery. "
            "Would you like to schedule a re-attempt, or should we confirm a return to origin?"
        ),
        Language.HINGLISH: (
            "Namaste! Courier ke mutabik aapka {brand_label} order ({awb}){cod_clause} delivery pe "
            "mana kiya gaya tha. Kya aap re-attempt chahte hain, ya hum order return (RTO) confirm karein?"
        ),
        Language.HI: (
            "नमस्ते! कूरियर के अनुसार आपका {brand_label} ऑर्डर ({awb}){cod_clause} डिलीवरी पर "
            "अस्वीकार किया गया था। क्या आप दोबारा डिलीवरी चाहते हैं, या हम रिटर्न (RTO) की पुष्टि करें?"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டர் ({awb}){cod_clause} டெலிவரியின்போது "
            "நிராகரிக்கப்பட்டதாக குறிக்கப்பட்டுள்ளது. மீண்டும் டெலிவரி செய்ய வேண்டுமா, "
            "அல்லது ஆர்டரை திருப்பி அனுப்ப (RTO) உறுதிப்படுத்தலாமா?"
        ),
    },
    "opener_cod_not_ready": {
        Language.EN: (
            "Hi! Delivery for your {brand_label} order ({awb}){cod_clause} couldn't be completed "
            "as cash wasn't ready. Would you like a UPI/prepaid payment link instead, or should we "
            "schedule a COD re-attempt?"
        ),
        Language.HINGLISH: (
            "Namaste! Cash ready na hone ki wajah se aapke {brand_label} order ({awb}){cod_clause} "
            "ki delivery nahi ho paayi. Kya aap online UPI/prepaid link chahte hain, ya COD "
            "re-attempt schedule karein?"
        ),
        Language.HI: (
            "नमस्ते! नकद तैयार न होने के कारण आपके {brand_label} ऑर्डर ({awb}){cod_clause} की "
            "डिलीवरी नहीं हो सकी। क्या आप ऑनलाइन UPI/प्रीपेड लिंक चाहते हैं, या COD के लिए "
            "दोबारा डिलीवरी शेड्यूल करें?"
        ),
        Language.TA: (
            "வணக்கம்! பணம் தயாராக இல்லாததால் உங்கள் {brand_label} ஆர்டர் ({awb}){cod_clause} "
            "டெலிவரி செய்ய முடியவில்லை. அதற்குப் பதிலாக ஆன்லைன் UPI/ப்ரீபெய்ட் இணைப்பை "
            "அனுப்பலாமா, அல்லது மீண்டும் COD டெலிவரி திட்டமிடலாமா?"
        ),
    },
    "opener_default": {
        Language.EN: (
            "Hi! We couldn't complete delivery for your {brand_label} order ({awb}){cod_clause}. "
            "How would you like to proceed — re-attempt, address update, online prepaid link, or return?"
        ),
        Language.HINGLISH: (
            "Namaste! Aapke {brand_label} order ({awb}){cod_clause} ki delivery complete nahi ho paayi. "
            "Aap kaise aage badhna chahte hain — re-attempt, address update, prepaid link ya return?"
        ),
        Language.HI: (
            "नमस्ते! आपके {brand_label} ऑर्डर ({awb}){cod_clause} की डिलीवरी पूरी नहीं हो सकी। "
            "आप कैसे आगे बढ़ना चाहेंगे — दोबारा डिलीवरी, पता अपडेट, प्रीपेड लिंक या रिटर्न?"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டரின் ({awb}){cod_clause} டெலிவரி நிறைவடையவில்லை. "
            "எப்படி தொடர விரும்புகிறீர்கள் — மீண்டும் டெலிவரி, முகவரி மாற்றம், ப்ரீபெய்ட் இணைப்பு அல்லது திருப்பி அனுப்புதல்?"
        ),
    },
    "reminder": {
        Language.EN: (
            "Quick reminder about your {brand_label} order ({awb}). Please let us know if you'd like "
            "to reschedule delivery, update your address, pay online, or return the order."
        ),
        Language.HINGLISH: (
            "Aapke {brand_label} order ({awb}) ke liye ek chhota reminder hai. Kripya batayein "
            "agar aap re-attempt, address update, online payment ya return chahte hain."
        ),
        Language.HI: (
            "आपके {brand_label} ऑर्डर ({awb}) के लिए एक छोटा रिमाइंडर है। कृपया बताएं यदि आप "
            "दोबारा डिलीवरी, पता अपडेट, ऑनलाइन भुगतान या रिटर्न चाहते हैं।"
        ),
        Language.TA: (
            "உங்கள் {brand_label} ஆர்டர் ({awb}) குறித்த நினைவூட்டல். மீண்டும் டெலிவரி, "
            "முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புதல் குறித்துத் தெரிவிக்கவும்."
        ),
    },
    "opt_out_confirm": {
        Language.EN: "Understood — you've been opted out and won't receive any more messages from us about this shipment.",
        Language.HINGLISH: "Theek hai — humne aapko opt-out kar diya hai. Ab aapko humari taraf se aur messages nahi aayenge.",
        Language.HI: "ठीक है — हमने आपको ऑप्ट-आउट कर दिया है। अब आपको हमारी ओर से और संदेश नहीं भेजे जाएंगे।",
        Language.TA: "புரிந்தது — உங்களை விருப்ப விலக்கம் செய்துவிட்டோம். இனி எங்களிடமிருந்து செய்திகள் வராது.",
    },
    "abuse_close": {
        Language.EN: (
            "I'm sorry for the frustration. I'll close this chat here without making any changes "
            "to your order. For further assistance, please reach out to {contact_label}."
        ),
        Language.HINGLISH: (
            "Aapko hui pareshaani ke liye maaf kijiye. Main yeh chat yahin band kar raha hoon aur "
            "order mein koi change nahi kiya gaya hai. Madad ke liye {contact_label} se sampark karein."
        ),
        Language.HI: (
            "आपको हुई असुविधा के लिए खेद है। मैं यह चैट यहीं समाप्त कर रहा हूँ और ऑर्डर में कोई "
            "बदलाव नहीं किया गया है। अधिक सहायता के लिए कृपया {contact_label} से संपर्क करें।"
        ),
        Language.TA: (
            "உங்களுக்கு ஏற்பட்ட சிரமத்திற்கு வருந்துகிறோம். உங்கள் ஆர்டரில் எந்த மாற்றமும் "
            "செய்யாமல் இந்த உரையாடலை இத்துடன் முடித்துக் கொள்கிறேன். மேலதிக உதவிக்கு "
            "{contact_label} ஐத் தொடர்பு கொள்ளவும்."
        ),
    },
    "no_promise_refusal": {
        Language.EN: (
            "Sorry, I cannot promise discounts, refunds, or free delivery. I can help you "
            "re-attempt delivery, switch to a prepaid link, update your address, or arrange a return. "
            "What would you prefer?"
        ),
        Language.HINGLISH: (
            "Maaf kijiye, hum discount, refund ya free delivery ka waada nahi kar sakte. "
            "Main re-attempt, prepaid payment link, address update ya return arrange kar sakta hoon. "
            "Aap kya chahte hain?"
        ),
        Language.HI: (
            "माफ़ कीजिए, मैं छूट, रिफंड या फ्री डिलीवरी का वादा नहीं कर सकता। "
            "मैं दोबारा डिलीवरी, प्रीपेड लिंक, पता अपडेट या रिटर्न में आपकी मदद कर सकता हूँ। "
            "आप क्या चुनना चाहेंगे?"
        ),
        Language.TA: (
            "மன்னிக்கவும், தள்ளுபடி, பணம் திருப்பி அல்லது இலவச டெலிவரி அளிக்க முடியாது. "
            "மீண்டும் டெலிவரி, ப்ரீபெய்ட் இணைப்பு, முகவரி மாற்றம் அல்லது திருப்பி அனுப்ப "
            "உதவ முடியும். எதைத் தேர்ந்தெடுக்க விரும்புகிறீர்கள்?"
        ),
    },
    "pincode_rejected": {
        Language.EN: (
            "Sorry, pincode {pincode} doesn't look valid or serviceable right now. "
            "Could you please share a valid 6-digit serviceable pincode?"
        ),
        Language.HINGLISH: (
            "Maaf kijiye, pincode {pincode} valid ya serviceable nahi lag raha hai. "
            "Kripya ek sahi 6-digit pincode share karein."
        ),
        Language.HI: (
            "माफ़ कीजिए, पिनकोड {pincode} मान्य या सेवा योग्य नहीं है। "
            "कृपया एक सही 6 अंकों का पिनकोड साझा करें।"
        ),
        Language.TA: (
            "மன்னிக்கவும், பின்கோடு {pincode} செல்லுபடியாகவில்லை அல்லது சேவைக்கு கிடைக்கவில்லை. "
            "தயவுசெய்து சரியான 6 இலக்க பின்கோடை பகிரவும்."
        ),
    },
    "sunday_rollover": {
        Language.EN: (
            "We don't deliver on Sundays ({requested_date}). The nearest available date is "
            "{suggested_date}. Would you like to schedule delivery for {suggested_date}{slot_clause}?"
        ),
        Language.HINGLISH: (
            "Sunday ({requested_date}) ko delivery nahi hoti hai. Sabse nazdeeki available date "
            "{suggested_date} hai. Kya hum {suggested_date}{slot_clause} ke liye delivery schedule karein?"
        ),
        Language.HI: (
            "रविवार ({requested_date}) को डिलीवरी उपलब्ध नहीं है। सबसे नज़दीकी उपलब्ध तारीख "
            "{suggested_date} है। क्या हम {suggested_date}{slot_clause} के लिए डिलीवरी शेड्यूल करें?"
        ),
        Language.TA: (
            "ஞாயிற்றுக்கிழமை ({requested_date}) டெலிவரி இல்லை. அருகிலுள்ள கிடைக்கும் தேதி "
            "{suggested_date}. {suggested_date}{slot_clause} அன்று டெலிவரி திட்டமிடலாமா?"
        ),
    },
    "date_out_of_range": {
        Language.EN: (
            "Re-attempts can only be scheduled between {today} and {max_date} (IST, excluding Sunday). "
            "Would {suggested_date} work for you instead?"
        ),
        Language.HINGLISH: (
            "Re-attempt sirf {today} se {max_date} (IST, Sunday chhodkar) ke beech schedule ho sakta hai. "
            "Kya {suggested_date} aapke liye theek rahega?"
        ),
        Language.HI: (
            "दोबारा डिलीवरी केवल {today} से {max_date} (IST, रविवार छोड़कर) के बीच शेड्यूल की जा सकती है। "
            "क्या {suggested_date} आपके लिए ठीक रहेगा?"
        ),
        Language.TA: (
            "மீண்டும் டெலிவரி {today} முதல் {max_date} வரை (IST, ஞாயிறு தவிர) மட்டுமே "
            "திட்டமிட முடியும். அதற்குப் பதிலாக {suggested_date} வசதியாக இருக்குமா?"
        ),
    },
    "confirm_reattempt": {
        Language.EN: (
            "Just to confirm — should I schedule a re-attempt for {date} in the {slot_label} slot? "
            "Please reply Yes to confirm or No to change."
        ),
        Language.HINGLISH: (
            "Confirm karne ke liye — kya main {date} ko {slot_label} slot mein re-attempt schedule kar doon? "
            "Confirm karne ke liye Haan ya badalne ke liye Nahi likhein."
        ),
        Language.HI: (
            "पुष्टि के लिए — क्या मैं {date} को {slot_label} के समय दोबारा डिलीवरी शेड्यूल कर दूँ? "
            "कृपया पुष्टि के लिए हाँ या बदलने के लिए नहीं लिखें।"
        ),
        Language.TA: (
            "உறுதிப்படுத்த — {date} அன்று {slot_label} நேரத்தில் மீண்டும் டெலிவரி திட்டமிடலாமா? "
            "உறுதிப்படுத்த ஆம் அல்லது மாற்ற இல்லை எனப் பதிலளிக்கவும்."
        ),
    },
    "confirm_address_update": {
        Language.EN: (
            "Please confirm your updated address: {line1}{landmark_clause}, pincode {pincode}. "
            "Reply Yes to save this address or No to edit."
        ),
        Language.HINGLISH: (
            "Kripya naya address confirm karein: {line1}{landmark_clause}, pincode {pincode}. "
            "Save karne ke liye Haan ya edit karne ke liye Nahi likhein."
        ),
        Language.HI: (
            "कृपया अपना नया पता कन्फर्म करें: {line1}{landmark_clause}, पिनकोड {pincode}। "
            "सेव करने के लिए हाँ या बदलने के लिए नहीं लिखें।"
        ),
        Language.TA: (
            "உங்கள் புதிய முகவரியை உறுதிப்படுத்தவும்: {line1}{landmark_clause}, பின்கோடு {pincode}. "
            "சேமிக்க ஆம் அல்லது திருத்த இல்லை எனப் பதிலளிக்கவும்."
        ),
    },
    "confirm_prepaid": {
        Language.EN: (
            "Please confirm — should I switch your order ({awb}) to prepaid so we can send "
            "an online payment link? Reply Yes to confirm or No to cancel."
        ),
        Language.HINGLISH: (
            "Confirm karne ke liye — kya main aapke order ({awb}) ko prepaid mein badal doon "
            "taaki online payment link bheja ja sake? Haan ya Nahi likhein."
        ),
        Language.HI: (
            "पुष्टि के लिए — क्या मैं आपके ऑर्डर ({awb}) को प्रीपेड में बदल दूँ ताकि ऑनलाइन भुगतान लिंक "
            "भेजा जा सके? कृपया हाँ या नहीं लिखें।"
        ),
        Language.TA: (
            "உறுதிப்படுத்த — ஆன்லைன் கட்டண இணைப்பு அனுப்ப உங்கள் ஆர்டரை ({awb}) ப்ரீபெய்டுக்கு "
            "மாற்றலாமா? ஆம் அல்லது இல்லை எனப் பதிலளிக்கவும்."
        ),
    },
    "confirm_rto": {
        Language.EN: (
            "Please confirm — should I cancel delivery and initiate a return to origin (RTO) "
            "for order ({awb})? Reply Yes to confirm or No to keep it."
        ),
        Language.HINGLISH: (
            "Confirm karne ke liye — kya main aapke order ({awb}) ki delivery cancel karke "
            "return (RTO) shuru kar doon? Haan ya Nahi likhein."
        ),
        Language.HI: (
            "पुष्टि के लिए — क्या मैं आपके ऑर्डर ({awb}) की डिलीवरी रद्द करके रिटर्न (RTO) "
            "शुरू कर दूँ? कृपया हाँ या नहीं लिखें।"
        ),
        Language.TA: (
            "உறுதிப்படுத்த — உங்கள் ஆர்டர் ({awb}) டெலிவரியை ரத்து செய்து திருப்பி அனுப்ப (RTO) "
            "தொடங்கலாமா? ஆம் அல்லது இல்லை எனப் பதிலளிக்கவும்."
        ),
    },
    "write_succeeded_reattempt": {
        Language.EN: "Done! Your re-attempt is confirmed for {date} ({slot_label} slot) for order {awb}.",
        Language.HINGLISH: "Ho gaya! Aapke order {awb} ka re-attempt {date} ({slot_label} slot) ke liye confirm hai.",
        Language.HI: "हो गया! आपके ऑर्डर {awb} की दोबारा डिलीवरी {date} ({slot_label}) के लिए कन्फर्म हो गई है।",
        Language.TA: "முடிந்தது! உங்கள் ஆர்டர் {awb} மீண்டும் டெலிவரி {date} ({slot_label}) அன்று உறுதிசெய்யப்பட்டது.",
    },
    "write_succeeded_address_update": {
        Language.EN: (
            "Done! Your delivery address for {awb} has been updated to: "
            "{line1}{landmark_clause}, pincode {pincode}."
        ),
        Language.HINGLISH: (
            "Ho gaya! Order {awb} ka address update ho gaya hai: "
            "{line1}{landmark_clause}, pincode {pincode}."
        ),
        Language.HI: (
            "हो गया! ऑर्डर {awb} का पता अपडेट कर दिया गया है: "
            "{line1}{landmark_clause}, पिनकोड {pincode}।"
        ),
        Language.TA: (
            "முடிந்தது! ஆர்டர் {awb} முகவரி புதுப்பிக்கப்பட்டது: "
            "{line1}{landmark_clause}, பின்கோடு {pincode}."
        ),
    },
    "write_succeeded_prepaid": {
        Language.EN: (
            "Done! Order {awb} has been switched to prepaid. Our courier system will send "
            "the online payment link shortly."
        ),
        Language.HINGLISH: (
            "Ho gaya! Order {awb} prepaid par switch ho gaya hai. Courier system jald hi "
            "online payment link bhej dega."
        ),
        Language.HI: (
            "हो गया! ऑर्डर {awb} प्रीपेड में बदल दिया गया है। कूरियर सिस्टम जल्द ही ऑनलाइन भुगतान "
            "लिंक भेज देगा।"
        ),
        Language.TA: (
            "முடிந்தது! ஆர்டர் {awb} ப்ரீபெய்டுக்கு மாற்றப்பட்டது. கூரியர் அமைப்பு விரைவில் "
            "ஆன்லைன் கட்டண இணைப்பை அனுப்பும்."
        ),
    },
    "write_succeeded_rto": {
        Language.EN: "Done! A return to origin (RTO) has been recorded for order {awb}.",
        Language.HINGLISH: "Ho gaya! Order {awb} ke liye return (RTO) register kar diya gaya hai.",
        Language.HI: "हो गया! ऑर्डर {awb} के लिए रिटर्न (RTO) दर्ज कर दिया गया है।",
        Language.TA: "முடிந்தது! ஆர்டர் {awb} திருப்பி அனுப்ப (RTO) பதிவு செய்யப்பட்டது.",
    },
    "write_pending_reconcile": {
        Language.EN: (
            "We've submitted your request for order {awb}, and our operations team is confirming "
            "its status with the courier system. We'll update you shortly."
        ),
        Language.HINGLISH: (
            "Humne aapki request order {awb} ke liye bhej di hai, aur humari ops team courier "
            "system se status verify kar rahi hai. Jald hi update denge."
        ),
        Language.HI: (
            "हमने आपके ऑर्डर {awb} का अनुरोध भेज दिया है और हमारी ऑप्स टीम कूरियर सिस्टम से "
            "स्थिति की पुष्टि कर रही है। हम जल्द ही अपडेट देंगे।"
        ),
        Language.TA: (
            "உங்கள் ஆர்டர் {awb} கோரிக்கை சமர்ப்பிக்கப்பட்டது. எங்கள் செயல்பாட்டுக் குழு "
            "கூரியர் அமைப்பில் நிலையைச் சரிபார்த்து வருகிறது. விரைவில் தெரிவிப்போம்."
        ),
    },
    "address_clarify": {
        Language.EN: (
            "To update the delivery address accurately, please share your house/flat number & street, "
            "a nearby landmark, and the 6-digit pincode."
        ),
        Language.HINGLISH: (
            "Address sahi se update karne ke liye kripya house/flat number aur street, "
            "ek nazdeeki landmark, aur 6-digit pincode share karein."
        ),
        Language.HI: (
            "पता सही से अपडेट करने के लिए कृपया मकान/फ्लैट नंबर और गली, नज़दीकी लैंडमार्क "
            "और 6 अंकों का पिनकोड साझा करें।"
        ),
        Language.TA: (
            "முகவரியைச் சரியாகப் புதுப்பிக்க, தயவுசெய்து வீடு/பிளாட் எண் மற்றும் தெரு, "
            "அருகிலுள்ள அடையாளம், மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்."
        ),
    },
    "address_ops_handoff": {
        Language.EN: (
            "I couldn't capture your full address automatically, so I've flagged this order for "
            "our ops team to verify with you directly ({contact_label})."
        ),
        Language.HINGLISH: (
            "Main poora address automatically capture nahi kar paaya, isliye maine yeh order "
            "ops team ko direct verification ke liye forward kar diya hai ({contact_label})."
        ),
        Language.HI: (
            "मैं पूरा पता स्वतः दर्ज नहीं कर सका, इसलिए मैंने यह ऑर्डर सीधा सत्यापन के लिए "
            "हमारी ऑप्स टीम को भेज दिया है ({contact_label})।"
        ),
        Language.TA: (
            "முழு முகவரியையும் தானாகப் பதிவு செய்ய முடியவில்லை, எனவே நேரடி சரிபார்ப்பிற்காக "
            "இந்த ஆர்டரை எங்கள் செயல்பாட்டுக் குழுவிற்கு அனுப்பியுள்ளேன் ({contact_label})."
        ),
    },
    "redirect": {
        Language.EN: (
            "I can only help with your delivery ({awb}). Would you like to schedule a re-attempt, "
            "update your address, switch to prepaid, or return the order?"
        ),
        Language.HINGLISH: (
            "Main sirf aapki delivery ({awb}) mein madad kar sakta hoon. Kya aap re-attempt, "
            "address update, prepaid link ya return chahte hain?"
        ),
        Language.HI: (
            "मैं केवल आपकी डिलीवरी ({awb}) में सहायता कर सकता हूँ। क्या आप दोबारा डिलीवरी, "
            "पता अपडेट, प्रीपेड लिंक या रिटर्न चाहते हैं?"
        ),
        Language.TA: (
            "உங்கள் டெலிவரி ({awb}) தொடர்பாக மட்டுமே என்னால் உதவ முடியும். மீண்டும் டெலிவரி, "
            "முகவரி மாற்றம், ப்ரீபெய்ட் இணைப்பு அல்லது திருப்பி அனுப்புதலில் எதைத் தேர்வு செய்கிறீர்கள்?"
        ),
    },
}


def opener_key_for_reason(reason_code: str | None) -> str:
    """Map TMS NDR reason code to its reason-specific opener template key."""
    if not reason_code:
        return "opener_default"
    return _REASON_TO_OPENER_KEY.get(reason_code.strip().upper(), "opener_default")


def _localize_slot(slot: str | None, language: Language) -> str:
    if not slot:
        return ""
    key = str(slot).strip().lower()
    mapping = _SLOT_LABELS.get(key)
    if mapping:
        return mapping.get(language, mapping[Language.EN])
    return str(slot).strip()


def _build_template_context(language: Language, kwargs: dict[str, Any]) -> dict[str, str]:
    brand_raw = str(kwargs.get("brand_name") or "").strip()
    brand_label = brand_raw if brand_raw else "order"
    awb = str(kwargs.get("awb") or "").strip()
    cod_raw = kwargs.get("cod_amount")
    cod_str = str(cod_raw).strip() if cod_raw is not None and str(cod_raw).strip() not in ("", "None") else ""
    cod_clause = f" (COD ₹{cod_str})" if cod_str else ""

    contact_raw = str(kwargs.get("escalation_contact") or "").strip()
    default_contacts = {
        Language.EN: "our support desk",
        Language.HINGLISH: "humare support desk",
        Language.HI: "हमारे सपोर्ट डेस्क",
        Language.TA: "எங்கள் ஆதரவு குழு",
    }
    contact_label = contact_raw if contact_raw else default_contacts[language]

    landmark_raw = str(kwargs.get("landmark") or "").strip()
    landmark_prefixes = {
        Language.EN: f", near {landmark_raw}",
        Language.HINGLISH: f", {landmark_raw} ke paas",
        Language.HI: f", {landmark_raw} के पास",
        Language.TA: f", {landmark_raw} அருகில்",
    }
    landmark_clause = landmark_prefixes[language] if landmark_raw else ""

    slot_label = _localize_slot(kwargs.get("slot"), language)
    slot_clause_map = {
        Language.EN: f" ({slot_label} slot)",
        Language.HINGLISH: f" ({slot_label} slot)",
        Language.HI: f" ({slot_label})",
        Language.TA: f" ({slot_label})",
    }
    slot_clause = slot_clause_map[language] if slot_label else ""

    return {
        "brand_name": brand_raw,
        "brand_label": brand_label,
        "awb": awb,
        "cod_amount": cod_str,
        "cod_clause": cod_clause,
        "item_summary": str(kwargs.get("item_summary") or "").strip(),
        "escalation_contact": contact_raw,
        "contact_label": contact_label,
        "pincode": str(kwargs.get("pincode") or "").strip(),
        "requested_date": str(kwargs.get("requested_date") or "").strip(),
        "suggested_date": str(kwargs.get("suggested_date") or "").strip(),
        "today": str(kwargs.get("today") or "").strip(),
        "max_date": str(kwargs.get("max_date") or "").strip(),
        "date": str(kwargs.get("date") or "").strip(),
        "slot": str(kwargs.get("slot") or "").strip(),
        "slot_label": slot_label,
        "slot_clause": slot_clause,
        "line1": str(kwargs.get("line1") or "").strip(),
        "landmark": landmark_raw,
        "landmark_clause": landmark_clause,
        "city": str(kwargs.get("city") or "").strip(),
        "reason": str(kwargs.get("reason") or "").strip(),
    }


def render_template(key: str, language: Language, **kwargs: Any) -> str:
    """Render a localized message template with local interpolation for raw addresses."""
    if key not in TEMPLATES:
        raise KeyError(f"Unknown template key: {key}")

    lang = language if isinstance(language, Language) else Language(language)
    template = TEMPLATES[key].get(lang) or TEMPLATES[key][Language.EN]
    ctx = _build_template_context(lang, kwargs)
    rendered = template.format_map(ctx)
    # Collapse minor whitespace artifacts when optional fields are blank.
    rendered = re.sub(r"\(\s*\)", "", rendered)
    rendered = re.sub(r"\s{2,}", " ", rendered).strip()
    return rendered
