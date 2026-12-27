import { useEffect, useRef, useState } from "react";
import { Mic, MicOff, Phone, PhoneOff } from "lucide-react";
import { ApiError, requestCallPass } from "../lib/api";
import { useVoiceCall } from "../lib/useVoiceCall";

interface CallText {
  calling: string;
  notice: string;
  answer: string;
  decline: string;
  rejoin: string;
  connecting: string;
  onCall: string;
  mute: string;
  unmute: string;
  hangUp: string;
  noMic: string;
  failed: string;
}

const CALL_TEXT: Record<string, CallText> = {
  en: {
    calling: "is calling about your delivery",
    notice:
      "You will talk to an AI assistant. Google's AI processes the audio of this call. Please don't say your address or phone number; type them in this chat instead.",
    answer: "Answer",
    decline: "Decline",
    rejoin: "Join call",
    connecting: "Connecting…",
    onCall: "On call",
    mute: "Mute",
    unmute: "Unmute",
    hangUp: "Hang up",
    noMic: "Your microphone is off, so we can't hear you. Allow it in the browser, or hang up and reply in the chat.",
    failed: "The call couldn't connect. Please reply in the chat.",
  },
  hinglish: {
    calling: "aapki delivery ke baare mein call kar raha hai",
    notice:
      "Aap ek AI assistant se baat karenge. Is call ki awaaz Google ka AI process karta hai. Apna address ya phone number mat boliye, chat mein likhiye.",
    answer: "Uthaiye",
    decline: "Abhi nahi",
    rejoin: "Call join karein",
    connecting: "Connect ho raha hai…",
    onCall: "Call chal rahi hai",
    mute: "Mute",
    unmute: "Unmute",
    hangUp: "Call kaatein",
    noMic: "Aapka mic band hai, isliye awaaz nahi aa rahi. Browser mein mic allow kijiye, ya call kaat kar chat mein likhiye.",
    failed: "Call connect nahi hui. Kripya chat mein reply kijiye.",
  },
  hi: {
    calling: "आपकी डिलीवरी के बारे में कॉल कर रहा है",
    notice:
      "आप एक एआई असिस्टेंट से बात करेंगे। इस कॉल की आवाज़ गूगल का एआई प्रोसेस करता है। अपना पता या फ़ोन नंबर मत बोलिए, चैट में लिखिए।",
    answer: "उठाइए",
    decline: "अभी नहीं",
    rejoin: "कॉल में जुड़ें",
    connecting: "कनेक्ट हो रहा है…",
    onCall: "कॉल चल रही है",
    mute: "म्यूट",
    unmute: "अनम्यूट",
    hangUp: "कॉल काटें",
    noMic: "आपका माइक बंद है, इसलिए आवाज़ नहीं आ रही। ब्राउज़र में माइक की अनुमति दें, या कॉल काटकर चैट में लिखें।",
    failed: "कॉल कनेक्ट नहीं हुई। कृपया चैट में जवाब दें।",
  },
  ta: {
    calling: "உங்கள் டெலிவரி பற்றி அழைக்கிறது",
    notice:
      "நீங்கள் ஒரு AI உதவியாளருடன் பேசுவீர்கள். இந்த அழைப்பின் குரலை Google AI செயலாக்குகிறது. உங்கள் முகவரி அல்லது ஃபோன் எண்ணைச் சொல்ல வேண்டாம்; இந்த சாட்டில் எழுதுங்கள்.",
    answer: "எடுக்கவும்",
    decline: "இப்போது வேண்டாம்",
    rejoin: "அழைப்பில் சேரவும்",
    connecting: "இணைக்கிறது…",
    onCall: "அழைப்பில்",
    mute: "மியூட்",
    unmute: "அன்மியூட்",
    hangUp: "துண்டிக்கவும்",
    noMic: "உங்கள் மைக் அணைந்துள்ளது, அதனால் குரல் கேட்கவில்லை. பிரவுசரில் மைக்கை அனுமதிக்கவும், அல்லது சாட்டில் பதிலளிக்கவும்.",
    failed: "அழைப்பு இணையவில்லை. சாட்டில் பதிலளிக்கவும்.",
  },
};

interface CustomerCallProps {
  conversationId: string;
  brandName: string;
  language: string;
  waiting: boolean;
  onEnded: () => void;
}

/** The incoming-call card on the customer's chat page, and the call itself. */
export function CustomerCall({
  conversationId,
  brandName,
  language,
  waiting,
  onEnded,
}: CustomerCallProps) {
  const [phase, setPhase] = useState<"idle" | "joining" | "on" | "done">("idle");
  const [failure, setFailure] = useState<string | null>(null);
  const call = useVoiceCall(conversationId, phase === "on");
  const text = CALL_TEXT[language] ?? CALL_TEXT.en;

  const onEndedRef = useRef(onEnded);
  useEffect(() => {
    onEndedRef.current = onEnded;
  }, [onEnded]);

  // The hook starts at "idle" and keeps its last status, so only a call that began can end.
  const beganRef = useRef(false);
  useEffect(() => {
    if (phase !== "on") {
      beganRef.current = false;
      return;
    }
    if (call.status === "connecting" || call.status === "connected") {
      beganRef.current = true;
    } else if (beganRef.current && (call.status === "ended" || call.status === "error")) {
      if (call.status === "error") setFailure(text.failed);
      setPhase("done");
      onEndedRef.current();
    }
  }, [phase, call.status, text.failed]);

  const answer = async () => {
    setPhase("joining");
    try {
      await requestCallPass(conversationId);
      setPhase("on");
    } catch (err) {
      // 409: the call was withdrawn, for example because support took over.
      if (!(err instanceof ApiError && err.status === 409)) setFailure(text.failed);
      setPhase("done");
      onEndedRef.current();
    }
  };

  if (phase === "done" || (phase === "idle" && !waiting)) {
    if (!failure && !waiting) return null;
    // Declined or dropped: don't ring again, but leave a way back in.
    return (
      <div className="flex items-center justify-between gap-3 border-b border-[#C3E6DC] bg-[#F0FAF7] px-4 py-2 text-[13px] text-[#475569]">
        <span role="status">{failure ?? `${brandName} ${text.calling}`}</span>
        {waiting && (
          <button
            type="button"
            onClick={() => {
              setFailure(null);
              void answer();
            }}
            className="inline-flex h-10 shrink-0 items-center gap-1.5 rounded-full bg-[#0F6E6E] px-3 font-medium text-white hover:bg-[#0B5656]"
          >
            <Phone className="size-3.5" />
            {text.rejoin}
          </button>
        )}
      </div>
    );
  }

  if (phase !== "on") {
    return (
      <section
        role="alertdialog"
        aria-label={`${brandName} ${text.calling}`}
        aria-describedby="call-notice"
        className="border-b border-[#C3E6DC] bg-[#F0FAF7] px-4 py-3.5"
      >
        <p className="flex items-center gap-2 text-sm font-semibold text-[#14181F]">
          <Phone className="size-4 shrink-0 text-[#0F6E6E] motion-safe:animate-pulse" />
          <span>
            {brandName} {text.calling}
          </span>
        </p>
        <p id="call-notice" className="mt-1.5 text-[13px] leading-relaxed text-[#475569]">
          {text.notice}
        </p>
        <div className="mt-3 flex gap-2">
          <button
            type="button"
            disabled={phase === "joining"}
            onClick={() => void answer()}
            className="inline-flex h-11 flex-1 items-center justify-center gap-2 rounded-full bg-[#0F6E6E] px-4 text-sm font-medium text-white hover:bg-[#0B5656] disabled:opacity-60"
          >
            <Phone className="size-4" />
            {phase === "joining" ? text.connecting : text.answer}
          </button>
          <button
            type="button"
            disabled={phase === "joining"}
            onClick={() => setPhase("done")}
            className="inline-flex h-11 flex-1 items-center justify-center gap-2 rounded-full border border-[#DDE3E1] bg-white px-4 text-sm font-medium text-[#334155] hover:bg-[#F8FAFC] disabled:opacity-60"
          >
            {text.decline}
          </button>
        </div>
      </section>
    );
  }

  const connected = call.status === "connected" || call.status === "interrupted";
  const lastLine = call.transcripts[call.transcripts.length - 1];
  return (
    <section
      aria-label={text.onCall}
      className="border-b border-[#C3E6DC] bg-[#F0FAF7] px-4 py-3.5"
    >
      <div className="flex items-center justify-between gap-3">
        <p role="status" className="text-sm font-semibold text-[#0F6E6E]">
          {connected ? text.onCall : text.connecting}
        </p>
        <div className="flex gap-2">
          <button
            type="button"
            disabled={!call.micActive}
            onClick={() => call.setMicMuted((muted) => !muted)}
            className="inline-flex h-11 items-center gap-1.5 rounded-full border border-[#DDE3E1] bg-white px-3 text-xs font-medium text-[#334155] disabled:opacity-50"
          >
            {call.micMuted ? <MicOff className="size-4" /> : <Mic className="size-4" />}
            {call.micMuted ? text.unmute : text.mute}
          </button>
          <button
            type="button"
            onClick={call.hangup}
            className="inline-flex h-11 items-center gap-1.5 rounded-full bg-[#B91C1C] px-3 text-xs font-medium text-white hover:bg-[#991B1B]"
          >
            <PhoneOff className="size-4" />
            {text.hangUp}
          </button>
        </div>
      </div>
      {call.micWarning && <p className="mt-2 text-xs text-[#7A4B00]">{text.noMic}</p>}
      {lastLine && (
        <p className="mt-2 max-h-24 overflow-y-auto text-sm leading-relaxed text-[#14181F]">
          {lastLine.text}
        </p>
      )}
    </section>
  );
}
