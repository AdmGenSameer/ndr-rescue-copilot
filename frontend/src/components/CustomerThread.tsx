import {
  Fragment,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, BellOff, Check, CheckCheck, Send, UserRound } from "lucide-react";
import { CustomerCall } from "./CustomerCall";
import { getCustomerChat, postCustomerMessage } from "../lib/api";
import {
  customerProgress,
  customerText,
  readableDates,
  suggestedReplies,
} from "../lib/customerText";
import { CHANNEL_LABELS, formatTimeOnly } from "../lib/format";
import type { CustomerChatMessage, CustomerChatState } from "../lib/types";
import { useStickToBottom } from "../lib/useStickToBottom";

const CHAT_REFRESH_MS = 5000;
const MAX_COMPOSER_PX = 132;
/**
 * States in which the opening question may still be unanswered. The suggestions answer only that
 * one: after the first reply the agent may be asking something else, such as "save this address?".
 */
const CHOOSING_STATES = ["OPEN", "AWAITING_REPLY", "REMINDER_SENT", "VOICE_ESCALATED"];

function dayLabel(iso: string, locale: string, today: string, yesterday: string): string {
  const day = new Date(iso);
  if (Number.isNaN(day.getTime())) return "";
  const before = new Date();
  before.setDate(before.getDate() - 1);
  if (day.toDateString() === new Date().toDateString()) return today;
  if (day.toDateString() === before.toDateString()) return yesterday;
  return day.toLocaleDateString(locale, { day: "numeric", month: "long" });
}

const timesSent = (messages: CustomerChatMessage[], text: string) =>
  messages.filter((m) => m.direction === "inbound" && m.text === text).length;

/** One customer's chat, opened from its unguessable link. Mount it with the id as its key. */
export function CustomerThread({ conversationId }: { conversationId: string }) {
  const [chat, setChat] = useState<CustomerChatState | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [sendError, setSendError] = useState<"notSent" | "noReply" | null>(null);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [stopAsked, setStopAsked] = useState(false);
  const composerRef = useRef<HTMLTextAreaElement>(null);

  const load = useCallback(async () => {
    setLoadFailed(false);
    try {
      setChat(await getCustomerChat(conversationId));
    } catch {
      setLoadFailed(true);
    }
  }, [conversationId]);

  useEffect(() => {
    void load();
  }, [load]);

  // Keep an open page current, so a call rings and support replies appear without a reload.
  const sendCountRef = useRef(0);
  const sendingRef = useRef(false);
  const refreshQuietly = useCallback(async () => {
    if (sendingRef.current) return;
    const sendsBefore = sendCountRef.current;
    try {
      const data = await getCustomerChat(conversationId);
      // An answer older than a message sent meanwhile would make that message vanish.
      if (sendsBefore !== sendCountRef.current) return;
      setChat(data);
      setLoadFailed(false);
      if (data.messages.at(-1)?.direction === "outbound") {
        setSendError((prev) => (prev === "noReply" ? null : prev));
      }
    } catch {
      // The next round tries again.
    }
  }, [conversationId]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      if (document.visibilityState === "visible") void refreshQuietly();
    }, CHAT_REFRESH_MS);
    return () => window.clearInterval(timer);
  }, [refreshQuietly]);

  const { ref: streamRef, onScroll, stick } = useStickToBottom<HTMLElement>(
    `${chat?.messages.length ?? 0}/${sending}/${sendError}`,
  );

  useLayoutEffect(() => {
    const box = composerRef.current;
    if (!box) return;
    box.style.height = "auto";
    box.style.height = `${Math.min(box.scrollHeight, MAX_COMPOSER_PX)}px`;
  }, [draft]);

  const send = async (raw: string) => {
    const text = raw.trim();
    if (!text || !chat || sendingRef.current) return;
    const before = chat.messages;

    stick();
    setChat({
      ...chat,
      messages: [
        ...before,
        {
          direction: "inbound",
          channel: "whatsapp_web",
          text,
          created_at: new Date().toISOString(),
        },
      ],
    });
    setSending(true);
    setSendError(null);
    sendingRef.current = true;
    sendCountRef.current += 1;

    try {
      const res = await postCustomerMessage(conversationId, text);
      const repliedAt = new Date().toISOString();
      setChat((prev) =>
        prev && {
          ...prev,
          state: res.state,
          language: res.language,
          opted_out: res.opted_out,
          messages: [
            ...prev.messages,
            ...res.messages.map((m) => ({
              direction: "outbound",
              channel: "whatsapp_web",
              text: m.text,
              created_at: repliedAt,
            })),
          ],
        },
      );
    } catch {
      // The request can fail after the message was saved, so ask the server which it was.
      const saved = await getCustomerChat(conversationId).catch(() => null);
      setChat((prev) => saved ?? (prev && { ...prev, messages: before }));
      if (saved && timesSent(saved.messages, text) > timesSent(before, text)) {
        setSendError("noReply");
      } else {
        setSendError("notSent");
        setDraft((typed) => (typed.trim() ? `${text}\n${typed}` : text));
      }
    } finally {
      setSending(false);
      sendingRef.current = false;
    }
  };

  const sendDraft = () => {
    if (!draft.trim() || !chat || sending) return;
    const text = draft;
    setDraft("");
    void send(text);
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    sendDraft();
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    // While composing Hindi or Tamil, Enter picks a word instead of sending.
    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
    e.preventDefault();
    sendDraft();
  };

  const text = customerText(chat?.language);
  const links = chat?.continue_links ?? {};
  const optedOut = chat ? chat.opted_out || chat.state === "OPTED_OUT" : false;
  const closed = chat?.state === "CLOSED_POLITE";
  const withSupport = chat?.state === "HUMAN_TAKEOVER";
  const settled = chat?.state === "RESOLVED" || chat?.state === "RTO_CONFIRMED";
  const confirming = chat?.state === "AWAITING_CONFIRMATION";
  const progress = chat ? customerProgress(chat, text) : null;
  const suggestions =
    chat &&
    !optedOut &&
    CHOOSING_STATES.includes(chat.state) &&
    !chat.messages.some((m) => m.direction === "inbound")
      ? suggestedReplies(chat.language, chat.reason_code)
      : [];
  const placeholder = settled
    ? text.writeChange
    : chat?.reason_code === "ADDRESS_ISSUE" && chat.state === "AWAITING_REPLY"
      ? text.writeAddress
      : text.write;

  return (
    <div className="flex h-dvh flex-col bg-canvas-deep sm:py-4" lang={text.lang}>
      <div className="mx-auto flex h-full w-full max-w-xl flex-col overflow-hidden bg-white sm:rounded-2xl sm:shadow-[0_8px_32px_rgba(11,58,59,0.18)]">
        <header className="bg-deep text-white">
          <div className="flex items-center gap-2 px-2 py-2.5 sm:px-3">
            <Link
              to="/chat"
              aria-label="Back to demo chats"
              className="inline-flex size-10 shrink-0 items-center justify-center rounded-full text-white hover:bg-white/15 focus-visible:outline-white"
            >
              <ArrowLeft className="size-5" />
            </Link>
            <div
              aria-hidden="true"
              className="flex size-10 shrink-0 items-center justify-center rounded-full bg-white pt-0.5 text-lg font-semibold text-deep"
            >
              {(chat?.brand_name ?? "D").charAt(0).toUpperCase()}
            </div>
            <div className="min-w-0 flex-1 pl-1">
              <h1 className="truncate text-base leading-tight font-semibold">
                {chat?.brand_name ?? "Dellivery"}
              </h1>
              {chat && (
                <p className="mt-0.5 truncate text-[13px] leading-tight text-white/90 tabular-nums">
                  {text.order} {chat.awb}
                </p>
              )}
            </div>
          </div>

          {chat && progress && (
            <div className="px-4 pt-1 pb-3">
              <div aria-hidden="true" className="flex gap-1">
                {[1, 2, 3].map((part) => (
                  <span
                    key={part}
                    className={`h-1.5 flex-1 rounded-full transition-colors duration-500 ${
                      part > progress.step
                        ? "bg-white/25"
                        : part === progress.step && part < 3
                          ? "bg-marigold"
                          : "bg-white"
                    }`}
                  />
                ))}
              </div>
              <div className="mt-2 flex flex-wrap items-baseline justify-between gap-x-3 text-[13px]">
                <span className="text-white/85">{text.reasons[chat.reason_code] ?? ""}</span>
                <span role="status" className="font-semibold text-white">
                  {progress.label}
                </span>
              </div>
            </div>
          )}
        </header>

        {chat && (
          <CustomerCall
            conversationId={chat.conversation_id}
            brandName={chat.brand_name}
            language={chat.language}
            waiting={chat.call_waiting}
            onEnded={() => {
              // The call is saved just after it closes.
              window.setTimeout(() => void refreshQuietly(), 800);
            }}
          />
        )}

        <main
          ref={streamRef}
          onScroll={onScroll}
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain bg-canvas px-3 py-4 sm:px-4"
        >
          {!chat && !loadFailed && (
            <div aria-hidden="true" className="space-y-3">
              <div className="h-20 w-4/5 animate-pulse rounded-2xl rounded-tl-md bg-white" />
              <div className="ml-auto h-11 w-1/2 animate-pulse rounded-2xl rounded-tr-md bg-bubble" />
            </div>
          )}

          {!chat && loadFailed && (
            <div role="alert" className="mx-auto mt-8 max-w-xs text-center">
              <p className="text-[15px] leading-relaxed text-ink">{text.loadFailed}</p>
              <button
                type="button"
                onClick={() => void load()}
                className="mt-4 h-11 rounded-full bg-accent px-5 text-[15px] font-medium text-white hover:bg-accent-hover"
              >
                {text.retry}
              </button>
            </div>
          )}

          {chat && (
            <p className="mx-auto mb-4 max-w-sm text-center text-[13px] leading-relaxed text-ink-muted text-pretty">
              {text.about(chat.brand_name)}
            </p>
          )}

          {chat && !optedOut && (links.whatsapp || links.telegram) && (
            <p className="mb-4 flex flex-wrap justify-center gap-2">
              {(["whatsapp", "telegram"] as const).map(
                (app) =>
                  links[app] && (
                    <a
                      key={app}
                      href={links[app]}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex min-h-10 items-center rounded-full border border-accent/35 bg-white px-3.5 text-sm font-medium text-accent hover:bg-accent-soft"
                    >
                      {text.continueOn(CHANNEL_LABELS[app])}
                    </a>
                  ),
              )}
            </p>
          )}

          <div role="log" aria-live="polite">
            {chat?.messages.map((msg, idx) => {
              const mine = msg.direction === "inbound";
              const previous = chat.messages[idx - 1];
              const day = dayLabel(msg.created_at, text.dateLocale, text.today, text.yesterday);
              const newDay =
                !previous ||
                dayLabel(previous.created_at, text.dateLocale, text.today, text.yesterday) !== day;
              const sameSender =
                !newDay &&
                previous?.direction === msg.direction &&
                previous.channel === msg.channel;
              const unsent = sending && mine && idx === chat.messages.length - 1;
              return (
                <Fragment key={idx}>
                  {newDay && day && (
                    <p className="my-3 text-center">
                      <span className="rounded-full bg-white px-3 py-1 text-xs font-medium text-ink-muted">
                        {day}
                      </span>
                    </p>
                  )}
                  <div
                    className={`flex ${mine ? "justify-end" : "justify-start"} ${
                      sameSender ? "mt-1" : "mt-3"
                    }`}
                  >
                    <div
                      className={`max-w-[85%] rounded-2xl px-3.5 pt-2 pb-1.5 text-ink ${
                        mine ? "rounded-tr-md bg-bubble" : "rounded-tl-md bg-white"
                      }`}
                    >
                      {msg.channel === "ops" && !mine && !sameSender && (
                        <p className="mb-0.5 text-[13px] font-semibold text-accent">
                          {text.support}
                        </p>
                      )}
                      <p className="text-[15px] leading-[1.55] break-words whitespace-pre-wrap">
                        {mine ? msg.text : readableDates(msg.text, text)}
                      </p>
                      <p className="mt-0.5 flex items-center justify-end gap-1 text-xs text-ink-muted tabular-nums">
                        {formatTimeOnly(msg.created_at)}
                        {mine &&
                          (unsent ? (
                            <Check aria-hidden="true" className="size-3.5" />
                          ) : (
                            <CheckCheck aria-hidden="true" className="size-3.5 text-accent" />
                          ))}
                      </p>
                    </div>
                  </div>
                </Fragment>
              );
            })}

            {sending && !withSupport && (
              <div className="mt-3 flex">
                <div className="flex h-10 items-center gap-1 rounded-2xl rounded-tl-md bg-white px-4">
                  <span className="sr-only">{text.typing}</span>
                  {[0, 1, 2].map((dot) => (
                    <span
                      key={dot}
                      aria-hidden="true"
                      className="typing-dot size-1.5 rounded-full bg-ink-muted"
                      style={{ animationDelay: `${dot * 160}ms` }}
                    />
                  ))}
                </div>
              </div>
            )}
          </div>

          {withSupport && (
            <p className="mx-auto mt-4 flex max-w-sm items-start justify-center gap-2 rounded-xl bg-white px-4 py-3 text-[13px] leading-relaxed text-ink">
              <UserRound aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-accent" />
              {text.supportJoined}
            </p>
          )}

          {sendError && (
            <p
              role="alert"
              className="mt-3 rounded-xl border border-bad-line bg-bad-soft px-4 py-2.5 text-[13px] leading-relaxed text-bad-strong"
            >
              {text[sendError]}
            </p>
          )}
        </main>

        {chat && (
          <footer className="border-t border-rule bg-white px-3 pt-3 pb-[max(0.5rem,env(safe-area-inset-bottom))] sm:px-4">
            {optedOut ? (
              <p className="flex items-start gap-2 px-1 py-1.5 text-sm leading-relaxed text-ink-muted">
                <BellOff aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                {text.optedOut}
              </p>
            ) : stopAsked ? (
              <div role="group" aria-label={text.stop} className="pb-1">
                <p className="text-sm leading-relaxed text-ink">{text.stopAsk}</p>
                <div className="mt-3 flex flex-wrap gap-2">
                  <button
                    type="button"
                    autoFocus
                    onClick={() => setStopAsked(false)}
                    className="min-h-11 flex-1 rounded-full border border-rule-strong bg-white px-4 text-[15px] font-medium text-ink hover:bg-rail"
                  >
                    {text.stopCancel}
                  </button>
                  <button
                    type="button"
                    disabled={sending}
                    onClick={() => {
                      setStopAsked(false);
                      void send("STOP");
                    }}
                    className="min-h-11 flex-1 rounded-full bg-bad px-4 text-[15px] font-medium text-white hover:bg-bad-strong disabled:opacity-50"
                  >
                    {text.stopConfirm}
                  </button>
                </div>
              </div>
            ) : (
              <>
                {closed && (
                  <p className="px-1 text-sm leading-relaxed text-ink-muted">{text.closed}</p>
                )}

                {confirming && (
                  <div className="mb-3 flex gap-2">
                    <button
                      type="button"
                      disabled={sending}
                      onClick={() => void send(text.yes)}
                      className="h-11 flex-1 rounded-full bg-accent px-4 text-[15px] font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
                    >
                      {text.yes}
                    </button>
                    <button
                      type="button"
                      disabled={sending}
                      onClick={() => void send(text.no)}
                      className="h-11 flex-1 rounded-full border border-accent bg-white px-4 text-[15px] font-semibold text-accent hover:bg-accent-soft disabled:opacity-50"
                    >
                      {text.no}
                    </button>
                  </div>
                )}

                {suggestions.length > 0 && (
                  <div className="mb-3 flex flex-wrap gap-2">
                    {suggestions.map((reply) => (
                      <button
                        key={reply}
                        type="button"
                        disabled={sending}
                        onClick={() => void send(reply)}
                        className="min-h-10 rounded-full border border-accent/35 bg-white px-3.5 text-sm font-medium text-accent hover:bg-accent-soft disabled:opacity-50"
                      >
                        {reply}
                      </button>
                    ))}
                  </div>
                )}

                {!closed && (
                  <form onSubmit={handleSubmit} className="flex items-end gap-2">
                    <textarea
                      ref={composerRef}
                      rows={1}
                      value={draft}
                      onChange={(e) => setDraft(e.target.value)}
                      onKeyDown={handleKeyDown}
                      aria-label={text.write}
                      placeholder={placeholder}
                      enterKeyHint="send"
                      className="min-h-11 min-w-0 flex-1 resize-none rounded-[22px] placeholder-shown:overflow-hidden placeholder-shown:whitespace-nowrap border border-rule-strong bg-white px-4 py-2.5 text-base leading-[1.375] text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none"
                    />
                    <button
                      type="submit"
                      disabled={!draft.trim() || sending}
                      aria-label={text.send}
                      // Keeps the phone keyboard open.
                      onMouseDown={(e) => e.preventDefault()}
                      className="inline-flex size-11 shrink-0 items-center justify-center rounded-full bg-accent text-white hover:bg-accent-hover disabled:bg-rule disabled:text-ink-muted"
                    >
                      <Send aria-hidden="true" className="size-5" />
                    </button>
                  </form>
                )}

                <button
                  type="button"
                  onClick={() => setStopAsked(true)}
                  className="mt-1 inline-flex min-h-9 items-center gap-1.5 rounded-md px-1 text-[13px] text-ink-muted hover:text-ink hover:underline"
                >
                  <BellOff aria-hidden="true" className="size-3.5" />
                  {text.stop}
                </button>
              </>
            )}
          </footer>
        )}
      </div>
    </div>
  );
}
