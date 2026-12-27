import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft,
  BadgeCheck,
  CheckCheck,
  MessageSquarePlus,
  Search,
  Send,
  ShieldOff,
} from "lucide-react";
import { BrandMark } from "../components/BrandMark";
import { CustomerCall } from "../components/CustomerCall";
import { LoginGate } from "../components/LoginGate";
import {
  ApiError,
  UnauthorizedError,
  getCustomerChat,
  listConversations,
  postCustomerMessage,
  spawnSandboxConversation,
} from "../lib/api";
import {
  LANGUAGE_LABELS,
  REASON_CODES,
  REASON_LABELS,
  formatLabel,
  formatTimeOnly,
  isTerminalOrOptedOut,
} from "../lib/format";
import type { CustomerChatState } from "../lib/types";

const QUICK_REPLIES = [
  "Deliver tomorrow morning",
  "Kal shaam ko bhej do",
  "Yes, confirm",
  "Send UPI payment link",
  "Cancel order / RTO",
  "STOP",
];

const DEMO_BRANDS = [
  "The Souled Store",
  "boAt",
  "Bombay Shaving Co",
  "Lenskart Lite",
  "Sugar Cosmetics",
  "Snitch",
  "Wakefit",
  "Bewakoof",
  "Plum",
  "Mamaearth",
];

interface ScenarioPreset {
  label: string;
  brandName: string;
  reasonCode: string;
  language: string;
  city: string;
  pincode: string;
  codAmount: string;
}

const SCENARIO_PRESETS: ScenarioPreset[] = [
  {
    label: "Unreachable · Hinglish",
    brandName: "boAt",
    reasonCode: "CUSTOMER_NOT_REACHABLE",
    language: "hinglish",
    city: "Gurugram",
    pincode: "122001",
    codAmount: "1499.00",
  },
  {
    label: "Wrong address · Tamil",
    brandName: "Wakefit",
    reasonCode: "ADDRESS_ISSUE",
    language: "ta",
    city: "Chennai",
    pincode: "600001",
    codAmount: "2199.00",
  },
  {
    label: "Cash not ready · English",
    brandName: "The Souled Store",
    reasonCode: "COD_NOT_READY",
    language: "en",
    city: "Bengaluru",
    pincode: "560001",
    codAmount: "999.00",
  },
  {
    label: "Future slot · Hindi",
    brandName: "Mamaearth",
    reasonCode: "FUTURE_DELIVERY_REQUESTED",
    language: "hi",
    city: "Jaipur",
    pincode: "302001",
    codAmount: "749.00",
  },
];

const CUSTOMER_STATE_LABELS: Record<string, string> = {
  OPEN: "Starting",
  AWAITING_REPLY: "Active chat",
  AWAITING_CONFIRMATION: "Confirming details",
  REMINDER_SENT: "Follow-up sent",
  VOICE_ESCALATED: "Calling you",
  HUMAN_TAKEOVER: "Support agent joined",
  RESOLVED: "Confirmed",
  RTO_CONFIRMED: "Return scheduled",
  OPTED_OUT: "Opted out",
  CLOSED_POLITE: "Closed",
};

const INPUT_CLASS =
  "h-10 w-full rounded-lg border border-[#E2E8F0] bg-white px-3 text-sm text-[#14181F] placeholder:text-[#7C8798] transition-colors focus:border-[#0F6E6E] focus:outline-none";

const CHAT_REFRESH_MS = 5000;

const LABEL_CLASS = "mb-1.5 block text-xs font-medium text-[#475569]";

export function CustomerChat() {
  const { conversationId } = useParams<{ conversationId?: string }>();
  const navigate = useNavigate();

  // Active customer thread state (unauthenticated UUID-scoped)
  const [chat, setChat] = useState<CustomerChatState | null>(null);
  const [loadingChat, setLoadingChat] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const messagesEndRef = useRef<HTMLDivElement | null>(null);

  // /chat launcher state
  const [brandName, setBrandName] = useState("The Souled Store");
  const [reasonCode, setReasonCode] = useState<string>("CUSTOMER_NOT_REACHABLE");
  const [language, setLanguage] = useState("en");
  const [city, setCity] = useState("Bengaluru");
  const [pincode, setPincode] = useState("560001");
  const [codAmount, setCodAmount] = useState("999.00");
  const [spawning, setSpawning] = useState(false);
  const [spawnError, setSpawnError] = useState<string | null>(null);
  const [spawnAuthNeeded, setSpawnAuthNeeded] = useState(false);
  const [existingUuid, setExistingUuid] = useState("");
  const [lookingUpExisting, setLookingUpExisting] = useState(false);
  const [existingError, setExistingError] = useState<string | null>(null);

  const fetchChat = useCallback(async (id: string) => {
    setLoadingChat(true);
    setChatError(null);
    try {
      const data = await getCustomerChat(id);
      setChat(data);
    } catch (err) {
      if (err instanceof ApiError) {
        setChatError(err.detail);
      } else {
        setChatError("Unable to load customer chat.");
      }
    } finally {
      setLoadingChat(false);
    }
  }, []);

  useEffect(() => {
    if (conversationId) {
      void fetchChat(conversationId);
    } else {
      setChat(null);
      setChatError(null);
    }
  }, [conversationId, fetchChat]);

  // Keep an open page current, so a call rings and support replies appear without a reload.
  const sendCountRef = useRef(0);
  const sendingRef = useRef(false);
  const refreshQuietly = useCallback(async (id: string) => {
    if (sendingRef.current) return;
    const sendsBefore = sendCountRef.current;
    try {
      const data = await getCustomerChat(id);
      // An answer older than a message sent meanwhile would make that message vanish.
      if (sendsBefore !== sendCountRef.current) return;
      setChat((prev) => (prev?.conversation_id === id ? data : prev));
    } catch {
      // The next round tries again.
    }
  }, []);

  useEffect(() => {
    if (!conversationId) return;
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refreshQuietly(conversationId);
    }, CHAT_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [conversationId, refreshQuietly]);

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [chat?.messages.length]);

  const sendMessageText = async (text: string) => {
    if (!conversationId) return;
    const cleaned = text.trim();
    if (!cleaned || sending) return;

    const optimisticMsg = {
      direction: "inbound",
      channel: "whatsapp_web",
      text: cleaned,
      created_at: new Date().toISOString(),
    };

    setChat((prev) =>
      prev ? { ...prev, messages: [...prev.messages, optimisticMsg] } : prev,
    );
    setDraft("");
    setSending(true);
    sendingRef.current = true;
    sendCountRef.current += 1;
    setChatError(null);

    try {
      const res = await postCustomerMessage(conversationId, cleaned);
      const nowIso = new Date().toISOString();
      const agentMsgs = res.messages.map((m) => ({
        direction: "outbound",
        channel: "whatsapp_web",
        text: m.text,
        created_at: nowIso,
      }));
      setChat((prev) =>
        prev
          ? {
              ...prev,
              state: res.state,
              language: res.language,
              opted_out: res.opted_out,
              messages: [...prev.messages, ...agentMsgs],
            }
          : prev,
      );
    } catch (err) {
      setChatError(
        err instanceof ApiError ? err.detail : "Failed to send message.",
      );
      void fetchChat(conversationId);
    } finally {
      setSending(false);
      sendingRef.current = false;
    }
  };

  const handleComposerSubmit = (e: FormEvent) => {
    e.preventDefault();
    void sendMessageText(draft);
  };

  const applyPreset = (preset: ScenarioPreset) => {
    setBrandName(preset.brandName);
    setReasonCode(preset.reasonCode);
    setLanguage(preset.language);
    setCity(preset.city);
    setPincode(preset.pincode);
    setCodAmount(preset.codAmount);
    setSpawnError(null);
  };

  const handleSpawnDemo = async () => {
    setSpawning(true);
    setSpawnError(null);
    try {
      const created = await spawnSandboxConversation({
        brand_name: brandName,
        reason_code: reasonCode,
        language,
        city: city.trim() || undefined,
        pincode: pincode.trim() || undefined,
        cod_amount: codAmount.trim() || undefined,
      });
      setSpawnAuthNeeded(false);
      navigate(`/chat/${created.conversation_id}`);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setSpawnAuthNeeded(true);
      } else if (err instanceof ApiError) {
        setSpawnError(err.detail);
      } else {
        setSpawnError("Failed to start a sandbox NDR chat.");
      }
    } finally {
      setSpawning(false);
    }
  };

  const handleOpenExisting = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = existingUuid.trim();
    if (!cleaned || lookingUpExisting) return;
    setExistingError(null);

    const uuidRegex =
      /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
    const urlMatch = cleaned.match(
      /\/chat\/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})/i,
    );
    if (urlMatch) {
      navigate(`/chat/${urlMatch[1]}`);
      return;
    }
    if (uuidRegex.test(cleaned)) {
      navigate(`/chat/${cleaned}`);
      return;
    }

    // Resolve AWBs via the authenticated Ops API so unauthenticated chat URLs remain unenumerable.
    setLookingUpExisting(true);
    try {
      const res = await listConversations({
        q: cleaned,
        include_eval: true,
        limit: 10,
      });
      const exact = res.items.find(
        (item) => item.awb.toLowerCase() === cleaned.toLowerCase(),
      );
      const match = exact ?? (res.items.length === 1 ? res.items[0] : undefined);
      if (!match) {
        setExistingError(
          `No conversation matched "${cleaned}". Check the AWB or paste the conversation UUID from Operations.`,
        );
        return;
      }
      navigate(`/chat/${match.id}`);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setExistingError(
          "Sign in to Operations to look up by AWB, or paste a full conversation UUID / chat link directly.",
        );
      } else if (err instanceof ApiError) {
        setExistingError(err.detail);
      } else {
        setExistingError("Unable to look up that conversation.");
      }
    } finally {
      setLookingUpExisting(false);
    }
  };

  // Launcher view when no :conversationId is in the URL
  if (!conversationId) {
    return (
      <div className="min-h-dvh bg-[#FAF9F6] text-[#14181F]">
        <header className="border-b border-[#E7E5DF] bg-white/95 backdrop-blur-xs">
          <div className="mx-auto flex h-14 max-w-3xl items-center justify-between px-4 sm:px-6">
            <div className="flex items-center gap-2.5">
              <BrandMark className="size-7" />
              <div className="leading-tight">
                <div className="text-sm font-semibold text-[#14181F]">Dellivery</div>
                <div className="text-xs text-[#5A6577]">Customer chat</div>
              </div>
            </div>

            <Link
              to="/"
              className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#E2E8F0] bg-white px-3 text-xs font-medium text-[#14181F] transition-colors hover:bg-[#F8FAFC]"
            >
              <ArrowLeft className="size-3.5 text-[#5A6577]" />
              <span>Operations</span>
            </Link>
          </div>
        </header>

        <main className="mx-auto max-w-3xl space-y-6 px-4 py-8 sm:px-6">
          <div>
            <h1 className="text-xl font-semibold text-[#14181F] text-balance">
              Try a live delivery recovery chat
            </h1>
            <p className="mt-1.5 text-sm leading-relaxed text-[#5A6577] text-pretty">
              Experience the customer WhatsApp conversation end to end — reschedule
              slots, fix addresses with pincode checks, or switch COD orders to UPI in
              English, Hinglish, Hindi, and Tamil.
            </p>
          </div>

          <form
            onSubmit={(e) => void handleOpenExisting(e)}
            className="rounded-xl border border-[#E7E5DF] bg-white p-5 shadow-2xs"
          >
            <h2 className="text-sm font-semibold text-[#14181F]">
              Jump into an active chat
            </h2>
            <p className="mt-0.5 text-xs text-[#5A6577] text-pretty">
              Paste a customer chat link, conversation UUID, or AWB number to resume
              where the customer left off.
            </p>
            <div className="mt-3 flex flex-col gap-2 sm:flex-row">
              <div className="relative flex-1">
                <Search className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-[#7C8798]" />
                <input
                  type="text"
                  value={existingUuid}
                  onChange={(e) => {
                    setExistingUuid(e.target.value);
                    if (existingError) setExistingError(null);
                  }}
                  placeholder="Paste chat URL, UUID, or AWB (e.g. DLVS11F7E2DF)"
                  className={`${INPUT_CLASS} pl-9`}
                />
              </div>
              <button
                type="submit"
                disabled={!existingUuid.trim() || lookingUpExisting}
                className="inline-flex h-10 shrink-0 items-center justify-center rounded-lg border border-[#E2E8F0] bg-[#F8FAFC] px-4 text-sm font-medium text-[#14181F] transition-colors hover:bg-[#F1F5F9] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {lookingUpExisting ? "Opening…" : "Open chat"}
              </button>
            </div>
            {existingError && (
              <p className="mt-2 text-xs text-[#B91C1C]">{existingError}</p>
            )}
          </form>

          {spawnAuthNeeded ? (
            <LoginGate
              title="Sign in required to create a test delivery"
              subtitle="Spawning a fresh TMS sandbox order requires Ops authentication. Customer chat links (/chat/:id) themselves open without login."
              onCancel={() => setSpawnAuthNeeded(false)}
              onSuccess={() => {
                setSpawnAuthNeeded(false);
                void handleSpawnDemo();
              }}
            />
          ) : (
            <section className="overflow-hidden rounded-xl border border-[#E7E5DF] bg-white shadow-2xs">
              <div className="border-b border-[#EFECE6] px-5 py-4">
                <h2 className="text-sm font-semibold text-[#14181F]">
                  Start a new customer scenario
                </h2>
                <p className="mt-0.5 text-xs text-[#5A6577] text-pretty">
                  Pick a quick preset or customize the failed COD order below. It
                  creates a real NDR in the TMS sandbox and opens the chat right away.
                </p>

                <div className="mt-3 flex flex-wrap gap-1.5">
                  {SCENARIO_PRESETS.map((preset) => {
                    const isSelected =
                      brandName === preset.brandName &&
                      reasonCode === preset.reasonCode &&
                      language === preset.language;
                    return (
                      <button
                        key={preset.label}
                        type="button"
                        onClick={() => applyPreset(preset)}
                        className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                          isSelected
                            ? "border-[#0F6E6E] bg-[#EEF6F6] text-[#0F6E6E]"
                            : "border-[#E2E8F0] bg-[#FAF9F6] text-[#475569] hover:border-[#CBD5E1] hover:bg-white hover:text-[#14181F]"
                        }`}
                      >
                        {preset.label}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="grid grid-cols-1 gap-4 p-5 sm:grid-cols-3">
                <div>
                  <label htmlFor="demo-brand" className={LABEL_CLASS}>
                    Brand
                  </label>
                  <select
                    id="demo-brand"
                    value={brandName}
                    onChange={(e) => setBrandName(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {DEMO_BRANDS.map((b) => (
                      <option key={b} value={b}>
                        {b}
                      </option>
                    ))}
                  </select>
                  <p className="mt-1 text-[11px] text-[#7C8798]">
                    Sandbox assigns brand automatically; polled NDRs use all brands.
                  </p>
                </div>

                <div>
                  <label htmlFor="demo-reason" className={LABEL_CLASS}>
                    Delivery issue
                  </label>
                  <select
                    id="demo-reason"
                    value={reasonCode}
                    onChange={(e) => setReasonCode(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {REASON_CODES.map((rc) => (
                      <option key={rc} value={rc}>
                        {formatLabel(REASON_LABELS, rc)}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="demo-lang" className={LABEL_CLASS}>
                    Customer language
                  </label>
                  <select
                    id="demo-lang"
                    value={language}
                    onChange={(e) => setLanguage(e.target.value)}
                    className={INPUT_CLASS}
                  >
                    {Object.entries(LANGUAGE_LABELS).map(([code, label]) => (
                      <option key={code} value={code}>
                        {label}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label htmlFor="demo-city" className={LABEL_CLASS}>
                    City
                  </label>
                  <input
                    id="demo-city"
                    type="text"
                    value={city}
                    onChange={(e) => setCity(e.target.value)}
                    className={INPUT_CLASS}
                  />
                </div>

                <div>
                  <label htmlFor="demo-pincode" className={LABEL_CLASS}>
                    Pincode
                  </label>
                  <input
                    id="demo-pincode"
                    type="text"
                    value={pincode}
                    onChange={(e) => setPincode(e.target.value)}
                    className={`${INPUT_CLASS} tabular-nums`}
                  />
                </div>

                <div>
                  <label htmlFor="demo-cod" className={LABEL_CLASS}>
                    COD amount (₹)
                  </label>
                  <input
                    id="demo-cod"
                    type="text"
                    value={codAmount}
                    onChange={(e) => setCodAmount(e.target.value)}
                    className={`${INPUT_CLASS} tabular-nums`}
                  />
                </div>
              </div>

              {spawnError && (
                <div className="mx-5 mb-4 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-[#B91C1C]">
                  {spawnError}
                </div>
              )}

              <div className="flex items-center justify-between gap-3 border-t border-[#EFECE6] bg-[#FAF9F6] px-5 py-3.5">
                <span className="text-xs text-[#7C8798]">
                  Uses live Gemini AI and writes outcomes back to the TMS sandbox.
                </span>
                <button
                  type="button"
                  disabled={spawning}
                  onClick={() => void handleSpawnDemo()}
                  className="inline-flex h-10 shrink-0 items-center gap-2 rounded-lg bg-[#0F6E6E] px-4 text-sm font-medium text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-60"
                >
                  <MessageSquarePlus className="size-4" />
                  <span>{spawning ? "Opening chat…" : "Start live chat"}</span>
                </button>
              </div>
            </section>
          )}
        </main>
      </div>
    );
  }

  const brandInitials = (chat?.brand_name || "DL")
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("");
  const inputBlocked = chat ? isTerminalOrOptedOut(chat.state, chat.opted_out) : false;
  const friendlyState = chat ? formatLabel(CUSTOMER_STATE_LABELS, chat.state) : "";
  const reasonLabel = chat ? formatLabel(REASON_LABELS, chat.reason_code) : "";
  const languageLabel = chat ? formatLabel(LANGUAGE_LABELS, chat.language) : "";

  return (
    <div className="flex h-dvh flex-col bg-[#EDEBE4] sm:py-4">
      <div className="mx-auto flex h-full w-full max-w-2xl flex-col overflow-hidden bg-white sm:rounded-2xl sm:border sm:border-[#DDD9CE] sm:shadow-sm">
        {/* Welcoming Brand Chat Header */}
        <header className="flex items-center justify-between gap-3 bg-[#0F6E6E] px-4 py-3 text-white">
          <div className="flex min-w-0 items-center gap-3">
            <Link
              to="/chat"
              aria-label="Back to customer chat launcher"
              title="Back to customer chat launcher"
              className="inline-flex size-8 shrink-0 items-center justify-center rounded-full text-white/85 transition-colors hover:bg-white/15 hover:text-white"
            >
              <ArrowLeft className="size-4" />
            </Link>
            <div className="flex size-10 shrink-0 items-center justify-center rounded-full bg-white/15 text-sm font-semibold text-white">
              {brandInitials || "DL"}
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-1.5">
                <h1 className="truncate text-sm font-semibold">
                  {chat?.brand_name || "Dellivery Support"}
                </h1>
                <BadgeCheck
                  aria-label="Verified delivery support"
                  className="size-4 shrink-0 text-[#99F6E4]"
                />
              </div>
              <p className="truncate text-xs text-white/80">
                {chat
                  ? `Order ${chat.awb} · ${languageLabel}`
                  : loadingChat
                    ? "Connecting to delivery support…"
                    : conversationId}
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            {chat && (
              <span className="rounded-full bg-white/15 px-2.5 py-1 text-xs font-medium text-white">
                {friendlyState}
              </span>
            )}
            <Link
              to="/"
              className="rounded-full border border-white/25 px-2.5 py-1 text-xs font-medium text-white/90 transition-colors hover:bg-white/15 hover:text-white"
            >
              Ops
            </Link>
          </div>
        </header>

        {chat && (
          <CustomerCall
            key={chat.conversation_id}
            conversationId={chat.conversation_id}
            brandName={chat.brand_name}
            language={chat.language}
            waiting={chat.call_waiting}
            onEnded={() => {
              // The call is saved just after it closes.
              window.setTimeout(() => void refreshQuietly(chat.conversation_id), 800);
            }}
          />
        )}

        {/* Chat Stream */}
        <main className="wa-wallpaper flex-1 space-y-3 overflow-y-auto px-4 py-4">
          {chat && (
            <div className="mx-auto max-w-md rounded-xl border border-[#E5E1D8] bg-white/90 px-3.5 py-2 text-center text-xs text-[#5A6577] shadow-2xs">
              <span>
                Delivery help for{" "}
                <strong className="font-medium text-[#14181F]">
                  {chat.brand_name}
                </strong>{" "}
                ({reasonLabel.toLowerCase()}). Reply{" "}
                <strong className="font-medium text-[#14181F]">STOP</strong>{" "}
                anytime to pause updates.
              </span>
            </div>
          )}

          {loadingChat && !chat && (
            <div className="space-y-3 py-2">
              <div className="h-14 w-3/4 max-w-sm rounded-2xl border border-[#E5E1D8] bg-white/90" />
              <div className="ml-auto h-10 w-1/2 max-w-xs rounded-2xl border border-[#CBE7E1] bg-[#DDF3EC]/80" />
            </div>
          )}

          {chatError && (
            <div className="mx-auto max-w-md rounded-xl border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-center text-xs text-[#B91C1C]">
              {chatError}
            </div>
          )}

          {chat?.messages.map((msg, idx) => {
            const isCustomer = msg.direction === "inbound";
            return (
              <div
                key={`${idx}-${msg.created_at}`}
                className={`flex ${isCustomer ? "justify-end" : "justify-start"}`}
              >
                <div
                  className={`relative max-w-[84%] rounded-2xl px-4 py-2.5 text-[14.5px] text-[#14181F] shadow-2xs ${
                    isCustomer
                      ? "rounded-tr-sm border border-[#C3E6DC] bg-[#DDF3EC]"
                      : "rounded-tl-sm border border-[#E7E5DF] bg-white"
                  }`}
                >
                  {msg.channel === "ops" && !isCustomer && (
                    <div className="mb-0.5 text-[11px] font-semibold text-[#0F6E6E]">
                      Support specialist
                    </div>
                  )}
                  <p className="whitespace-pre-wrap leading-relaxed text-pretty">
                    {msg.text}
                  </p>
                  <div className="mt-1 flex items-center justify-end gap-1 text-[11px] text-[#64748B]">
                    <span className="tabular-nums">
                      {formatTimeOnly(msg.created_at)}
                    </span>
                    {isCustomer && (
                      <CheckCheck className="size-3.5 text-[#0F6E6E]" />
                    )}
                  </div>
                </div>
              </div>
            );
          })}

          {sending && (
            <div className="flex justify-start">
              <div className="rounded-2xl rounded-tl-sm border border-[#E7E5DF] bg-white px-4 py-2.5 text-xs text-[#5A6577] shadow-2xs">
                Typing…
              </div>
            </div>
          )}

          <div ref={messagesEndRef} />
        </main>

        {/* Suggested Customer Replies */}
        {chat && !inputBlocked && (
          <div className="flex gap-1.5 overflow-x-auto border-t border-[#EFECE6] bg-[#FAF9F6] px-3.5 py-2.5">
            {QUICK_REPLIES.map((chip) => (
              <button
                key={chip}
                type="button"
                disabled={sending}
                onClick={() => void sendMessageText(chip)}
                className="shrink-0 rounded-full border border-[#DDE3E1] bg-white px-3 py-1 text-xs font-medium text-[#334155] transition-colors hover:border-[#0F6E6E] hover:bg-[#F0FAF7] hover:text-[#0F6E6E] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {chip}
              </button>
            ))}
          </div>
        )}

        {/* Friendly Composer */}
        <footer className="border-t border-[#EFECE6] bg-white px-3.5 pt-2.5 pb-[max(0.625rem,env(safe-area-inset-bottom))]">
          {chat && inputBlocked ? (
            <div className="flex items-center justify-center gap-2 rounded-xl border border-[#E7E5DF] bg-[#FAF9F6] px-3.5 py-2.5 text-xs font-medium text-[#5A6577]">
              {chat.opted_out || chat.state === "OPTED_OUT" ? (
                <>
                  <ShieldOff className="size-4 text-[#B91C1C]" />
                  <span>You have opted out. No further messages will be sent.</span>
                </>
              ) : (
                <span>
                  This chat is complete ({friendlyState}).{" "}
                  <Link
                    to="/chat"
                    className="font-semibold text-[#0F6E6E] hover:underline"
                  >
                    Start another scenario
                  </Link>
                </span>
              )}
            </div>
          ) : (
            <form onSubmit={handleComposerSubmit} className="flex items-center gap-2">
              <input
                type="text"
                value={draft}
                onChange={(e) => setDraft(e.target.value)}
                disabled={sending || !chat}
                placeholder="Write a reply in English, Hinglish, Hindi, or Tamil…"
                className="h-10 flex-1 rounded-full border border-[#DDE3E1] bg-[#FAF9F6] px-4 text-sm text-[#14181F] placeholder:text-[#7C8798] transition-colors focus:border-[#0F6E6E] focus:bg-white focus:outline-none disabled:opacity-60"
              />
              <button
                type="submit"
                disabled={!draft.trim() || sending || !chat}
                aria-label="Send message"
                className="inline-flex size-10 shrink-0 items-center justify-center rounded-full bg-[#0F6E6E] text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-45"
              >
                <Send className="size-4" />
              </button>
            </form>
          )}
        </footer>
      </div>
    </div>
  );
}
