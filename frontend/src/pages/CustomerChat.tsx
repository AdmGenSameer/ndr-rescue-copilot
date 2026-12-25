import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import {
  ArrowLeft,
  CheckCheck,
  MessageSquarePlus,
  Send,
  ShieldOff,
} from "lucide-react";
import { BrandMark } from "../components/BrandMark";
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
  STATE_LABELS,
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

const INPUT_CLASS =
  "h-9 w-full rounded-md border border-[#E5E7EB] bg-white px-3 text-sm text-[#14181F] placeholder:text-[#7C8798] transition-colors focus:border-[#0F6E6E] focus:outline-none";

const LABEL_CLASS = "mb-1.5 block text-xs font-medium text-[#5A6577]";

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
    }
  };

  const handleComposerSubmit = (e: FormEvent) => {
    e.preventDefault();
    void sendMessageText(draft);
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
      <div className="min-h-dvh bg-[#F6F7F8] text-[#14181F]">
        <header className="border-b border-[#E5E7EB] bg-white">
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
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-3 text-xs font-medium text-[#14181F] transition-colors hover:bg-[#F6F7F8]"
            >
              <ArrowLeft className="size-3.5 text-[#5A6577]" />
              <span>Operations</span>
            </Link>
          </div>
        </header>

        <main className="mx-auto max-w-3xl space-y-6 px-4 py-8 sm:px-6">
          <div>
            <h1 className="text-lg font-semibold text-[#14181F] text-balance">
              Test the customer recovery chat
            </h1>
            <p className="mt-1 text-sm text-[#5A6577] text-pretty">
              Start a failed COD delivery on the live TMS sandbox or open an active
              customer thread directly.
            </p>
          </div>

          <form
            onSubmit={(e) => void handleOpenExisting(e)}
            className="rounded-lg border border-[#E5E7EB] bg-white p-5"
          >
            <h2 className="text-sm font-semibold text-[#14181F]">
              Open an existing conversation
            </h2>
            <p className="mt-0.5 text-xs text-[#5A6577] text-pretty">
              Enter a conversation UUID, chat URL, or AWB number (AWB lookup uses
              your Operations session).
            </p>
            <div className="mt-3 flex flex-col gap-2 sm:flex-row">
              <input
                type="text"
                value={existingUuid}
                onChange={(e) => {
                  setExistingUuid(e.target.value);
                  if (existingError) setExistingError(null);
                }}
                placeholder="UUID, /chat/… URL, or AWB (e.g. DLVS11F7E2DF)"
                className={`${INPUT_CLASS} flex-1 font-mono text-xs`}
              />
              <button
                type="submit"
                disabled={!existingUuid.trim() || lookingUpExisting}
                className="inline-flex h-9 shrink-0 items-center justify-center rounded-md border border-[#E5E7EB] bg-[#F6F7F8] px-4 text-xs font-medium text-[#14181F] transition-colors hover:bg-[#ECEEF0] disabled:cursor-not-allowed disabled:opacity-50"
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
              title="Sign in required to create a sandbox NDR"
              subtitle="Spawning a fresh TMS sandbox delivery requires Ops authentication. Customer chat links (/chat/:id) open without login."
              onCancel={() => setSpawnAuthNeeded(false)}
              onSuccess={() => {
                setSpawnAuthNeeded(false);
                void handleSpawnDemo();
              }}
            />
          ) : (
            <section className="rounded-lg border border-[#E5E7EB] bg-white">
              <div className="border-b border-[#E5E7EB] px-5 py-4">
                <h2 className="text-sm font-semibold text-[#14181F]">
                  New sandbox delivery failure
                </h2>
                <p className="mt-0.5 text-xs text-[#5A6577] text-pretty">
                  Creates a shipment in the TMS sandbox and opens the WhatsApp-style
                  chat immediately.
                </p>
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
                    Sandbox assigns the brand automatically; polled NDRs use all
                    brands.
                  </p>
                </div>

                <div>
                  <label htmlFor="demo-reason" className={LABEL_CLASS}>
                    Failure reason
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
                    Language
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
                    className={`${INPUT_CLASS} font-mono tabular-nums`}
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
                <div className="mx-5 mb-4 rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-[#B91C1C]">
                  {spawnError}
                </div>
              )}

              <div className="flex items-center justify-end border-t border-[#E5E7EB] bg-[#F6F7F8] px-5 py-3">
                <button
                  type="button"
                  disabled={spawning}
                  onClick={() => void handleSpawnDemo()}
                  className="inline-flex h-9 items-center gap-2 rounded-md bg-[#0F6E6E] px-4 text-sm font-medium text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-60"
                >
                  <MessageSquarePlus className="size-4" />
                  <span>{spawning ? "Starting chat…" : "Start sandbox chat"}</span>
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
  const stateLabel = chat ? formatLabel(STATE_LABELS, chat.state) : "";
  const reasonLabel = chat ? formatLabel(REASON_LABELS, chat.reason_code) : "";
  const languageLabel = chat ? formatLabel(LANGUAGE_LABELS, chat.language) : "";

  return (
    <div className="flex h-dvh flex-col bg-[#F6F7F8]">
      <div className="mx-auto flex h-full w-full max-w-2xl flex-col border-x border-[#E5E7EB] bg-white">
        {/* Top Bar */}
        <header className="flex items-center justify-between gap-3 bg-[#0F6E6E] px-4 py-3 text-white">
          <div className="flex min-w-0 items-center gap-3">
            <Link
              to="/chat"
              aria-label="Back to customer chat launcher"
              title="Back to customer chat launcher"
              className="inline-flex size-8 shrink-0 items-center justify-center rounded-md text-white/85 transition-colors hover:bg-white/10 hover:text-white"
            >
              <ArrowLeft className="size-4" />
            </Link>
            <div className="flex size-9 shrink-0 items-center justify-center rounded-full bg-white/15 text-xs font-semibold text-white">
              {brandInitials || "DL"}
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h1 className="truncate text-sm font-semibold">
                  {chat?.brand_name || "Dellivery Support"}
                </h1>
                {chat && (
                  <span className="rounded bg-white/15 px-1.5 py-0.5 text-[11px] font-medium text-white/95">
                    {languageLabel}
                  </span>
                )}
              </div>
              <p className="truncate text-xs text-white/80">
                {chat ? (
                  <>
                    <span className="font-mono">{chat.awb}</span>
                    <span> · {reasonLabel}</span>
                  </>
                ) : loadingChat ? (
                  "Connecting…"
                ) : (
                  conversationId
                )}
              </p>
            </div>
          </div>

          {chat && (
            <span className="shrink-0 rounded-md bg-white/15 px-2 py-1 text-xs font-medium text-white">
              {stateLabel}
            </span>
          )}
        </header>

        {/* Quiet opt-out disclosure */}
        <div className="flex items-center justify-between border-b border-[#E5E7EB] bg-[#F6F7F8] px-4 py-1.5 text-xs text-[#5A6577]">
          <span>
            Reply <strong className="font-semibold text-[#14181F]">STOP</strong>{" "}
            anytime to opt out of delivery updates.
          </span>
          <Link
            to="/"
            className="shrink-0 font-medium text-[#0F6E6E] hover:underline"
          >
            Ops view
          </Link>
        </div>

        {/* Message Stream */}
        <main className="wa-wallpaper flex-1 space-y-2.5 overflow-y-auto px-4 py-4">
          {loadingChat && !chat && (
            <div className="space-y-3 py-2">
              <div className="h-14 w-3/4 max-w-sm rounded-lg border border-[#E5E7EB] bg-white/90" />
              <div className="ml-auto h-10 w-1/2 max-w-xs rounded-lg border border-[#CBE7E1] bg-[#E6F4F1]/80" />
            </div>
          )}

          {chatError && (
            <div className="mx-auto max-w-md rounded-md border border-rose-200 bg-rose-50 px-3 py-2 text-center text-xs text-[#B91C1C]">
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
                  className={`relative max-w-[82%] rounded-lg px-3.5 py-2 text-sm text-[#14181F] shadow-2xs ${
                    isCustomer
                      ? "rounded-tr-xs border border-[#CBE7E1] bg-[#E6F4F1]"
                      : "rounded-tl-xs border border-[#E5E7EB] bg-white"
                  }`}
                >
                  {msg.channel === "ops" && !isCustomer && (
                    <div className="mb-0.5 text-[11px] font-medium text-[#0F6E6E]">
                      Support agent
                    </div>
                  )}
                  <p className="whitespace-pre-wrap leading-relaxed text-pretty">
                    {msg.text}
                  </p>
                  <div className="mt-1 flex items-center justify-end gap-1 text-[11px] text-[#7C8798]">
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
              <div className="rounded-lg rounded-tl-xs border border-[#E5E7EB] bg-white px-3.5 py-2 text-xs text-[#5A6577] shadow-2xs">
                Replying…
              </div>
            </div>
          )}

          <div ref={messagesEndRef} />
        </main>

        {/* Quick-reply suggestions */}
        {chat && !inputBlocked && (
          <div className="flex gap-1.5 overflow-x-auto border-t border-[#E5E7EB] bg-[#F6F7F8] px-3 py-2">
            {QUICK_REPLIES.map((chip) => (
              <button
                key={chip}
                type="button"
                disabled={sending}
                onClick={() => void sendMessageText(chip)}
                className="shrink-0 rounded-md border border-[#E5E7EB] bg-white px-2.5 py-1 text-xs font-medium text-[#14181F] transition-colors hover:border-[#0F6E6E] hover:text-[#0F6E6E] disabled:cursor-not-allowed disabled:opacity-50"
              >
                {chip}
              </button>
            ))}
          </div>
        )}

        {/* Composer */}
        <footer className="border-t border-[#E5E7EB] bg-white px-3 pt-2.5 pb-[max(0.625rem,env(safe-area-inset-bottom))]">
          {chat && inputBlocked ? (
            <div className="flex items-center justify-center gap-2 rounded-md border border-[#E5E7EB] bg-[#F6F7F8] px-3 py-2 text-xs font-medium text-[#5A6577]">
              {chat.opted_out || chat.state === "OPTED_OUT" ? (
                <>
                  <ShieldOff className="size-4 text-[#B91C1C]" />
                  <span>You have opted out. No further messages will be sent.</span>
                </>
              ) : (
                <span>
                  Conversation closed ({stateLabel}). Start a new sandbox chat to
                  continue testing.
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
                placeholder="Type a message in English, Hinglish, Hindi, or Tamil…"
                className="h-10 flex-1 rounded-lg border border-[#E5E7EB] bg-[#F6F7F8] px-3.5 text-sm text-[#14181F] placeholder:text-[#7C8798] transition-colors focus:border-[#0F6E6E] focus:bg-white focus:outline-none disabled:opacity-60"
              />
              <button
                type="submit"
                disabled={!draft.trim() || sending || !chat}
                aria-label="Send message"
                className="inline-flex size-10 shrink-0 items-center justify-center rounded-lg bg-[#0F6E6E] text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-45"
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
