import { istReattemptDates } from "./dates";
import type { CustomerChatState } from "./types";

interface CustomerText {
  /** Page language, for screen readers and fonts. */
  lang: string;
  dateLocale: string;
  order: string;
  today: string;
  yesterday: string;
  about: (brand: string) => string;
  continueOn: (app: string) => string;
  reasons: Record<string, string>;
  status: {
    reply: string;
    confirm: string;
    calling: string;
    support: string;
    done: string;
    returned: string;
    stopped: string;
    closed: string;
  };
  support: string;
  supportJoined: string;
  typing: string;
  write: string;
  writeAddress: string;
  writeChange: string;
  send: string;
  notSent: string;
  noReply: string;
  loadFailed: string;
  retry: string;
  optedOut: string;
  closed: string;
  stop: string;
  stopAsk: string;
  stopConfirm: string;
  stopCancel: string;
  yes: string;
  no: string;
  tomorrow: string;
  /** Sunday first, as in Date.getDay(). Couriers don't work on Sundays. */
  weekdays: string[];
  morning: string;
  evening: string;
  payOnline: string;
  tryAgain: string;
  returnOrder: string;
}

const CUSTOMER_TEXT: Record<string, CustomerText> = {
  en: {
    lang: "en-IN",
    dateLocale: "en-IN",
    order: "Order",
    today: "Today",
    yesterday: "Yesterday",
    about: (brand) => `You're chatting with an AI assistant about your ${brand} delivery.`,
    continueOn: (app) => `Continue on ${app}`,
    reasons: {
      CUSTOMER_NOT_REACHABLE: "We couldn't reach you",
      ADDRESS_ISSUE: "We couldn't find the address",
      FUTURE_DELIVERY_REQUESTED: "You asked for another day",
      CUSTOMER_REFUSED: "Declined at the door",
      COD_NOT_READY: "Cash wasn't ready",
    },
    status: {
      reply: "Waiting for your reply",
      confirm: "Waiting for your yes",
      calling: "We're calling you",
      support: "With our support team",
      done: "All set",
      returned: "Return booked",
      stopped: "Messages stopped",
      closed: "Chat closed",
    },
    support: "Support team",
    supportJoined: "A person from our support team is on this chat. They will reply here.",
    typing: "Typing a reply",
    write: "Write a message",
    writeAddress: "House number, street, landmark, pincode",
    writeChange: "Need a change? Write here",
    send: "Send message",
    notSent: "Your message wasn't sent. Check your connection and send it again.",
    noReply: "Your message arrived, but we couldn't reply just now. Try again in a minute.",
    loadFailed: "We couldn't open this chat. Check the link or your connection.",
    retry: "Try again",
    optedOut: "You have stopped messages from us. We won't write to you again.",
    closed: "This chat is closed. Nothing more is needed from you.",
    stop: "Stop messages",
    stopAsk: "Stop all delivery messages from us? You can't turn them back on here.",
    stopConfirm: "Yes, stop messages",
    stopCancel: "Keep messages",
    yes: "Yes",
    no: "No",
    tomorrow: "Tomorrow",
    weekdays: ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
    morning: "morning",
    evening: "evening",
    payOnline: "Send a payment link",
    tryAgain: "Deliver it again",
    returnOrder: "Return the order",
  },
  hinglish: {
    lang: "hi-Latn",
    dateLocale: "en-IN",
    order: "Order",
    today: "Aaj",
    yesterday: "Kal",
    about: (brand) => `Aap apni ${brand} delivery ke baare mein ek AI assistant se chat kar rahe hain.`,
    continueOn: (app) => `${app} par baat karein`,
    reasons: {
      CUSTOMER_NOT_REACHABLE: "Aapse baat nahi ho paayi",
      ADDRESS_ISSUE: "Address nahi mila",
      FUTURE_DELIVERY_REQUESTED: "Aapne doosra din maanga",
      CUSTOMER_REFUSED: "Delivery mana ki gayi",
      COD_NOT_READY: "Cash ready nahi tha",
    },
    status: {
      reply: "Aapke jawab ka intezaar",
      confirm: "Aapki haan ka intezaar",
      calling: "Aapko call kar rahe hain",
      support: "Support team ke paas",
      done: "Ho gaya",
      returned: "Return book ho gaya",
      stopped: "Messages band hain",
      closed: "Chat band hai",
    },
    support: "Support team",
    supportJoined: "Hamari support team is chat mein hai. Woh yahin jawab denge.",
    typing: "Jawab likh rahe hain",
    write: "Message likhiye",
    writeAddress: "Ghar number, gali, landmark, pincode",
    writeChange: "Kuch badalna hai? Yahan likhiye",
    send: "Message bhejein",
    notSent: "Aapka message nahi gaya. Internet check karke dobara bhejiye.",
    noReply: "Message mil gaya, par abhi jawab nahi de paaye. Ek minute baad dobara likhiye.",
    loadFailed: "Yeh chat nahi khuli. Link ya internet check kijiye.",
    retry: "Dobara koshish karein",
    optedOut: "Aapne hamare messages band kar diye hain. Ab hum aapko message nahi karenge.",
    closed: "Yeh chat band ho gayi hai. Aapko kuch aur karne ki zaroorat nahi hai.",
    stop: "Messages band karein",
    stopAsk: "Delivery ke saare messages band kar dein? Yahan se dobara chalu nahi honge.",
    stopConfirm: "Haan, band karein",
    stopCancel: "Chalu rakhein",
    yes: "Haan",
    no: "Nahi",
    tomorrow: "Kal",
    weekdays: ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
    morning: "subah",
    evening: "shaam",
    payOnline: "Payment link bhej do",
    tryAgain: "Dobara bhej do",
    returnOrder: "Order return kar do",
  },
  hi: {
    lang: "hi-IN",
    dateLocale: "hi-IN",
    order: "ऑर्डर",
    today: "आज",
    yesterday: "कल",
    about: (brand) => `आप अपनी ${brand} डिलीवरी के बारे में एक एआई असिस्टेंट से चैट कर रहे हैं।`,
    continueOn: (app) => `${app} पर बात करें`,
    reasons: {
      CUSTOMER_NOT_REACHABLE: "आपसे संपर्क नहीं हो सका",
      ADDRESS_ISSUE: "पता नहीं मिला",
      FUTURE_DELIVERY_REQUESTED: "आपने दूसरा दिन माँगा",
      CUSTOMER_REFUSED: "डिलीवरी मना की गई",
      COD_NOT_READY: "नकद तैयार नहीं था",
    },
    status: {
      reply: "आपके जवाब का इंतज़ार",
      confirm: "आपकी हाँ का इंतज़ार",
      calling: "आपको कॉल कर रहे हैं",
      support: "सपोर्ट टीम के पास",
      done: "हो गया",
      returned: "रिटर्न बुक हो गया",
      stopped: "संदेश बंद हैं",
      closed: "चैट बंद है",
    },
    support: "सपोर्ट टीम",
    supportJoined: "हमारी सपोर्ट टीम इस चैट में है। वे यहीं जवाब देंगे।",
    typing: "जवाब लिख रहे हैं",
    write: "संदेश लिखें",
    writeAddress: "मकान नंबर, गली, लैंडमार्क, पिनकोड",
    writeChange: "कुछ बदलना है? यहाँ लिखें",
    send: "संदेश भेजें",
    notSent: "आपका संदेश नहीं गया। इंटरनेट जाँचकर दोबारा भेजें।",
    noReply: "संदेश मिल गया, पर अभी जवाब नहीं दे पाए। एक मिनट बाद दोबारा लिखें।",
    loadFailed: "यह चैट नहीं खुली। लिंक या इंटरनेट जाँचें।",
    retry: "दोबारा कोशिश करें",
    optedOut: "आपने हमारे संदेश बंद कर दिए हैं। अब हम आपको संदेश नहीं भेजेंगे।",
    closed: "यह चैट बंद हो गई है। आपको कुछ और करने की ज़रूरत नहीं है।",
    stop: "संदेश बंद करें",
    stopAsk: "डिलीवरी के सभी संदेश बंद कर दें? यहाँ से दोबारा चालू नहीं होंगे।",
    stopConfirm: "हाँ, बंद करें",
    stopCancel: "चालू रखें",
    yes: "हाँ",
    no: "नहीं",
    tomorrow: "कल",
    weekdays: ["रविवार", "सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार"],
    morning: "सुबह",
    evening: "शाम",
    payOnline: "पेमेंट लिंक भेज दें",
    tryAgain: "दोबारा भेज दें",
    returnOrder: "ऑर्डर वापस कर दें",
  },
  ta: {
    lang: "ta-IN",
    dateLocale: "ta-IN",
    order: "ஆர்டர்",
    today: "இன்று",
    yesterday: "நேற்று",
    about: (brand) => `உங்கள் ${brand} டெலிவரி பற்றி ஒரு AI உதவியாளருடன் சாட் செய்கிறீர்கள்.`,
    continueOn: (app) => `${app}-இல் தொடரவும்`,
    reasons: {
      CUSTOMER_NOT_REACHABLE: "உங்களைத் தொடர்பு கொள்ள முடியவில்லை",
      ADDRESS_ISSUE: "முகவரி கிடைக்கவில்லை",
      FUTURE_DELIVERY_REQUESTED: "வேறு நாள் கேட்டீர்கள்",
      CUSTOMER_REFUSED: "டெலிவரி மறுக்கப்பட்டது",
      COD_NOT_READY: "பணம் தயாராக இல்லை",
    },
    status: {
      reply: "உங்கள் பதிலுக்காக",
      confirm: "உங்கள் சம்மதத்திற்காக",
      calling: "உங்களை அழைக்கிறோம்",
      support: "உதவிக் குழுவிடம்",
      done: "முடிந்தது",
      returned: "ரிட்டர்ன் பதிவானது",
      stopped: "செய்திகள் நிறுத்தப்பட்டன",
      closed: "சாட் முடிந்தது",
    },
    support: "உதவிக் குழு",
    supportJoined: "எங்கள் உதவிக் குழு இந்த சாட்டில் உள்ளது. அவர்கள் இங்கேயே பதிலளிப்பார்கள்.",
    typing: "பதில் எழுதுகிறோம்",
    write: "செய்தி எழுதுங்கள்",
    writeAddress: "வீட்டு எண், தெரு, பின்கோடு",
    writeChange: "மாற்ற வேண்டுமா? இங்கே எழுதுங்கள்",
    send: "செய்தியை அனுப்பு",
    notSent: "உங்கள் செய்தி செல்லவில்லை. இணையத்தைச் சரிபார்த்து மீண்டும் அனுப்பவும்.",
    noReply: "செய்தி கிடைத்தது, ஆனால் இப்போது பதிலளிக்க முடியவில்லை. ஒரு நிமிடம் கழித்து மீண்டும் எழுதவும்.",
    loadFailed: "இந்த சாட்டைத் திறக்க முடியவில்லை. இணைப்பைச் சரிபார்க்கவும்.",
    retry: "மீண்டும் முயலவும்",
    optedOut: "எங்கள் செய்திகளை நிறுத்திவிட்டீர்கள். இனி உங்களுக்குச் செய்தி அனுப்ப மாட்டோம்.",
    closed: "இந்த சாட் முடிந்தது. நீங்கள் வேறு எதுவும் செய்ய வேண்டியதில்லை.",
    stop: "செய்திகளை நிறுத்து",
    stopAsk: "எல்லா டெலிவரி செய்திகளையும் நிறுத்தவா? இங்கிருந்து மீண்டும் தொடங்க முடியாது.",
    stopConfirm: "ஆம், நிறுத்து",
    stopCancel: "தொடரட்டும்",
    yes: "ஆம்",
    no: "இல்லை",
    tomorrow: "நாளை",
    weekdays: ["ஞாயிறு", "திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி"],
    morning: "காலை",
    evening: "மாலை",
    payOnline: "கட்டண இணைப்பை அனுப்பவும்",
    tryAgain: "மீண்டும் டெலிவரி செய்யவும்",
    returnOrder: "ஆர்டரைத் திருப்பி அனுப்பவும்",
  },
};

export function customerText(language: string | undefined): CustomerText {
  return CUSTOMER_TEXT[language ?? "en"] ?? CUSTOMER_TEXT.en;
}

/** Agent messages carry dates as 2026-12-28; show them the way a person writes them. */
export function readableDates(message: string, text: CustomerText): string {
  return message.replace(/\b\d{4}-\d{2}-\d{2}\b/g, (iso) => {
    const day = new Date(`${iso}T00:00:00Z`);
    if (Number.isNaN(day.getTime())) return iso;
    return day.toLocaleDateString(text.dateLocale, {
      weekday: "long",
      day: "numeric",
      month: "long",
      timeZone: "UTC",
    });
  });
}

/** The next two delivery days, morning and evening, in the customer's words. */
function daySuggestions(text: CustomerText): string[] {
  return istReattemptDates()
    .filter((date) => date.offset > 0)
    .slice(0, 2)
    .flatMap((date) => {
      const day = date.offset === 1 ? text.tomorrow : text.weekdays[date.weekday];
      return [`${day} ${text.morning}`, `${day} ${text.evening}`];
    });
}

/** One-tap answers that fit what was asked. Each is in the chat's own language, so it can't switch it. */
export function suggestedReplies(language: string, reasonCode: string): string[] {
  const text = customerText(language);
  switch (reasonCode) {
    case "ADDRESS_ISSUE":
      return []; // Only the customer knows the address.
    case "CUSTOMER_REFUSED":
      return [text.tryAgain, text.returnOrder];
    case "COD_NOT_READY":
      return [text.payOnline, ...daySuggestions(text)];
    default:
      return daySuggestions(text);
  }
}

export interface CustomerProgress {
  label: string;
  /** How many of the three parts are done: missed, chosen, confirmed. */
  step: 1 | 2 | 3;
}

export function customerProgress(
  chat: Pick<CustomerChatState, "state" | "opted_out" | "call_waiting">,
  text: CustomerText,
): CustomerProgress | null {
  const { state } = chat;
  if (chat.opted_out || state === "OPTED_OUT" || state === "CLOSED_POLITE") return null;
  if (chat.call_waiting) return { label: text.status.calling, step: 1 };
  switch (state) {
    case "AWAITING_CONFIRMATION":
      return { label: text.status.confirm, step: 2 };
    case "HUMAN_TAKEOVER":
      return { label: text.status.support, step: 2 };
    case "RESOLVED":
      return { label: text.status.done, step: 3 };
    case "RTO_CONFIRMED":
      return { label: text.status.returned, step: 3 };
    default:
      return { label: text.status.reply, step: 1 };
  }
}
