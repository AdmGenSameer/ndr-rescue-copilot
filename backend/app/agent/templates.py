"""Warm, human, supportive multilingual templates (en, hinglish, hi, ta) with local PII interpolation.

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
            "Hi! We tried delivering your {brand_label} order ({awb}){cod_clause} earlier, "
            "but couldn't reach you. No worries at all — let us know which day over the next "
            "3 days (except Sunday) and time (morning, afternoon, or evening) suits you best."
        ),
        Language.HINGLISH: (
            "Namaste ji! Humne aapka {brand_label} order ({awb}){cod_clause} deliver karne ki "
            "koshish ki thi, par shayad aap busy the. Koi baat nahi — aap agle 3 din mein "
            "(Sunday chhodkar) kaunsa din aur time (subah, dopahar ya shaam) prefer karenge?"
        ),
        Language.HI: (
            "नमस्ते जी! हमने आपका {brand_label} ऑर्डर ({awb}){cod_clause} डिलीवर करने की "
            "कोशिश की थी, लेकिन शायद आपसे संपर्क नहीं हो सका। कोई बात नहीं — आप अगले 3 दिनों में "
            "(रविवार छोड़कर) किस दिन और समय (सुबह, दोपहर या शाम) डिलीवरी चाहेंगे?"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டரை ({awb}){cod_clause} டெலிவரி செய்ய "
            "முயன்றோம், ஆனால் உங்களைத் தொடர்பு கொள்ள முடியவில்லை. பரவாயில்லை — அடுத்த 3 நாட்களில் "
            "(ஞாயிறு தவிர) எந்த நாளும் நேரமும் (காலை, மதியம் அல்லது மாலை) உங்களுக்கு வசதியாக இருக்கும்?"
        ),
    },
    "opener_address_issue": {
        Language.EN: (
            "Hi! Our delivery partner had a little trouble finding the address for your "
            "{brand_label} order ({awb}){cod_clause}. Could you share your flat or house number, "
            "a nearby landmark, and the 6-digit pincode so we can get it right next time?"
        ),
        Language.HINGLISH: (
            "Namaste ji! Delivery partner ko aapke {brand_label} order ({awb}){cod_clause} ka "
            "address dhoondhne mein thodi dikkat aayi. Kripya apna house/flat number, paas ka "
            "koi landmark aur 6-digit pincode bhej dein taaki agli baar aasani se pahunch jaaye."
        ),
        Language.HI: (
            "नमस्ते जी! हमारे डिलीवरी पार्टनर को आपके {brand_label} ऑर्डर ({awb}){cod_clause} का "
            "पता खोजने में थोड़ी परेशानी हुई। कृपया मकान/फ्लैट नंबर, नज़दीकी लैंडमार्क और "
            "6 अंकों का पिनकोड साझा करें ताकि अगली बार आसानी से डिलीवरी हो सके।"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டரின் ({awb}){cod_clause} முகவரியைக் கண்டறிய "
            "எங்கள் டெலிவரி கூட்டாளருக்குச் சற்று சிரமம் ஏற்பட்டது. அடுத்த முறை எளிதாக வழங்க, "
            "தயவுசெய்து வீடு/பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்."
        ),
    },
    "opener_future_delivery_requested": {
        Language.EN: (
            "Hi! We noted that you'd prefer your {brand_label} order ({awb}){cod_clause} "
            "on another day. Which date in the next 3 days (excluding Sunday) and time "
            "(morning, afternoon, or evening) works smoothly for you?"
        ),
        Language.HINGLISH: (
            "Namaste ji! Humein update mila ki aap apna {brand_label} order ({awb}){cod_clause} "
            "baad mein receive karna chahte hain. Agle 3 din mein (Sunday chhodkar) kaunsa din "
            "aur time (subah, dopahar ya shaam) aapke liye comfortable rahega?"
        ),
        Language.HI: (
            "नमस्ते जी! हमें जानकारी मिली कि आप अपना {brand_label} ऑर्डर ({awb}){cod_clause} "
            "बाद में प्राप्त करना चाहते हैं। अगले 3 दिनों में (रविवार छोड़कर) कौन-सा दिन "
            "और समय (सुबह, दोपहर या शाम) आपके लिए सुविधाजनक रहेगा?"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டரை ({awb}){cod_clause} வேறொரு நாளில் பெற "
            "விரும்புவதாக அறிந்தோம். அடுத்த 3 நாட்களில் (ஞாயிறு தவிர) எந்த நாளும் நேரமும் "
            "(காலை, மதியம் அல்லது மாலை) உங்களுக்கு வசதியாக இருக்கும்?"
        ),
    },
    "opener_customer_refused": {
        Language.EN: (
            "Hi! Our delivery partner noted that your {brand_label} order ({awb}){cod_clause} "
            "was declined at the door. Totally fine either way — would you like us to try "
            "delivering again, or go ahead and mark it for return?"
        ),
        Language.HINGLISH: (
            "Namaste ji! Delivery ke time aapka {brand_label} order ({awb}){cod_clause} mana "
            "kar diya gaya tha. Koi dikkat nahi — bata dein kya aap chahte hain hum dobara "
            "bhej dein, ya order return (RTO) kar dein?"
        ),
        Language.HI: (
            "नमस्ते जी! डिलीवरी के समय आपका {brand_label} ऑर्डर ({awb}){cod_clause} अस्वीकार "
            "किया गया था। कोई बात नहीं — बताएं क्या आप चाहते हैं हम इसे दोबारा भेजें, या "
            "ऑर्डर वापस (RTO) कर दें?"
        ),
        Language.TA: (
            "வணக்கம்! டெலிவரியின்போது உங்கள் {brand_label} ஆர்டர் ({awb}){cod_clause} "
            "வேண்டாம் எனத் தெரிவிக்கப்பட்டதாகக் குறிக்கப்பட்டுள்ளது. பரவாயில்லை — மீண்டும் "
            "டெலிவரி செய்யலாமா, அல்லது ஆர்டரைத் திருப்பி அனுப்ப (RTO) ஏற்பாடு செய்யலாமா?"
        ),
    },
    "opener_cod_not_ready": {
        Language.EN: (
            "Hi! Delivery for your {brand_label} order ({awb}){cod_clause} couldn't go through "
            "since cash wasn't handy. Would you prefer an online UPI/prepaid payment link, "
            "or a fresh COD attempt at a time that suits you?"
        ),
        Language.HINGLISH: (
            "Namaste ji! Cash ready na hone ki wajah se aapka {brand_label} order ({awb}){cod_clause} "
            "deliver nahi ho paaya. Agar aap chahein toh main online UPI/prepaid link bhejwa sakta hoon, "
            "ya aapke hisaab se dobara COD delivery rakh dein?"
        ),
        Language.HI: (
            "नमस्ते जी! नकद तैयार न होने के कारण आपका {brand_label} ऑर्डर ({awb}){cod_clause} "
            "डिलीवर नहीं हो पाया। अगर आप चाहें तो हम ऑनलाइन UPI/प्रीपेड लिंक भेज सकते हैं, "
            "या आपकी सुविधा के समय पर दोबारा COD डिलीवरी रख दें?"
        ),
        Language.TA: (
            "வணக்கம்! பணம் தயாராக இல்லாததால் உங்கள் {brand_label} ஆர்டர் ({awb}){cod_clause} "
            "டெலிவரி செய்ய முடியவில்லை. நீங்கள் விரும்பினால் ஆன்லைன் UPI/ப்ரீபெய்ட் இணைப்பை "
            "அனுப்பலாமா, அல்லது உங்கள் வசதிக்கேற்ப மீண்டும் COD டெலிவரி ஏற்பாடு செய்யலாமா?"
        ),
    },
    "opener_default": {
        Language.EN: (
            "Hi! We couldn't complete delivery for your {brand_label} order ({awb}){cod_clause}. "
            "Let me know how you'd like to handle it — reschedule, update address, pay online, or return."
        ),
        Language.HINGLISH: (
            "Namaste ji! Aapke {brand_label} order ({awb}){cod_clause} ki delivery abhi complete "
            "nahi ho paayi hai. Bata dein aap kya prefer karenge — nayi date, address update, "
            "online payment link ya return?"
        ),
        Language.HI: (
            "नमस्ते जी! आपके {brand_label} ऑर्डर ({awb}){cod_clause} की डिलीवरी अभी पूरी नहीं "
            "हो पाई है। कृपया बताएं आप कैसे आगे बढ़ना चाहेंगे — नई तारीख, पता अपडेट, ऑनलाइन "
            "भुगतान लिंक या रिटर्न?"
        ),
        Language.TA: (
            "வணக்கம்! உங்கள் {brand_label} ஆர்டரின் ({awb}){cod_clause} டெலிவரி இன்னும் "
            "நிறைவடையவில்லை. எப்படித் தொடர விரும்புகிறீர்கள் — புதிய தேதி, முகவரி மாற்றம், "
            "ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புதல்?"
        ),
    },
    "reminder": {
        Language.EN: (
            "Just checking in on your {brand_label} order ({awb}) whenever you get a moment. "
            "Reply with a convenient slot, an address update, a prepaid request, or return."
        ),
        Language.HINGLISH: (
            "Bas ek pyaar bhara reminder tha aapke {brand_label} order ({awb}) ke liye. Jab bhi "
            "aap free hon, bata dein ki delivery kab rakhein, address update karein ya return karein."
        ),
        Language.HI: (
            "आपके {brand_label} ऑर्डर ({awb}) के लिए बस एक छोटा-सा अनुरोध है। जब भी आप खाली हों, "
            "बताएं कि डिलीवरी कब रखें, पता अपडेट करें या रिटर्न कर दें।"
        ),
        Language.TA: (
            "உங்கள் {brand_label} ஆர்டர் ({awb}) குறித்த ஒரு சிறிய நினைவூட்டல். நேரம் கிடைக்கும்போது "
            "மீண்டும் டெலிவரி, முகவரி மாற்றம், ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புதல் பற்றித் தெரிவிக்கவும்."
        ),
    },
    # Followed by the question that is still open.
    "reminder_open_question": {
        Language.EN: "Just checking in on your {brand_label} order ({awb}), whenever you get a moment.",
        Language.HINGLISH: "Aapke {brand_label} order ({awb}) ke liye bas ek chhota sa reminder ji.",
        Language.HI: "आपके {brand_label} ऑर्डर ({awb}) के लिए बस एक छोटा-सा रिमाइंडर जी।",
        Language.TA: "உங்கள் {brand_label} ஆர்டர் ({awb}) குறித்த ஒரு சிறிய நினைவூட்டல்.",
    },
    # The customer sent a photo, a voice note or a location.
    "text_only": {
        Language.EN: "Sorry, I can only read text messages here. Could you please type your reply?",
        Language.HINGLISH: "Maaf kijiye, main yahan sirf text message padh sakta hoon. Kripya apna jawab type karke bhej dein.",
        Language.HI: "माफ़ कीजिए, मैं यहाँ केवल टेक्स्ट संदेश पढ़ सकता हूँ। कृपया अपना जवाब लिखकर भेजें।",
        Language.TA: "மன்னிக்கவும், இங்கே என்னால் எழுத்துச் செய்திகளை மட்டுமே படிக்க முடியும். தயவுசெய்து உங்கள் பதிலைத் தட்டச்சு செய்து அனுப்பவும்.",
    },
    "opt_out_confirm": {
        Language.EN: "Got it — you're opted out, and we won't message you further about this shipment. Wishing you a good day!",
        Language.HINGLISH: "Bilkul ji, maine aapko opt-out kar diya hai. Ab is shipment ke liye aapko aur messages nahi aayenge. Apna khayal rakhein!",
        Language.HI: "जी बिल्कुल, हमने आपको ऑप्ट-आउट कर दिया है। अब इस ऑर्डर के लिए आपको और संदेश नहीं आएंगे। आपका दिन शुभ हो!",
        Language.TA: "புரிந்தது — உங்களை விருப்ப விலக்கம் செய்துவிட்டோம். இந்த ஆர்டர் குறித்து இனி செய்திகள் அனுப்ப மாட்டோம். நன்றி!",
    },
    "abuse_close": {
        Language.EN: (
            "I'm really sorry for the trouble you've had. I'll close this chat right here without "
            "changing anything on your order. If you need help anytime, please reach out to {contact_label}."
        ),
        Language.HINGLISH: (
            "Aapko jo pareshaani hui uske liye dil se maafi chahte hain. Main yeh chat yahin close "
            "kar raha hoon aur aapke order mein koi badlaav nahi kiya hai. Madad ke liye aap "
            "{contact_label} se baat kar sakte hain."
        ),
        Language.HI: (
            "आपको जो परेशानी हुई उसके लिए हमें दिल से खेद है। मैं यह चैट यहीं बंद कर रहा हूँ "
            "और ऑर्डर में कोई बदलाव नहीं किया गया है। किसी भी सहायता के लिए कृपया {contact_label} "
            "से संपर्क करें।"
        ),
        Language.TA: (
            "உங்களுக்கு ஏற்பட்ட சிரமத்திற்கு மனம் வருந்துகிறோம். உங்கள் ஆர்டரில் எந்த மாற்றமும் "
            "செய்யாமல் இந்த உரையாடலை இத்துடன் முடித்துக் கொள்கிறேன். உதவிக்கு {contact_label} ஐத் "
            "தொடர்பு கொள்ளலாம்."
        ),
    },
    "no_promise_refusal": {
        Language.EN: (
            "I understand why you're asking, though I cannot promise discounts, refunds, or "
            "free delivery from my side. I'd be glad to reschedule delivery, share an online payment "
            "link, update your address, or arrange a return — whatever works best for you."
        ),
        Language.HINGLISH: (
            "Main samajhta hoon ji, par meri taraf se kisi discount, refund ya free delivery ka "
            "waada nahi kar sakta. Agar aap chahein toh main delivery reschedule, online payment link, "
            "address update ya return mein aapki poori madad kar sakta hoon."
        ),
        Language.HI: (
            "मैं आपकी बात समझता हूँ, लेकिन अपनी ओर से किसी छूट, रिफंड या फ्री डिलीवरी का वादा "
            "नहीं कर सकता। यदि आप चाहें तो मैं दोबारा डिलीवरी, ऑनलाइन भुगतान लिंक, पता अपडेट या "
            "रिटर्न में आपकी मदद कर सकता हूँ।"
        ),
        Language.TA: (
            "உங்கள் விருப்பத்தைப் புரிந்துகொள்கிறேன், ஆனால் என்னால் தள்ளுபடி, பணம் திருப்பி அல்லது "
            "இலவச டெலிவரி குறித்து எந்த உறுதியும் அளிக்க முடியாது. மீண்டும் டெலிவரி, ஆன்லைன் "
            "கட்டணம், முகவரி மாற்றம் அல்லது திருப்பி அனுப்ப உதவத் தயாராக இருக்கிறேன்."
        ),
    },
    # Prefix for replies that also handle a request or repeat a pending confirmation.
    "no_promise_short": {
        Language.EN: "I cannot promise discounts, refunds, or free delivery.",
        Language.HINGLISH: "Main discount, refund ya free delivery ka waada nahi kar sakta.",
        Language.HI: "मैं छूट, रिफंड या फ्री डिलीवरी का वादा नहीं कर सकता।",
        Language.TA: "தள்ளுபடி, பணம் திருப்பி அளித்தல் அல்லது இலவச டெலிவரி உறுதி அளிக்க முடியாது.",
    },
    "pincode_rejected": {
        Language.EN: (
            "Sorry, pincode {pincode} doesn't seem valid or serviceable right now. "
            "Could you double-check and share a 6-digit pincode that works for you?"
        ),
        Language.HINGLISH: (
            "Maaf kijiye ji, pincode {pincode} sahi ya serviceable nahi lag raha hai. "
            "Kripya ek baar check karke sahi 6-digit pincode bata dein?"
        ),
        Language.HI: (
            "माफ़ कीजिए जी, पिनकोड {pincode} सही या सेवा योग्य नहीं लग रहा है। "
            "कृपया एक बार जांचकर सही 6 अंकों का पिनकोड साझा करें?"
        ),
        Language.TA: (
            "மன்னிக்கவும், பின்கோடு {pincode} செல்லுபடியாகவில்லை அல்லது சேவைக்குக் கிடைக்கவில்லை. "
            "சரியான 6 இலக்க பின்கோடைச் சரிபார்த்துப் பகிர முடியுமா?"
        ),
    },
    "pincode_check_failed": {
        Language.EN: (
            "Sorry, I couldn't check pincode {pincode} just now because the courier system isn't "
            "responding. I've kept what you sent, and nothing has been changed yet. Reply Yes in "
            "a minute and I'll check it again."
        ),
        Language.HINGLISH: (
            "Maaf kijiye ji, courier system abhi jawab nahi de raha, isliye pincode {pincode} "
            "check nahi ho paaya. Aapki di hui jaankari mere paas hai, abhi koi badlaav nahi hua. "
            "Ek minute baad Haan likh dein, main dobara check kar loonga."
        ),
        Language.HI: (
            "माफ़ कीजिए जी, कूरियर सिस्टम अभी जवाब नहीं दे रहा, इसलिए पिनकोड {pincode} जांच नहीं "
            "हो पाई। आपकी दी हुई जानकारी मेरे पास है, अभी कोई बदलाव नहीं हुआ है। एक मिनट बाद हाँ "
            "लिख दें, मैं फिर से जांच लूँगा।"
        ),
        Language.TA: (
            "மன்னிக்கவும், கூரியர் அமைப்பு இப்போது பதிலளிக்காததால் பின்கோடு {pincode} ஐச் சரிபார்க்க "
            "முடியவில்லை. நீங்கள் அனுப்பியதை வைத்திருக்கிறேன், இதுவரை எந்த மாற்றமும் இல்லை. ஒரு "
            "நிமிடம் கழித்து ஆம் என அனுப்பினால் மீண்டும் சரிபார்க்கிறேன்."
        ),
    },
    "temporary_trouble": {
        Language.EN: (
            "Sorry, I couldn't read your message just now because of a technical problem on our "
            "side. Nothing on your order has changed. Could you send it again in a minute?"
        ),
        Language.HINGLISH: (
            "Maaf kijiye ji, humari taraf se ek technical dikkat ki wajah se aapka message abhi "
            "samajh nahi paaya. Aapke order mein koi badlaav nahi hua hai. Kripya ek minute baad "
            "dobara bhej dein?"
        ),
        Language.HI: (
            "माफ़ कीजिए जी, हमारी तरफ़ की एक तकनीकी दिक्कत के कारण आपका संदेश अभी समझ नहीं पाया। "
            "आपके ऑर्डर में कोई बदलाव नहीं हुआ है। कृपया एक मिनट बाद दोबारा भेज दें?"
        ),
        Language.TA: (
            "மன்னிக்கவும், எங்கள் தரப்பு தொழில்நுட்பக் கோளாறால் உங்கள் செய்தியை இப்போது படிக்க "
            "முடியவில்லை. உங்கள் ஆர்டரில் எந்த மாற்றமும் இல்லை. ஒரு நிமிடம் கழித்து மீண்டும் அனுப்ப முடியுமா?"
        ),
    },
    "nothing_changed_yet": {
        Language.EN: (
            "Just to be clear, I haven't changed anything on your order ({awb}) yet. Would you like "
            "to pick a delivery day, update the address, pay online, or return it?"
        ),
        Language.HINGLISH: (
            "Abhi tak aapke order ({awb}) mein koi badlaav nahi hua hai ji. Aap delivery ka din "
            "chunna, address update, online payment ya return, kya chahenge?"
        ),
        Language.HI: (
            "अभी तक आपके ऑर्डर ({awb}) में कोई बदलाव नहीं हुआ है जी। आप डिलीवरी का दिन चुनना, "
            "पता अपडेट, ऑनलाइन भुगतान या रिटर्न, क्या चाहेंगे?"
        ),
        Language.TA: (
            "உங்கள் ஆர்டரில் ({awb}) இதுவரை எந்த மாற்றமும் செய்யவில்லை. டெலிவரி நாளைத் தேர்வு செய்ய, "
            "முகவரியை மாற்ற, ஆன்லைனில் செலுத்த அல்லது திருப்பி அனுப்ப, எதை விரும்புகிறீர்கள்?"
        ),
    },
    "sunday_rollover": {
        Language.EN: (
            "Our couriers are off on Sundays ({requested_date}), so the earliest we can deliver is "
            "{suggested_date}. Shall I book {suggested_date}{slot_clause} for you?"
        ),
        Language.HINGLISH: (
            "Sunday ({requested_date}) ko humari delivery band rehti hai ji, isliye sabse pehle "
            "{suggested_date} available hai. Kya main {suggested_date}{slot_clause} par delivery rakh doon?"
        ),
        Language.HI: (
            "रविवार ({requested_date}) को हमारी डिलीवरी बंद रहती है जी, इसलिए सबसे पहले "
            "{suggested_date} उपलब्ध है। क्या मैं {suggested_date}{slot_clause} पर डिलीवरी रख दूँ?"
        ),
        Language.TA: (
            "ஞாயிற்றுக்கிழமை ({requested_date}) டெலிவரி இல்லை என்பதால், அடுத்ததாக "
            "{suggested_date} அன்று கிடைக்கிறது. {suggested_date}{slot_clause} அன்று ஏற்பாடு செய்யலாமா?"
        ),
    },
    "date_out_of_range": {
        Language.EN: (
            "We can schedule deliveries between {today} and {max_date} (IST, excluding Sunday). "
            "Would {suggested_date}{slot_clause} work well for you instead?"
        ),
        Language.HINGLISH: (
            "Hum sirf {today} se {max_date} (IST, Sunday chhodkar) ke beech delivery rakh sakte hain. "
            "Kya {suggested_date}{slot_clause} aapke liye comfortable rahega?"
        ),
        Language.HI: (
            "हम केवल {today} से {max_date} (IST, रविवार छोड़कर) के बीच डिलीवरी रख सकते हैं। "
            "क्या {suggested_date}{slot_clause} आपके लिए सुविधाजनक रहेगा?"
        ),
        Language.TA: (
            "{today} முதல் {max_date} வரை (IST, ஞாயிறு தவிர) மட்டுமே டெலிவரி ஏற்பாடு செய்ய முடியும். "
            "அதற்குப் பதிலாக {suggested_date}{slot_clause} உங்களுக்கு வசதியாக இருக்குமா?"
        ),
    },
    # Statements only: the slot question follows, so a "yes" can't be read as a booking.
    "sunday_closed": {
        Language.EN: (
            "Our couriers are off on Sundays ({requested_date}), and the nearest day we can "
            "deliver is {suggested_date}."
        ),
        Language.HINGLISH: (
            "Sunday ({requested_date}) ko humari delivery band rehti hai ji, sabse nazdeeki din "
            "{suggested_date} hai."
        ),
        Language.HI: (
            "रविवार ({requested_date}) को हमारी डिलीवरी बंद रहती है जी, सबसे नज़दीकी दिन "
            "{suggested_date} है।"
        ),
        Language.TA: (
            "ஞாயிற்றுக்கிழமை ({requested_date}) டெலிவரி இல்லை. அருகிலுள்ள நாள் {suggested_date}."
        ),
    },
    "date_window": {
        Language.EN: (
            "We can deliver between {today} and {max_date}, except Sunday. The nearest day to "
            "yours is {suggested_date}."
        ),
        Language.HINGLISH: (
            "Hum {today} se {max_date} ke beech (Sunday chhodkar) delivery kar sakte hain. "
            "Aapke din ke sabse paas {suggested_date} hai."
        ),
        Language.HI: (
            "हम {today} से {max_date} के बीच (रविवार छोड़कर) डिलीवरी कर सकते हैं। "
            "आपके दिन के सबसे पास {suggested_date} है।"
        ),
        Language.TA: (
            "{today} முதல் {max_date} வரை (ஞாயிறு தவிர) டெலிவரி செய்ய முடியும். "
            "நீங்கள் கேட்ட நாளுக்கு அருகிலுள்ள நாள் {suggested_date}."
        ),
    },
    "ask_delivery_day": {
        Language.EN: (
            "Which day would you like the delivery{slot_clause}? We can deliver between {today} "
            "and {max_date}, except Sunday."
        ),
        Language.HINGLISH: (
            "Aap delivery{slot_clause} kis din chahte hain ji? Hum {today} se {max_date} ke beech "
            "(Sunday chhodkar) delivery kar sakte hain."
        ),
        Language.HI: (
            "आप डिलीवरी{slot_clause} किस दिन चाहते हैं जी? हम {today} से {max_date} के बीच "
            "(रविवार छोड़कर) डिलीवरी कर सकते हैं।"
        ),
        Language.TA: (
            "எந்த நாளில் டெலிவரி{slot_clause} வேண்டும்? {today} முதல் {max_date} வரை "
            "(ஞாயிறு தவிர) டெலிவரி செய்ய முடியும்."
        ),
    },
    "confirm_reattempt": {
        Language.EN: (
            "Got it! Shall I go ahead and schedule delivery for {date} during the {slot_label} slot? "
            "Just say Yes to confirm, or tell me if you'd prefer another time."
        ),
        Language.HINGLISH: (
            "Bilkul ji! Kya main {date} ko {slot_label} ke time delivery rakh doon? "
            "Bas Haan bol dein confirm karne ke liye, ya koi aur time chahiye toh Nahi likh kar bata dein."
        ),
        Language.HI: (
            "बिल्कुल जी! क्या मैं {date} को {slot_label} के समय डिलीवरी रख दूँ? "
            "बस हाँ बोल दें कन्फर्म करने के लिए, या कोई बदलाव चाहिए तो नहीं लिखकर बता दें।"
        ),
        Language.TA: (
            "சரிங்க! {date} அன்று {slot_label} நேரத்தில் டெலிவரி ஏற்பாடு செய்யலாமா? "
            "உறுதி செய்ய ஆம் என்றும், மாற்ற வேண்டும் என்றால் இல்லை என்றும் சொல்லுங்கள்."
        ),
    },
    "confirm_address_update": {
        Language.EN: (
            "Thanks for sharing that! Should I save your updated address as {line1}{landmark_clause}, "
            "pincode {pincode}? Just reply Yes to confirm or No to edit."
        ),
        Language.HINGLISH: (
            "Shukriya ji! Kya main aapka naya address yeh save kar doon — {line1}{landmark_clause}, "
            "pincode {pincode}? Confirm karne ke liye Haan ya kuch badalna ho toh Nahi bata dein."
        ),
        Language.HI: (
            "धन्यवाद जी! क्या मैं आपका नया पता यह सेव कर दूँ — {line1}{landmark_clause}, "
            "पिनकोड {pincode}? कन्फर्म करने के लिए हाँ या बदलने के लिए नहीं बता दें।"
        ),
        Language.TA: (
            "நன்றி! உங்கள் புதிய முகவரியை இவ்வாறு சேமிக்கலாமா — {line1}{landmark_clause}, "
            "பின்கோடு {pincode}? உறுதி செய்ய ஆம் அல்லது திருத்த இல்லை எனப் பதிலளிக்கவும்."
        ),
    },
    "confirm_prepaid": {
        Language.EN: (
            "Sure! Should I switch order ({awb}) to prepaid so our courier system can send you "
            "an online payment link? Just say Yes to go ahead or No to keep it as COD."
        ),
        Language.HINGLISH: (
            "Bilkul ji! Kya main aapke order ({awb}) ko prepaid par kar doon taaki aapko online "
            "payment link mil jaaye? Aage badhne ke liye Haan ya COD rakhne ke liye Nahi bata dein."
        ),
        Language.HI: (
            "बिल्कुल जी! क्या मैं आपके ऑर्डर ({awb}) को प्रीपेड में बदल दूँ ताकि आपको ऑनलाइन "
            "भुगतान लिंक मिल सके? आगे बढ़ने के लिए हाँ या बदलने के लिए नहीं बता दें।"
        ),
        Language.TA: (
            "கண்டிப்பாக! உங்கள் ஆர்டருக்கு ({awb}) ஆன்லைன் கட்டண இணைப்பு அனுப்ப ப்ரீபெய்டுக்கு "
            "மாற்றலாமா? தொடர ஆம் அல்லது வேண்டாம் என்றால் இல்லை எனத் தெரிவிக்கவும்."
        ),
    },
    "confirm_rto": {
        Language.EN: (
            "Understood. Should I cancel delivery and mark order ({awb}) for return to origin? "
            "Please confirm with Yes, or say No if you'd still like to receive it."
        ),
        Language.HINGLISH: (
            "Samajh gaya ji. Kya main aapke order ({awb}) ki delivery cancel karke return (RTO) "
            "mark kar doon? Confirm karne ke liye Haan, ya agar order chahiye toh Nahi bata dein."
        ),
        Language.HI: (
            "समझ गया जी। क्या मैं आपके ऑर्डर ({awb}) की डिलीवरी रद्द करके रिटर्न (RTO) दर्ज कर दूँ? "
            "पुष्टि के लिए हाँ, या ऑर्डर चाहिए तो नहीं बता दें।"
        ),
        Language.TA: (
            "புரிந்தது. உங்கள் ஆர்டர் ({awb}) டெலிவரியை ரத்து செய்து திருப்பி அனுப்ப (RTO) "
            "பதிவு செய்யலாமா? உறுதி செய்ய ஆம் அல்லது ஆர்டர் வேண்டுமென்றால் இல்லை எனக் கூறவும்."
        ),
    },
    "write_succeeded_reattempt": {
        Language.EN: "All set! Your delivery for order {awb} is booked for {date} ({slot_label} slot). Thank you for helping us coordinate!",
        Language.HINGLISH: "Ho gaya ji! Aapke order {awb} ki delivery {date} ({slot_label} slot) ke liye pakki ho gayi hai. Dhanyavaad!",
        Language.HI: "हो गया जी! आपके ऑर्डर {awb} की डिलीवरी {date} ({slot_label}) के लिए पक्की हो गई है। धन्यवाद!",
        Language.TA: "அனைத்தும் தயார்! உங்கள் ஆர்டர் {awb} {date} ({slot_label}) அன்று டெலிவரி செய்யப் பதிவு செய்யப்பட்டது. நன்றி!",
    },
    "write_succeeded_address_update": {
        Language.EN: (
            "All set! We've updated the delivery address for {awb} to {line1}{landmark_clause}, "
            "pincode {pincode}."
        ),
        Language.HINGLISH: (
            "Ho gaya ji! Order {awb} ka naya address update ho gaya hai: "
            "{line1}{landmark_clause}, pincode {pincode}."
        ),
        Language.HI: (
            "हो गया जी! ऑर्डर {awb} का नया पता अपडेट हो गया है: "
            "{line1}{landmark_clause}, पिनकोड {pincode}।"
        ),
        Language.TA: (
            "முடிந்தது! ஆர்டர் {awb} க்கான புதிய முகவரி புதுப்பிக்கப்பட்டது: "
            "{line1}{landmark_clause}, பின்கோடு {pincode}."
        ),
    },
    "write_succeeded_prepaid": {
        Language.EN: (
            "All set! Order {awb} is now switched to prepaid — our courier system will send your "
            "online payment link shortly."
        ),
        Language.HINGLISH: (
            "Ho gaya ji! Order {awb} prepaid par ho gaya hai — thodi hi der mein courier ki taraf "
            "se aapko online payment link mil jaayega."
        ),
        Language.HI: (
            "हो गया जी! ऑर्डर {awb} प्रीपेड में बदल दिया गया है — कूरियर की ओर से जल्द ही "
            "आपको ऑनलाइन भुगतान लिंक भेज दिया जाएगा।"
        ),
        Language.TA: (
            "முடிந்தது! ஆர்டர் {awb} ப்ரீபெய்டுக்கு மாற்றப்பட்டது — கூரியர் அமைப்பிலிருந்து "
            "விரைவில் ஆன்லைன் கட்டண இணைப்பு அனுப்பப்படும்."
        ),
    },
    "write_succeeded_rto": {
        Language.EN: "Done — we've recorded a return (RTO) for order {awb} as requested. Thank you for letting us know.",
        Language.HINGLISH: "Theek hai ji — aapke kehne par order {awb} ke liye return (RTO) register kar diya gaya hai. Batane ke liye shukriya.",
        Language.HI: "जी ठीक है — आपके अनुरोध पर ऑर्डर {awb} के लिए रिटर्न (RTO) दर्ज कर दिया गया है। जानकारी देने के लिए धन्यवाद।",
        Language.TA: "சரி — உங்கள் விருப்பப்படி ஆர்டர் {awb} திருப்பி அனுப்ப (RTO) பதிவு செய்யப்பட்டது. தெரிவித்தமைக்கு நன்றி.",
    },
    # What stands now. No questions here: the customer's next "yes" would seem to answer them.
    "standing_reattempt": {
        Language.EN: (
            "Your delivery for order {awb} is booked for {date}{slot_clause}. If you need another "
            "day or time, just tell me here."
        ),
        Language.HINGLISH: (
            "Aapke order {awb} ki delivery {date}{slot_clause} ke liye pakki hai ji. Koi aur din ya "
            "time chahiye toh yahin bata dein."
        ),
        Language.HI: (
            "आपके ऑर्डर {awb} की डिलीवरी {date}{slot_clause} के लिए पक्की है जी। कोई और दिन या समय "
            "चाहिए तो यहीं बता दें।"
        ),
        Language.TA: (
            "உங்கள் ஆர்டர் {awb} டெலிவரி {date}{slot_clause} அன்று பதிவாகியுள்ளது. வேறு நாள் அல்லது "
            "நேரம் வேண்டுமென்றால் இங்கேயே சொல்லுங்கள்."
        ),
    },
    "standing_address_update": {
        Language.EN: (
            "The new address for order {awb} is saved. If you'd like a particular day and time for "
            "the delivery, just tell me here."
        ),
        Language.HINGLISH: (
            "Order {awb} ka naya address save ho chuka hai ji. Delivery ke liye koi khaas din aur "
            "time chahiye toh yahin bata dein."
        ),
        Language.HI: (
            "ऑर्डर {awb} का नया पता सेव हो चुका है जी। डिलीवरी के लिए कोई खास दिन और समय चाहिए तो "
            "यहीं बता दें।"
        ),
        Language.TA: (
            "ஆர்டர் {awb} க்கான புதிய முகவரி சேமிக்கப்பட்டுள்ளது. டெலிவரிக்கு குறிப்பிட்ட நாள், நேரம் "
            "வேண்டுமென்றால் இங்கேயே சொல்லுங்கள்."
        ),
    },
    "standing_prepaid": {
        Language.EN: (
            "Order {awb} is switched to online payment, and the courier system sends the payment "
            "link. If you'd like a particular delivery day and time, just tell me here."
        ),
        Language.HINGLISH: (
            "Order {awb} online payment par ho chuka hai ji, payment link courier ki taraf se aata "
            "hai. Delivery ke liye koi khaas din aur time chahiye toh yahin bata dein."
        ),
        Language.HI: (
            "ऑर्डर {awb} ऑनलाइन भुगतान पर हो चुका है जी, भुगतान लिंक कूरियर की ओर से आता है। डिलीवरी "
            "के लिए कोई खास दिन और समय चाहिए तो यहीं बता दें।"
        ),
        Language.TA: (
            "ஆர்டர் {awb} ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டுள்ளது, கட்டண இணைப்பை கூரியர் அமைப்பு "
            "அனுப்பும். டெலிவரிக்கு குறிப்பிட்ட நாள், நேரம் வேண்டுமென்றால் இங்கேயே சொல்லுங்கள்."
        ),
    },
    "standing_rto": {
        Language.EN: (
            "The return for order {awb} is recorded. If you'd rather keep the order, just tell me "
            "here and I'll pass it to our team."
        ),
        Language.HINGLISH: (
            "Order {awb} ka return register ho chuka hai ji. Agar aap order rakhna chahte hain toh "
            "yahin bata dein, main humari team ko bhej doonga."
        ),
        Language.HI: (
            "ऑर्डर {awb} का रिटर्न दर्ज हो चुका है जी। अगर आप ऑर्डर रखना चाहते हैं तो यहीं बता दें, मैं "
            "हमारी टीम को भेज दूँगा।"
        ),
        Language.TA: (
            "ஆர்டர் {awb} திருப்பி அனுப்புதல் பதிவாகியுள்ளது. ஆர்டரை வைத்துக்கொள்ள விரும்பினால் இங்கேயே "
            "சொல்லுங்கள், எங்கள் குழுவிடம் தெரிவிக்கிறேன்."
        ),
    },
    "followup_ack": {
        Language.EN: "Thank you! If you need anything else for this order, just message me here.",
        Language.HINGLISH: "Shukriya ji! Is order ke liye kuch aur chahiye ho toh yahin message kar dein.",
        Language.HI: "धन्यवाद जी! इस ऑर्डर के लिए कुछ और चाहिए हो तो यहीं संदेश भेज दें।",
        Language.TA: "நன்றி! இந்த ஆர்டருக்கு வேறு ஏதாவது வேண்டுமென்றால் இங்கேயே செய்தி அனுப்புங்கள்.",
    },
    "followup_unchanged": {
        Language.EN: "No problem, I haven't changed anything.",
        Language.HINGLISH: "Koi baat nahi ji, maine kuch nahi badla hai.",
        Language.HI: "कोई बात नहीं जी, मैंने कुछ नहीं बदला है।",
        Language.TA: "பரவாயில்லை, நான் எதையும் மாற்றவில்லை.",
    },
    # Said before the re-attempt question when the same message also asked for a new address.
    "address_after_this": {
        Language.EN: "Sure, I'll take your new address right after this.",
        Language.HINGLISH: "Ji zaroor, aapka naya address main iske turant baad le lunga.",
        Language.HI: "जी ज़रूर, आपका नया पता मैं इसके तुरंत बाद ले लूँगा।",
        Language.TA: "கண்டிப்பாக, உங்கள் புதிய முகவரியை இதற்குப் பிறகு கேட்கிறேன்.",
    },
    "return_change_handoff": {
        Language.EN: (
            "Order {awb} is already being returned, so I can't change it from here. I've passed "
            "your message to {contact_label}, and they'll check what is still possible."
        ),
        Language.HINGLISH: (
            "Order {awb} ka return shuru ho chuka hai, isliye main yahan se badlaav nahi kar "
            "sakta ji. Maine aapka message {contact_label} ko bhej diya hai, woh dekh kar batayenge "
            "ki ab kya ho sakta hai."
        ),
        Language.HI: (
            "ऑर्डर {awb} का रिटर्न शुरू हो चुका है, इसलिए मैं यहाँ से बदलाव नहीं कर सकता जी। मैंने आपका "
            "संदेश {contact_label} को भेज दिया है, वे देखकर बताएंगे कि अब क्या हो सकता है।"
        ),
        Language.TA: (
            "ஆர்டர் {awb} ஏற்கனவே திருப்பி அனுப்பப்படுகிறது, அதனால் இங்கிருந்து மாற்ற முடியாது. உங்கள் "
            "செய்தியை {contact_label} வசம் ஒப்படைத்துள்ளேன். இனி என்ன செய்ய முடியும் என்று அவர்கள் பார்ப்பார்கள்."
        ),
    },
    "write_pending_reconcile": {
        Language.EN: (
            "We've sent your request for order {awb}, and our operations team is double-checking "
            "the courier system right now so nothing gets missed. We'll update you shortly."
        ),
        Language.HINGLISH: (
            "Humne aapki request order {awb} ke liye bhej di hai, aur humari ops team courier "
            "system se verify kar rahi hai taaki koi dikkat na rahe. Jald update karenge ji."
        ),
        Language.HI: (
            "हमने आपके ऑर्डर {awb} का अनुरोध भेज दिया है और हमारी ऑप्स टीम कूरियर सिस्टम से "
            "पुष्टि कर रही है ताकि कोई दिक्कत न हो। हम जल्द अपडेट देंगे।"
        ),
        Language.TA: (
            "உங்கள் ஆர்டர் {awb} கோரிக்கை அனுப்பப்பட்டது. எங்கள் செயல்பாட்டுக் குழு கூரியர் "
            "அமைப்பில் உறுதிப்படுத்தி வருகிறது. விரைவில் உங்களுக்குத் தெரிவிப்போம்."
        ),
    },
    "address_clarify": {
        Language.EN: (
            "Happy to update that! Just share your house or flat number with street name, "
            "a nearby landmark, and the 6-digit pincode."
        ),
        Language.HINGLISH: (
            "Bilkul update kar dete hain ji! Bas apna house/flat number aur street, paas ka "
            "landmark aur 6-digit pincode bhej dein."
        ),
        Language.HI: (
            "बिल्कुल अपडेट कर देते हैं जी! कृपया अपना मकान/फ्लैट नंबर और गली, नज़दीकी "
            "लैंडमार्क और 6 अंकों का पिनकोड साझा करें।"
        ),
        Language.TA: (
            "கண்டிப்பாகப் புதுப்பிக்கிறோம்! தயவுசெய்து உங்கள் வீடு/பிளாட் எண் மற்றும் தெரு, "
            "அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க பின்கோடைப் பகிரவும்."
        ),
    },
    "address_ops_handoff": {
        Language.EN: (
            "I want to make sure we don't miss any part of your address, so I've passed order {awb} "
            "to our support team to confirm it with you directly ({contact_label})."
        ),
        Language.HINGLISH: (
            "Address mein koi galti na ho, isliye maine order {awb} ko humari support team ko "
            "bhej diya hai — woh aapse directly confirm kar lenge ({contact_label})."
        ),
        Language.HI: (
            "पते में कोई गलती न रहे, इसलिए मैंने ऑर्डर {awb} को हमारी सपोर्ट टीम को भेज दिया "
            "है — वे आपसे सीधे संपर्क करके पक्का कर लेंगे ({contact_label})।"
        ),
        Language.TA: (
            "உங்கள் முகவரியில் எந்தத் தவறும் ஏற்படாமல் இருக்க, ஆர்டர் {awb} ஐ எங்கள் ஆதரவுக் "
            "குழுவிடம் கொடுத்துள்ளேன் — அவர்கள் உங்களுடன் நேரடியாக உறுதிப்படுத்துவார்கள் ({contact_label})."
        ),
    },
    "redirect": {
        Language.EN: (
            "I'd love to help, though I can only assist with your delivery ({awb}) here. "
            "Would you like to pick a delivery slot, update the address, pay online, or return it?"
        ),
        Language.HINGLISH: (
            "Main yahan sirf aapki delivery ({awb}) mein help kar sakta hoon ji. Bata dein kya "
            "aap nayi date, address update, online payment ya return chahte hain?"
        ),
        Language.HI: (
            "मैं यहाँ केवल आपकी डिलीवरी ({awb}) से जुड़ी मदद कर सकता हूँ जी। कृपया बताएं क्या "
            "आप नई तारीख, पता अपडेट, ऑनलाइन भुगतान या रिटर्न चाहते हैं?"
        ),
        Language.TA: (
            "இங்கே உங்கள் டெலிவரி ({awb}) தொடர்பாக மட்டுமே உதவ முடியும். புதிய நேரம், முகவரி "
            "மாற்றம், ஆன்லைன் கட்டணம் அல்லது திருப்பி அனுப்புதலில் எதை விரும்புகிறீர்கள்?"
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
