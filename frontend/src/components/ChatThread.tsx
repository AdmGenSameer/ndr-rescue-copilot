import { useState, type FormEvent } from "react";
import {
  Activity,
  AlertTriangle,
  Bot,
  CalendarCheck,
  Check,
  Copy,
  ExternalLink,
  Link2,
  PhoneCall,
  RefreshCw,
  Send,
  ShieldOff,
  UserCheck,
} from "lucide-react";
import { istReattemptDates } from "../lib/dates";
import {
  ACTION_LABELS,
  CHANNEL_LABELS,
  LANGUAGE_LABELS,
  REASON_LABELS,
  STATE_LABELS,
  deliveryText,
  formatInr,
  formatLabel,
  formatTimestamp,
  getStateDotColor,
  getStateTextColor,
  isTerminalOrOptedOut,
} from "../lib/format";
import type {
  ActionResult,
  AllowedAction,
  ConversationDetail,
  OpsRetryWriteRequest,
  OpsWritebackRequest,
} from "../lib/types";
import { useStickToBottom } from "../lib/useStickToBottom";

interface ChatThreadProps {
  detail: ConversationDetail;
  /** Actions the brand allows; all of them while the brands are still loading. */
  allowedActions?: string[];
  onTakeover: () => Promise<ActionResult>;
  onRelease: () => Promise<ActionResult>;
  onSendReply: (text: string) => Promise<ActionResult>;
  onWriteback: (payload: OpsWritebackRequest) => Promise<ActionResult>;
  onRetryWrite: (payload: OpsRetryWriteRequest) => Promise<ActionResult>;
  onRingCustomer: () => void;
  onOpenVoiceModal: () => void;
  onShowAuditTab?: () => void;
  actionPending: boolean;
  actionError: string | null;
}

const WRITEBACK_OPTIONS: [AllowedAction, string][] = [
  ["reattempt", "Re-attempt delivery"],
  ["address_update", "Update address"],
  ["prepaid", "Switch to prepaid"],
  ["rto", "Confirm RTO"],
];

const ICON_BUTTON =
  "inline-flex size-9 items-center justify-center rounded-md text-ink-muted hover:bg-rail hover:text-ink";
const SECONDARY_BUTTON =
  "inline-flex h-9 items-center gap-1.5 rounded-md border border-rule-strong bg-white px-3 text-[13px] font-medium text-ink hover:bg-rail disabled:cursor-not-allowed disabled:opacity-45";

function formatPending(pending: Record<string, unknown>): string {
  const { action, ...rest } = pending;
  const details = Object.entries(rest)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => {
      const value = typeof v === "object" ? `(${formatPending(v as Record<string, unknown>)})` : v;
      return `${k.replace(/_/g, " ")} ${String(value)}`;
    });
  return [action ? formatLabel(ACTION_LABELS, String(action)) : null, ...details]
    .filter(Boolean)
    .join(", ");
}

export function ChatThread({
  detail,
  allowedActions,
  onTakeover,
  onRelease,
  onSendReply,
  onWriteback,
  onRetryWrite,
  onRingCustomer,
  onOpenVoiceModal,
  onShowAuditTab,
  actionPending,
  actionError,
}: ChatThreadProps) {
  const { ref: feedRef, onScroll: onFeedScroll } = useStickToBottom<HTMLDivElement>(
    detail.messages.length,
  );
  const [viewMode, setViewMode] = useState<"masked" | "raw">("masked");
  const [replyText, setReplyText] = useState("");
  const [copiedId, setCopiedId] = useState(false);
  const [copiedLink, setCopiedLink] = useState(false);

  const actionOptions = WRITEBACK_OPTIONS.filter(
    ([action]) => !allowedActions || allowedActions.includes(action),
  );
  const reattemptDates = istReattemptDates();

  // Ops write-back form state (task 5.1)
  const [writebackOpen, setWritebackOpen] = useState(false);
  const [wbAction, setWbAction] = useState<AllowedAction>(
    actionOptions[0]?.[0] ?? "reattempt",
  );
  const [wbDate, setWbDate] = useState<string>(
    // Tomorrow by default, or today when there is nothing later.
    () => (reattemptDates.find((d) => !d.label.startsWith("Today")) ?? reattemptDates[0]).value,
  );
  const [wbSlot, setWbSlot] = useState<"morning" | "afternoon" | "evening">("morning");
  const [wbNote, setWbNote] = useState("");
  const [wbLine1, setWbLine1] = useState("");
  const [wbLandmark, setWbLandmark] = useState("");
  const [wbCity, setWbCity] = useState(detail.shipment.city || "");
  const [wbPincode, setWbPincode] = useState(detail.shipment.pincode || "");
  const [wbReason, setWbReason] = useState("ops_confirmed");
  const [wbConfirming, setWbConfirming] = useState(false);
  const [wbOverReturn, setWbOverReturn] = useState(false);

  // Unknown write retry state (task 5.2)
  const [retryLine1, setRetryLine1] = useState("");
  const [retryLandmark, setRetryLandmark] = useState("");
  const [retryNote, setRetryNote] = useState("");

  const handleCopyText = async (value: string, kind: "id" | "link") => {
    try {
      await navigator.clipboard.writeText(value);
      if (kind === "id") {
        setCopiedId(true);
        window.setTimeout(() => setCopiedId(false), 1500);
      } else {
        setCopiedLink(true);
        window.setTimeout(() => setCopiedLink(false), 1500);
      }
    } catch {
      // Clipboard API may be unavailable in restricted contexts; ignore silently.
    }
  };

  const isOptedOut = detail.opted_out || detail.state === "OPTED_OUT";
  const isHumanTakeover = detail.state === "HUMAN_TAKEOVER";
  const voiceDisabled =
    isTerminalOrOptedOut(detail.state, detail.opted_out) || isHumanTakeover;
  const unknownWrite = detail.unknown_writes?.[0] ?? null;
  const pendingReconcile =
    detail.pending_action?.action === "ops_reconcile" ? detail.pending_action : null;
  // The TMS said no to this write, so sending it again can't help.
  const rejectedAction =
    pendingReconcile?.status === "failed_permanent"
      ? String(pendingReconcile.original_action ?? "")
      : null;
  const unknownWriteAction = unknownWrite?.action ?? "";
  const unknownWriteNeedsLine1 = unknownWriteAction === "address_update";
  // Stored writes are masked, so the desk has to type these again to send them.
  const hiddenNote = unknownWrite?.request_payload?.note === "[REDACTED]";
  const hiddenLandmark = unknownWrite?.request_payload?.landmark === "[REDACTED]";
  // A STOP may always be sent again; anything else only while the desk holds the chat.
  const retryNeedsTakeover =
    unknownWriteAction !== "opt_out" && !isHumanTakeover && detail.state !== "OPTED_OUT";

  const buildWritebackPayload = (): OpsWritebackRequest => {
    if (wbAction === "reattempt") {
      return {
        action: "reattempt",
        date: wbDate,
        slot: wbSlot,
        ...(wbNote.trim() ? { note: wbNote.trim() } : {}),
      };
    }
    if (wbAction === "address_update") {
      return {
        action: "address_update",
        line1: wbLine1.trim(),
        ...(wbLandmark.trim() ? { landmark: wbLandmark.trim() } : {}),
        ...(wbCity.trim() ? { city: wbCity.trim() } : {}),
        pincode: wbPincode.trim(),
      };
    }
    if (wbAction === "prepaid") {
      return { action: "prepaid" };
    }
    return {
      action: "rto",
      ...(wbReason.trim() ? { reason: wbReason.trim() } : {}),
    };
  };

  // The TMS keeps the old city unless one is sent, so a new pincode needs its city typed in.
  const newPincode = wbPincode.trim() !== (detail.shipment.pincode || "");

  const writebackValid =
    wbAction === "prepaid" ||
    wbAction === "rto" ||
    (wbAction === "reattempt" && reattemptDates.some((d) => d.value === wbDate)) ||
    (wbAction === "address_update" &&
      wbLine1.trim().length > 0 &&
      (!newPincode || wbCity.trim().length > 0) &&
      /^\d{6}$/.test(wbPincode.trim()));

  const writebackSummary =
    wbAction === "reattempt"
      ? `Re-attempt on ${reattemptDates.find((d) => d.value === wbDate)?.label ?? wbDate} (${wbSlot})${wbNote.trim() ? `, note: ${wbNote.trim()}` : ""}`
      : wbAction === "address_update"
        ? `Address update to ${[wbLine1, wbLandmark, wbCity, wbPincode]
            .map((part) => part.trim())
            .filter(Boolean)
            .join(", ")}`
        : wbAction === "prepaid"
          ? "Send prepaid payment link"
          : `Confirm RTO (${wbReason.trim() || "ops_confirmed"})`;

  const handleConfirmWriteback = async () => {
    if (!writebackValid || actionPending) return;
    const result = await onWriteback({
      ...buildWritebackPayload(),
      ...(wbOverReturn ? { override_return: true } : {}),
    });
    if (result.ok) {
      setWbConfirming(false);
      setWritebackOpen(false);
      setWbOverReturn(false);
      return;
    }
    // Keep what was typed. After a return the desk may insist, which takes a second confirm.
    const beingReturned = result.code === "return_in_progress";
    setWbOverReturn(beingReturned);
    setWbConfirming(beingReturned);
  };

  const handleRetryUnknownWrite = async () => {
    if (actionPending || !unknownWrite) return;
    const result = await onRetryWrite({
      idempotency_key: unknownWrite.idempotency_key,
      ...(unknownWriteNeedsLine1 && retryLine1.trim() ? { line1: retryLine1.trim() } : {}),
      ...(hiddenLandmark && retryLandmark.trim() ? { landmark: retryLandmark.trim() } : {}),
      ...(hiddenNote && retryNote.trim() ? { note: retryNote.trim() } : {}),
    });
    if (result.ok) {
      setRetryLine1("");
      setRetryLandmark("");
      setRetryNote("");
    }
  };
  const stateLabel = formatLabel(STATE_LABELS, detail.state);
  const outcomeLabel = detail.final_action
    ? formatLabel(ACTION_LABELS, detail.final_action)
    : null;
  const showOutcomeBadge =
    outcomeLabel !== null &&
    outcomeLabel.toLowerCase() !== stateLabel.toLowerCase();

  const handleReplySubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = replyText.trim();
    if (!cleaned || isOptedOut || actionPending) return;
    const result = await onSendReply(cleaned);
    if (result.ok) setReplyText("");
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-white">
      <div className="px-4 py-4 sm:px-5">
        <div className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
            <h2 className="wide text-xl leading-tight font-semibold text-ink tabular-nums">{detail.awb}</h2>
            <span
              className={`inline-flex items-center gap-1.5 text-[13px] font-medium ${getStateTextColor(
                detail.state,
              )}`}
            >
              <span
                aria-hidden="true"
                className={`size-2 rounded-full ${getStateDotColor(detail.state)}`}
              />
              {stateLabel}
            </span>
            {showOutcomeBadge && outcomeLabel && (
              <span className="rounded bg-accent-soft px-1.5 py-0.5 text-xs font-medium text-accent">
                {outcomeLabel}
              </span>
            )}
          </div>

          <div className="-mr-1.5 flex shrink-0 items-center">
            <button
              type="button"
              onClick={() => void handleCopyText(detail.id, "id")}
              aria-label="Copy conversation ID"
              title={copiedId ? "Copied" : "Copy conversation ID"}
              className={ICON_BUTTON}
            >
              {copiedId ? <Check className="size-4 text-accent" /> : <Copy className="size-4" />}
            </button>
            <button
              type="button"
              onClick={() =>
                void handleCopyText(`${window.location.origin}/chat/${detail.id}`, "link")
              }
              aria-label="Copy customer chat link"
              title={copiedLink ? "Copied" : "Copy customer chat link"}
              className={ICON_BUTTON}
            >
              {copiedLink ? (
                <Check className="size-4 text-accent" />
              ) : (
                <Link2 className="size-4" />
              )}
            </button>
            <a
              href={`/chat/${detail.id}`}
              target="_blank"
              rel="noreferrer"
              aria-label="Open customer chat in new tab"
              title="Open customer chat"
              className={ICON_BUTTON}
            >
              <ExternalLink className="size-4" />
            </a>
          </div>
        </div>

        <p
          title={`${detail.input_tokens + detail.output_tokens} tokens, ${detail.voice_seconds}s of voice`}
          className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-[13px] text-ink-muted tabular-nums"
        >
          <span className="font-medium text-ink">{detail.brand_name}</span>
          <span>{formatLabel(REASON_LABELS, detail.reason_code)}</span>
          <span>{formatLabel(LANGUAGE_LABELS, detail.language)}</span>
          <span>{formatLabel(CHANNEL_LABELS, detail.channel)}</span>
          <span>
            {detail.shipment.cod_amount !== null
              ? `${formatInr(detail.shipment.cod_amount, 0)} COD`
              : detail.shipment.payment_mode}
          </span>
          {(detail.shipment.city || detail.shipment.pincode) && (
            <span>
              {[detail.shipment.city, detail.shipment.pincode].filter(Boolean).join(" ")}
            </span>
          )}
          <span>AI cost {formatInr(detail.estimated_cost_inr, 2)}</span>
        </p>
        {detail.shipment.courier_remark && (
          <p className="mt-1 text-[13px] text-ink-muted text-pretty">
            Courier note: {detail.shipment.courier_remark}
          </p>
        )}

        <div className="mt-3 flex flex-wrap items-center gap-2">
          {isHumanTakeover ? (
            <button
              type="button"
              disabled={isOptedOut || actionPending}
              onClick={() => void onRelease()}
              className={SECONDARY_BUTTON}
            >
              <Bot className="size-4 text-ink-muted" />
              Release to AI
            </button>
          ) : (
            !isOptedOut && (
              <button
                type="button"
                disabled={actionPending}
                onClick={() => void onTakeover()}
                className={SECONDARY_BUTTON}
              >
                <UserCheck className="size-4 text-ink-muted" />
                Take over
              </button>
            )
          )}

          {!voiceDisabled && (
            <>
              <button
                type="button"
                disabled={actionPending || detail.state === "VOICE_ESCALATED"}
                onClick={onRingCustomer}
                title="Ring the customer's chat page"
                className="inline-flex h-9 items-center gap-1.5 rounded-md bg-accent px-3 text-[13px] font-medium text-white hover:bg-accent-hover disabled:cursor-not-allowed disabled:bg-rail disabled:text-ink-muted"
              >
                <PhoneCall className="size-4" />
                {detail.state === "VOICE_ESCALATED" ? "Waiting for customer" : "Ring customer"}
              </button>
              <button
                type="button"
                disabled={actionPending}
                onClick={onOpenVoiceModal}
                title="Speak to the voice agent yourself. The customer can't answer meanwhile."
                className={SECONDARY_BUTTON}
              >
                Test call
              </button>
            </>
          )}

          {onShowAuditTab && (
            <button
              type="button"
              onClick={onShowAuditTab}
              className={`${SECONDARY_BUTTON} xl:hidden`}
            >
              <Activity className="size-4 text-ink-muted" />
              Audit ({detail.timeline_events.length})
            </button>
          )}

          <div
            role="group"
            aria-label="Message privacy view"
            className="ml-auto inline-flex h-9 shrink-0 rounded-md bg-rail p-1 text-[13px] font-medium"
          >
            {(["masked", "raw"] as const).map((mode) => (
              <button
                key={mode}
                type="button"
                aria-pressed={viewMode === mode}
                onClick={() => setViewMode(mode)}
                className={`rounded px-2.5 ${
                  viewMode === mode
                    ? "bg-white text-ink shadow-xs"
                    : "text-ink-muted hover:text-ink"
                }`}
              >
                {mode === "masked" ? "Masked" : "Raw"}
              </button>
            ))}
          </div>
        </div>

        {detail.pending_action && !pendingReconcile && (
          <div className="mt-2 rounded-md border border-rule bg-rail px-3 py-1.5 text-xs text-ink">
            <span className="font-medium">Pending confirmation: </span>
            <span className="text-ink-muted">
              {formatPending(detail.pending_action)}
            </span>
          </div>
        )}

        {rejectedAction !== null && (
          <div className="mt-2 flex items-start gap-1.5 rounded-md border border-bad-line bg-bad-soft px-3 py-2 text-xs text-bad">
            <AlertTriangle className="mt-px size-3.5 shrink-0" />
            <span>
              The TMS rejected this change ({formatLabel(ACTION_LABELS, rejectedAction)}). Nothing
              was saved; {isHumanTakeover ? "book" : "take over and book"} a different outcome.
            </span>
          </div>
        )}

        {unknownWrite && (
          <div className="mt-2 rounded-md border border-warn-line bg-warn-soft px-3 py-2 text-xs text-warn-strong">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                <AlertTriangle className="size-3.5 shrink-0 text-warn" />
                <span className="font-medium">
                  Not confirmed by the TMS: {formatLabel(ACTION_LABELS, unknownWriteAction)}
                </span>
                <span title={unknownWrite.idempotency_key} className="text-warn">
                  {unknownWrite.attempts} attempt{unknownWrite.attempts === 1 ? "" : "s"}
                </span>
              </div>
              <button
                type="button"
                disabled={
                  actionPending ||
                  retryNeedsTakeover ||
                  (unknownWriteNeedsLine1 && retryLine1.trim().length === 0)
                }
                onClick={() => void handleRetryUnknownWrite()}
                className="inline-flex h-9 items-center gap-1 rounded-md border border-warn bg-white px-3 text-[13px] font-medium text-warn-strong hover:bg-warn-soft disabled:cursor-not-allowed disabled:opacity-50"
              >
                <RefreshCw className="size-3" />
                <span>{actionPending ? "Working…" : "Check TMS & retry"}</span>
              </button>
            </div>
            {retryNeedsTakeover && <p className="mt-1">Take over the chat to retry.</p>}
            {!retryNeedsTakeover && (unknownWriteNeedsLine1 || hiddenNote) && (
              <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
                {unknownWriteNeedsLine1 && (
                  <input
                    type="text"
                    value={retryLine1}
                    onChange={(e) => setRetryLine1(e.target.value)}
                    maxLength={255}
                    aria-label="Type the street address again"
                    placeholder="Type the street address again"
                    className="rounded border border-warn-line bg-white px-2 py-1 text-xs text-ink placeholder:text-ink-muted focus:border-warn focus:outline-none"
                  />
                )}
                {hiddenLandmark && (
                  <input
                    type="text"
                    value={retryLandmark}
                    onChange={(e) => setRetryLandmark(e.target.value)}
                    maxLength={255}
                    aria-label="Type the landmark again (optional)"
                    placeholder="Type the landmark again (optional)"
                    className="rounded border border-warn-line bg-white px-2 py-1 text-xs text-ink placeholder:text-ink-muted focus:border-warn focus:outline-none"
                  />
                )}
                {hiddenNote && (
                  <input
                    type="text"
                    value={retryNote}
                    onChange={(e) => setRetryNote(e.target.value)}
                    maxLength={255}
                    aria-label="Type the delivery note again (optional)"
                    placeholder="Type the delivery note again (optional)"
                    className="rounded border border-warn-line bg-white px-2 py-1 text-xs text-ink placeholder:text-ink-muted focus:border-warn focus:outline-none"
                  />
                )}
              </div>
            )}
          </div>
        )}

        {actionError && (
          <div
            role="alert"
            className="mt-2 rounded-md border border-bad-line bg-bad-soft px-3 py-1.5 text-xs text-bad"
          >
            {actionError}
          </div>
        )}
      </div>

      <div
        ref={feedRef}
        onScroll={onFeedScroll}
        className="min-h-24 flex-1 space-y-4 overflow-y-auto overscroll-contain bg-canvas px-4 py-5 sm:px-5"
      >
        {detail.messages.length === 0 ? (
          <div className="py-12 text-center text-sm text-ink-muted">
            No messages recorded yet.
          </div>
        ) : (
          detail.messages.map((msg) => {
            const isInbound = msg.direction === "inbound";
            const isOps = !isInbound && msg.channel === "ops";
            const displayedBody =
              viewMode === "masked" ? msg.body_masked : msg.body_raw;

            return (
              <div
                key={msg.id}
                className={`flex flex-col ${isInbound ? "items-start" : "items-end"}`}
              >
                <div className="mb-1 flex items-center gap-2 text-xs text-ink-muted">
                  <span className="font-semibold text-ink">
                    {isInbound
                      ? "Customer"
                      : isOps
                        ? "Ops desk"
                        : "AI agent"}
                  </span>
                  {msg.channel.startsWith("voice") && (
                    <span>{formatLabel(CHANNEL_LABELS, msg.channel)}</span>
                  )}
                  <span className="tabular-nums">{formatTimestamp(msg.created_at)}</span>
                </div>

                <div
                  className={`max-w-[76ch] rounded-lg px-3.5 py-2.5 text-sm leading-relaxed text-pretty whitespace-pre-wrap sm:max-w-[80%] ${
                    isInbound
                      ? "bg-white text-ink"
                      : isOps
                        ? "bg-accent text-white"
                        : "bg-bubble text-ink"
                  }`}
                >
                  {displayedBody}
                </div>
                {msg.delivery && (
                  <p
                    className={`mt-1 text-xs ${
                      ["failed", "unknown"].includes(msg.delivery.status)
                        ? "font-medium text-bad-strong"
                        : "text-ink-muted"
                    }`}
                  >
                    {deliveryText(msg.delivery)}
                  </p>
                )}
              </div>
            );
          })
        )}
      </div>

      {/* Ops Write-back Panel (task 5.1 — shown only during HUMAN_TAKEOVER) */}
      {isHumanTakeover && !isOptedOut && (
        <div className="max-h-[55dvh] shrink-0 overflow-y-auto border-t border-rule bg-white px-4 py-3 sm:px-5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[13px] font-medium text-ink">
              Manual TMS booking
            </span>
            <button
              type="button"
              disabled={actionPending}
              onClick={() => {
                setWritebackOpen((open) => !open);
                setWbConfirming(false);
              }}
              className={
                writebackOpen
                  ? SECONDARY_BUTTON
                  : "inline-flex h-9 items-center gap-1.5 rounded-md bg-accent px-3 text-[13px] font-medium text-white hover:bg-accent-hover disabled:opacity-50"
              }
            >
              <CalendarCheck className="size-4" />
              <span>{writebackOpen ? "Hide form" : "Book outcome"}</span>
            </button>
          </div>

          {writebackOpen && (
            <div className="mt-2.5 space-y-2.5 rounded-md border border-rule bg-white p-3">
              <fieldset
                disabled={wbConfirming}
                className="grid grid-cols-1 gap-2 disabled:opacity-60 sm:grid-cols-3"
              >
                <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
                  <span>Action</span>
                  <select
                    value={wbAction}
                    onChange={(e) => {
                      setWbAction(e.target.value as AllowedAction);
                      setWbConfirming(false);
                    }}
                    className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink focus:border-accent focus:outline-none"
                  >
                    {actionOptions.map(([action, label]) => (
                      <option key={action} value={action}>
                        {label}
                      </option>
                    ))}
                  </select>
                </label>

                {wbAction === "reattempt" && (
                  <>
                    <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
                      <span>Date (IST)</span>
                      <select
                        value={wbDate}
                        onChange={(e) => setWbDate(e.target.value)}
                        className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink focus:border-accent focus:outline-none"
                      >
                        {reattemptDates.map((d) => (
                          <option key={d.value} value={d.value}>
                            {d.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
                      <span>Slot</span>
                      <select
                        value={wbSlot}
                        onChange={(e) => {
                          setWbSlot(
                            e.target.value as "morning" | "afternoon" | "evening",
                          );
                          setWbConfirming(false);
                        }}
                        className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink focus:border-accent focus:outline-none"
                      >
                        <option value="morning">Morning</option>
                        <option value="afternoon">Afternoon</option>
                        <option value="evening">Evening</option>
                      </select>
                    </label>
                    <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted sm:col-span-3">
                      <span>Note (optional, masked in logs)</span>
                      <input
                        type="text"
                        value={wbNote}
                        maxLength={255}
                        onChange={(e) => setWbNote(e.target.value)}
                        placeholder="Delivery note…"
                        className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none"
                      />
                    </label>
                  </>
                )}

                {wbAction === "address_update" && (
                  <>
                    <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted sm:col-span-2">
                      <span>Street address (line1)</span>
                      <input
                        type="text"
                        value={wbLine1}
                        maxLength={255}
                        onChange={(e) => {
                          setWbLine1(e.target.value);
                          setWbConfirming(false);
                        }}
                        placeholder="Flat / house, street"
                        className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none"
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
                      <span>Pincode (6 digits)</span>
                      <input
                        type="text"
                        inputMode="numeric"
                        maxLength={6}
                        value={wbPincode}
                        onChange={(e) => {
                          const pincode = e.target.value.replace(/\D/g, "").slice(0, 6);
                          const stored = detail.shipment.city || "";
                          setWbPincode(pincode);
                          if (pincode === (detail.shipment.pincode || "")) {
                            setWbCity((city) => city || stored);
                          } else if (wbPincode === (detail.shipment.pincode || "")) {
                            setWbCity((city) => (city === stored ? "" : city));
                          }
                          setWbConfirming(false);
                        }}
                        placeholder="411021"
                        className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] tabular-nums text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none"
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
                      <span>Landmark (optional)</span>
                      <input
                        type="text"
                        value={wbLandmark}
                        maxLength={255}
                        onChange={(e) => setWbLandmark(e.target.value)}
                        placeholder="Near…"
                        className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none"
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted">
                      <span>{newPincode ? "City (needed for a new pincode)" : "City (optional)"}</span>
                      <input
                        type="text"
                        value={wbCity}
                        maxLength={128}
                        onChange={(e) => setWbCity(e.target.value)}
                        placeholder="City"
                        className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink placeholder:text-ink-subtle focus:border-accent focus:outline-none"
                      />
                    </label>
                  </>
                )}

                {wbAction === "rto" && (
                  <label className="flex flex-col gap-1 text-xs font-medium text-ink-muted sm:col-span-2">
                    <span>Reason</span>
                    <input
                      type="text"
                      value={wbReason}
                      maxLength={255}
                      onChange={(e) => {
                        setWbReason(e.target.value);
                        setWbConfirming(false);
                      }}
                      placeholder="ops_confirmed"
                      className="rounded border border-rule bg-white px-2.5 py-2 text-[13px] text-ink focus:border-accent focus:outline-none"
                    />
                  </label>
                )}

                {wbAction === "prepaid" && (
                  <div className="flex items-end text-xs text-ink-muted sm:col-span-2">
                    Requests a prepaid payment link from TMS for {detail.awb}.
                  </div>
                )}
              </fieldset>

              {!wbConfirming ? (
                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setWritebackOpen(false)}
                    className="h-9 rounded-md border border-rule bg-white px-3 text-[13px] font-medium text-ink-muted hover:bg-rail"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    disabled={!writebackValid || actionPending}
                    onClick={() => setWbConfirming(true)}
                    className="h-9 rounded-md bg-accent px-3 text-[13px] font-medium text-white hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    Review booking
                  </button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-accent-line bg-accent-soft px-3 py-2 text-xs text-ink">
                  <span>
                    Confirm TMS write for <strong>{detail.awb}</strong>:{" "}
                    <strong>{writebackSummary}</strong>
                    <span
                      className={`mt-0.5 block ${wbOverReturn ? "font-medium text-bad" : "text-ink-muted"}`}
                    >
                      {wbOverReturn
                        ? "This parcel is being returned. Confirming may cancel the return."
                        : "Confirm only after the customer has agreed to this."}
                    </span>
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={actionPending}
                      onClick={() => {
                        setWbConfirming(false);
                        setWbOverReturn(false);
                      }}
                      className="h-9 rounded-md border border-rule bg-white px-3 text-[13px] font-medium text-ink-muted hover:bg-rail"
                    >
                      Back
                    </button>
                    <button
                      type="button"
                      disabled={actionPending}
                      onClick={() => void handleConfirmWriteback()}
                      className="h-9 rounded-md bg-accent px-3 text-[13px] font-medium text-white hover:bg-accent-hover disabled:opacity-45"
                    >
                      {actionPending
                        ? "Writing…"
                        : wbOverReturn
                          ? "Change it anyway"
                          : "Confirm & write to TMS"}
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {/* Composer */}
      <div className="shrink-0 border-t border-rule bg-white px-4 py-3 sm:px-5">
        {isOptedOut ? (
          <div className="flex items-center gap-2 text-xs text-bad">
            <ShieldOff className="size-4 shrink-0" />
            <span>
              Customer opted out. Outbound messages and voice calls are permanently
              blocked for this phone.
            </span>
          </div>
        ) : (
          <form onSubmit={handleReplySubmit} className="flex items-center gap-2">
            <input
              type="text"
              value={replyText}
              onChange={(e) => setReplyText(e.target.value)}
              disabled={actionPending}
              placeholder="Write a manual ops reply…"
              aria-label="Reply to the customer"
              className="h-10 min-w-0 flex-1 rounded-md border border-rule-strong bg-white px-3 text-base sm:text-sm text-ink placeholder:text-ink-muted focus:border-accent focus:bg-white focus:outline-none disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={!replyText.trim() || actionPending}
              className="inline-flex h-10 items-center gap-1.5 rounded-md bg-accent px-3.5 text-sm font-medium text-white hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Send className="size-3.5" />
              <span>Send</span>
            </button>
          </form>
        )}
        <p className="mt-1.5 text-xs text-ink-muted">
          {viewMode === "masked"
            ? "Showing the masked text that the AI sees."
            : "Showing the original text, which only the desk sees."}
        </p>
      </div>
    </div>
  );
}
