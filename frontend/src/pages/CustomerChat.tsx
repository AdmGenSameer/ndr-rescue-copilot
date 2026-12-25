import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { useNavigate, useParams, Link } from "react-router-dom";
import {
  ArrowLeft,
  CheckCheck,
  MessageSquarePlus,
  Send,
  ShieldOff,
  Sparkles,
} from "lucide-react";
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
      prev
        ? { ...prev, messages: [...prev.messages, optimisticMsg] }
        : prev,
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
        setSpawnError("Failed to spawn sandbox NDR.");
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

    // Fallback: treat input as an AWB and resolve via authenticated Ops API
    // so customer chat URLs remain strictly unenumerable by unauthenticated users.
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
          `No conversation found for "${cleaned}". Check the AWB or paste the conversation UUID from the Ops Console.`,
        );
        return;
      }
      navigate(`/chat/${match.id}`);
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setExistingError(
          "Sign in to the Ops Console to look up by AWB, or paste the full conversation UUID / chat link directly.",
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

  // Launcher view when no :conversationId is in URL
  if (!conversationId) {
    return (
      <div className="min-h-screen bg-[#EFEAE2]">
        <div className="bg-[#075E54] px-4 py-3 text-white shadow-xs">
          <div className="mx-auto flex max-w-4xl items-center justify-between">
            <div className="flex items-center gap-3">
              <div className="flex h-9 w-9 items-center justify-center rounded-full bg-[#25D366] font-bold text-slate-950">
                D
              </div>
              <div>
                <h1 className="text-sm font-semibold">Dellivery WhatsApp NDR Demo</h1>
                <p className="text-xs text-emerald-100">
                  Customer-facing self-serve COD recovery chat
                </p>
              </div>
            </div>

            <Link
              to="/"
              className="inline-flex items-center gap-1.5 rounded-lg bg-white/15 px-3 py-1.5 text-xs font-medium text-white hover:bg-white/25"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Ops Console</span>
            </Link>
          </div>
        </div>

        <div className="mx-auto max-w-3xl space-y-6 p-6">
          {spawnAuthNeeded ? (
            <LoginGate
              title="Ops Auth Required to Spawn Sandbox NDR"
              subtitle="Spawning a fresh TMS sandbox NDR requires Ops authentication. Customer chat links (/chat/:id) themselves require no login."
              onCancel={() => setSpawnAuthNeeded(false)}
              onSuccess={() => {
                setSpawnAuthNeeded(false);
                void handleSpawnDemo();
              }}
            />
          ) : (
            <div className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
              <div className="flex items-center gap-2.5">
                <Sparkles className="h-5 w-5 text-[#075E54]" />
                <h2 className="text-base font-bold text-slate-900">
                  Spawn Sandbox NDR Demo
                </h2>
              </div>
              <p className="mt-1 text-xs text-slate-600">
                Creates a fresh NDR event on the live TMS sandbox and opens a
                WhatsApp-style recovery chat immediately.
              </p>

              <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    Brand
                  </label>
                  <select
                    value={brandName}
                    onChange={(e) => setBrandName(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-900 focus:border-[#075E54] focus:bg-white focus:outline-none"
                  >
                    {DEMO_BRANDS.map((b) => (
                      <option key={b} value={b}>
                        {b}
                      </option>
                    ))}
                  </select>
                  <p className="mt-1 text-[11px] text-slate-500">
                    TMS sandbox assigns the brand automatically (polled NDRs use all brands).
                  </p>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    NDR Reason Code
                  </label>
                  <select
                    value={reasonCode}
                    onChange={(e) => setReasonCode(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-900 focus:border-[#075E54] focus:bg-white focus:outline-none"
                  >
                    {REASON_CODES.map((rc) => (
                      <option key={rc} value={rc}>
                        {rc}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    Language
                  </label>
                  <select
                    value={language}
                    onChange={(e) => setLanguage(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-900 focus:border-[#075E54] focus:bg-white focus:outline-none"
                  >
                    {Object.entries(LANGUAGE_LABELS).map(([code, label]) => (
                      <option key={code} value={code}>
                        {label}
                      </option>
                    ))}
                  </select>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    City
                  </label>
                  <input
                    type="text"
                    value={city}
                    onChange={(e) => setCity(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-900 focus:border-[#075E54] focus:bg-white focus:outline-none"
                  />
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    Pincode
                  </label>
                  <input
                    type="text"
                    value={pincode}
                    onChange={(e) => setPincode(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-900 focus:border-[#075E54] focus:bg-white focus:outline-none"
                  />
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-700">
                    COD Amount (₹)
                  </label>
                  <input
                    type="text"
                    value={codAmount}
                    onChange={(e) => setCodAmount(e.target.value)}
                    className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs text-slate-900 focus:border-[#075E54] focus:bg-white focus:outline-none"
                  />
                </div>
              </div>

              {spawnError && (
                <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                  {spawnError}
                </div>
              )}

              <div className="mt-5 flex justify-end">
                <button
                  type="button"
                  disabled={spawning}
                  onClick={() => void handleSpawnDemo()}
                  className="inline-flex items-center gap-2 rounded-lg bg-[#075E54] px-4 py-2.5 text-sm font-semibold text-white shadow-xs hover:bg-[#064e46] disabled:opacity-60"
                >
                  <MessageSquarePlus className="h-4 w-4" />
                  <span>{spawning ? "Spawning NDR…" : "Spawn Sandbox NDR Chat"}</span>
                </button>
              </div>
            </div>
          )}

          <form
            onSubmit={(e) => void handleOpenExisting(e)}
            className="rounded-2xl border border-slate-200 bg-white p-5 shadow-xs"
          >
            <h3 className="text-sm font-semibold text-slate-900">
              Open Existing Conversation Link
            </h3>
            <p className="mt-0.5 text-xs text-slate-500">
              Paste a conversation UUID, chat URL, or AWB (AWB lookup uses your Ops session).
            </p>
            <div className="mt-3 flex gap-2">
              <input
                type="text"
                value={existingUuid}
                onChange={(e) => {
                  setExistingUuid(e.target.value);
                  if (existingError) setExistingError(null);
                }}
                placeholder="UUID, /chat/… link, or AWB (e.g. DLVS11F7E2DF)"
                className="flex-1 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs text-slate-900 focus:border-[#075E54] focus:bg-white focus:outline-none"
              />
              <button
                type="submit"
                disabled={!existingUuid.trim() || lookingUpExisting}
                className="rounded-lg bg-slate-900 px-4 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {lookingUpExisting ? "Opening…" : "Open Chat"}
              </button>
            </div>
            {existingError && (
              <p className="mt-2 text-xs text-rose-700">{existingError}</p>
            )}
          </form>
        </div>
      </div>
    );
  }

  const brandInitials = (chat?.brand_name || "DL")
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("");
  const inputBlocked = chat ? isTerminalOrOptedOut(chat.state, chat.opted_out) : false;

  return (
    <div className="flex h-screen flex-col bg-[#D1D7DB]">
      <div className="mx-auto flex h-full w-full max-w-2xl flex-col shadow-lg">
        {/* WhatsApp Top Bar */}
        <header className="flex items-center justify-between bg-[#075E54] px-4 py-3 text-white">
          <div className="flex min-w-0 items-center gap-3">
            <Link
              to="/chat"
              title="Back to Demo Launcher"
              className="rounded-full p-1 text-emerald-100 hover:bg-white/10"
            >
              <ArrowLeft className="h-5 w-5" />
            </Link>
            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[#128C7E] text-sm font-bold text-white">
              {brandInitials || "DL"}
            </div>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h1 className="truncate text-sm font-semibold">
                  {chat?.brand_name || "Dellivery Support"}
                </h1>
                {chat && (
                  <span className="rounded bg-white/20 px-1.5 py-0.5 text-[10px] font-semibold uppercase">
                    {chat.language}
                  </span>
                )}
              </div>
              <p className="truncate text-xs text-emerald-100">
                {chat
                  ? `AWB ${chat.awb} · ${chat.reason_code}`
                  : loadingChat
                    ? "Connecting…"
                    : conversationId}
              </p>
            </div>
          </div>

          {chat && (
            <span className="shrink-0 rounded-full bg-[#128C7E] px-2.5 py-1 text-[11px] font-semibold">
              {chat.state}
            </span>
          )}
        </header>

        {/* Opt-out compliance notice */}
        <div className="flex items-center justify-between bg-[#FFF8C5] px-4 py-1.5 text-[11px] text-amber-950">
          <span>
            Reply <strong>STOP</strong> anytime to opt out of delivery updates.
          </span>
          <Link to="/" className="font-semibold underline">
            Ops View
          </Link>
        </div>

        {/* Chat Wallpaper Body */}
        <main className="wa-wallpaper flex-1 space-y-2.5 overflow-y-auto px-4 py-4">
          {loadingChat && !chat && (
            <div className="mx-auto w-fit rounded-lg bg-white/90 px-4 py-2 text-xs text-slate-600 shadow-2xs">
              Loading conversation…
            </div>
          )}

          {chatError && (
            <div className="mx-auto max-w-md rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-center text-xs text-rose-700 shadow-2xs">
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
                  className={`relative max-w-[82%] rounded-lg px-3 py-2 text-sm shadow-2xs ${
                    isCustomer
                      ? "rounded-tr-none bg-[#D9FDD3] text-[#111B21]"
                      : "rounded-tl-none bg-white text-[#111B21]"
                  }`}
                >
                  {msg.channel === "ops" && !isCustomer && (
                    <div className="mb-0.5 text-[10px] font-semibold uppercase text-[#075E54]">
                      Support Agent
                    </div>
                  )}
                  <p className="whitespace-pre-wrap leading-relaxed">{msg.text}</p>
                  <div className="mt-1 flex items-center justify-end gap-1 text-[10px] text-[#667781]">
                    <span className="tabular-nums">{formatTimeOnly(msg.created_at)}</span>
                    {isCustomer && <CheckCheck className="h-3.5 w-3.5 text-[#53BDEB]" />}
                  </div>
                </div>
              </div>
            );
          })}

          {sending && (
            <div className="flex justify-start">
              <div className="rounded-lg rounded-tl-none bg-white px-3 py-2 text-xs text-slate-500 shadow-2xs">
                Typing…
              </div>
            </div>
          )}

          <div ref={messagesEndRef} />
        </main>

        {/* Quick Reply Chips */}
        {chat && !inputBlocked && (
          <div className="flex gap-1.5 overflow-x-auto border-t border-slate-200 bg-[#F0F2F5] px-3 py-2">
            {QUICK_REPLIES.map((chip) => (
              <button
                key={chip}
                type="button"
                disabled={sending}
                onClick={() => void sendMessageText(chip)}
                className="shrink-0 rounded-full border border-slate-300 bg-white px-3 py-1 text-xs font-medium text-slate-700 hover:border-[#128C7E] hover:text-[#075E54] disabled:opacity-50"
              >
                {chip}
              </button>
            ))}
          </div>
        )}

        {/* Composer */}
        <footer className="border-t border-slate-200 bg-[#F0F2F5] px-3 py-2.5">
          {chat && inputBlocked ? (
            <div className="flex items-center justify-center gap-2 rounded-lg bg-white px-3 py-2 text-xs font-medium text-slate-600">
              {chat.opted_out || chat.state === "OPTED_OUT" ? (
                <>
                  <ShieldOff className="h-4 w-4 text-rose-500" />
                  <span>You have opted out. No further messages will be sent.</span>
                </>
              ) : (
                <span>
                  Conversation closed ({chat.state}). Spawn a new demo to continue
                  testing.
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
                placeholder="Type a message (English, Hinglish, Hindi, Tamil)…"
                className="flex-1 rounded-full border border-slate-200 bg-white px-4 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-[#128C7E] focus:outline-none disabled:opacity-60"
              />
              <button
                type="submit"
                disabled={!draft.trim() || sending || !chat}
                aria-label="Send message"
                className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-[#075E54] text-white transition hover:bg-[#128C7E] disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Send className="h-4 w-4" />
              </button>
            </form>
          )}
        </footer>
      </div>
    </div>
  );
}
