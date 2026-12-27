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
import {
  ACTION_LABELS,
  CHANNEL_LABELS,
  LANGUAGE_LABELS,
  REASON_LABELS,
  STATE_LABELS,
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

/** Today to +3 days in IST, without Sundays: the only dates the TMS accepts. */
function istReattemptDates(): { value: string; label: string }[] {
  const istNow = Date.now() + 5.5 * 60 * 60 * 1000;
  return [0, 1, 2, 3]
    .map((offset) => ({ offset, day: new Date(istNow + offset * 24 * 60 * 60 * 1000) }))
    .filter(({ day }) => day.getUTCDay() !== 0)
    .map(({ offset, day }) => {
      const label = day.toLocaleDateString("en-IN", {
        weekday: "short",
        day: "numeric",
        month: "short",
        timeZone: "UTC",
      });
      return {
        value: day.toISOString().slice(0, 10),
        label: offset === 0 ? `Today, ${label}` : label,
      };
    });
}

function formatPending(pending: Record<string, unknown>): string {
  return Object.entries(pending)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => {
      const value = typeof v === "object" ? `(${formatPending(v as Record<string, unknown>)})` : v;
      return `${k.replace(/_/g, " ")}: ${String(value)}`;
    })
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

  const writebackValid =
    wbAction === "prepaid" ||
    wbAction === "rto" ||
    (wbAction === "reattempt" && reattemptDates.some((d) => d.value === wbDate)) ||
    (wbAction === "address_update" &&
      wbLine1.trim().length > 0 &&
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
      {/* Clean Two-Line Thread Header */}
      <div className="border-b border-[#E5E7EB] px-5 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-2.5">
            <h2 className="font-mono text-sm font-semibold text-[#14181F]">
              {detail.awb}
            </h2>
            <button
              type="button"
              onClick={() => void handleCopyText(detail.id, "id")}
              title={`Copy conversation UUID: ${detail.id}`}
              aria-label={`Copy conversation UUID ${detail.id}`}
              className="inline-flex items-center gap-1 rounded border border-[#E5E7EB] bg-[#F6F7F8] px-1.5 py-0.5 font-mono text-[11px] text-[#5A6577] transition-colors hover:border-[#CBD5E1] hover:text-[#14181F]"
            >
              <span>{copiedId ? "Copied" : `${detail.id.slice(0, 8)}…`}</span>
              {copiedId ? (
                <Check className="size-3 text-[#0F6E6E]" />
              ) : (
                <Copy className="size-3" />
              )}
            </button>
            <span
              className={`inline-flex items-center gap-1.5 text-xs font-medium ${getStateTextColor(
                detail.state,
              )}`}
            >
              <span
                className={`size-1.5 rounded-full ${getStateDotColor(detail.state)}`}
              />
              {stateLabel}
            </span>
            {showOutcomeBadge && outcomeLabel && (
              <span className="rounded bg-[#EEF6F6] px-1.5 py-0.5 text-[11px] font-medium text-[#0F6E6E]">
                {outcomeLabel}
              </span>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() =>
                void handleCopyText(
                  `${window.location.origin}/chat/${detail.id}`,
                  "link",
                )
              }
              aria-label="Copy customer chat link"
              title={copiedLink ? "Chat link copied" : "Copy customer chat link"}
              className="inline-flex size-8 items-center justify-center rounded-md border border-[#E5E7EB] text-[#5A6577] hover:bg-[#F6F7F8] hover:text-[#14181F]"
            >
              {copiedLink ? (
                <Check className="size-3.5 text-[#0F6E6E]" />
              ) : (
                <Link2 className="size-3.5" />
              )}
            </button>
            <a
              href={`/chat/${detail.id}`}
              target="_blank"
              rel="noreferrer"
              aria-label="Open customer chat in new tab"
              title="Open customer chat"
              className="inline-flex size-8 items-center justify-center rounded-md border border-[#E5E7EB] text-[#5A6577] hover:bg-[#F6F7F8] hover:text-[#14181F]"
            >
              <ExternalLink className="size-3.5" />
            </a>

            {onShowAuditTab && (
              <button
                type="button"
                onClick={onShowAuditTab}
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E5E7EB] px-2.5 text-xs font-medium text-[#5A6577] hover:bg-[#F6F7F8] hover:text-[#14181F] xl:hidden"
              >
                <Activity className="size-3.5" />
                <span>Audit ({detail.timeline_events.length})</span>
              </button>
            )}

            {!isHumanTakeover ? (
              <button
                type="button"
                disabled={isOptedOut || actionPending}
                onClick={() => void onTakeover()}
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 text-xs font-medium text-[#14181F] hover:bg-[#F6F7F8] disabled:cursor-not-allowed disabled:opacity-45"
              >
                <UserCheck className="size-3.5 text-[#5A6577]" />
                <span>Take over</span>
              </button>
            ) : (
              <button
                type="button"
                disabled={isOptedOut || actionPending}
                onClick={() => void onRelease()}
                className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#0F6E6E] bg-[#EEF6F6] px-2.5 text-xs font-medium text-[#0F6E6E] hover:bg-[#E1F0F0] disabled:cursor-not-allowed disabled:opacity-45"
              >
                <Bot className="size-3.5" />
                <span>Release to AI</span>
              </button>
            )}

            <button
              type="button"
              disabled={voiceDisabled || actionPending}
              onClick={onOpenVoiceModal}
              title="Speak to the voice agent yourself. The customer can't answer meanwhile."
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 text-xs font-medium text-[#14181F] hover:bg-[#F6F7F8] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <span>Test call</span>
            </button>

            <button
              type="button"
              disabled={voiceDisabled || actionPending || detail.state === "VOICE_ESCALATED"}
              onClick={onRingCustomer}
              title={
                voiceDisabled
                  ? "Voice calls are disabled for opted-out, taken-over, or closed conversations"
                  : "Ring the customer's chat page"
              }
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-transparent bg-[#0F6E6E] px-2.5 text-xs font-medium text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:border-[#E5E7EB] disabled:bg-[#F6F7F8] disabled:text-[#94A3B8]"
            >
              <PhoneCall className="size-3.5" />
              <span>{detail.state === "VOICE_ESCALATED" ? "Waiting for customer" : "Ring customer"}</span>
            </button>
          </div>
        </div>

        {/* Quiet Metadata + Inline Masked/Raw Switch */}
        <div className="mt-2 flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5 text-xs text-[#5A6577] sm:flex-nowrap">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2.5 gap-y-0.5 sm:flex-nowrap sm:overflow-hidden">
            <span className="shrink-0 font-medium text-[#14181F]">{detail.brand_name}</span>
            <span className="shrink-0">{formatLabel(REASON_LABELS, detail.reason_code)}</span>
            <span className="shrink-0">{formatLabel(LANGUAGE_LABELS, detail.language)}</span>
            <span className="shrink-0 tabular-nums">
              {detail.shipment.cod_amount !== null
                ? `${formatInr(detail.shipment.cod_amount, 0)} COD`
                : detail.shipment.payment_mode}
            </span>
            <span
              title={`${detail.shipment.city || "—"} (${detail.shipment.pincode || "—"}) — ${detail.input_tokens + detail.output_tokens} tok, ${detail.voice_seconds}s voice`}
              className="truncate tabular-nums text-[#7C8798]"
            >
              {detail.shipment.city || "—"} ({detail.shipment.pincode || "—"}) ·{" "}
              {formatInr(detail.estimated_cost_inr, 3)}
            </span>
          </div>

          <div
            role="group"
            aria-label="Message privacy view"
            className="inline-flex shrink-0 rounded-md border border-[#E5E7EB] bg-[#F6F7F8] p-0.5 text-[11px] font-medium"
          >
            <button
              type="button"
              onClick={() => setViewMode("masked")}
              className={`rounded-[4px] px-2 py-0.5 transition-colors ${
                viewMode === "masked"
                  ? "bg-white text-[#14181F] shadow-2xs"
                  : "text-[#5A6577] hover:text-[#14181F]"
              }`}
            >
              Masked
            </button>
            <button
              type="button"
              onClick={() => setViewMode("raw")}
              className={`rounded-[4px] px-2 py-0.5 transition-colors ${
                viewMode === "raw"
                  ? "bg-white text-[#14181F] shadow-2xs"
                  : "text-[#5A6577] hover:text-[#14181F]"
              }`}
            >
              Raw
            </button>
          </div>
        </div>

        {detail.pending_action && !pendingReconcile && (
          <div className="mt-2 rounded-md border border-[#E5E7EB] bg-[#F6F7F8] px-3 py-1.5 text-xs text-[#14181F]">
            <span className="font-medium">Pending confirmation: </span>
            <span className="text-[#5A6577]">
              {formatPending(detail.pending_action)}
            </span>
          </div>
        )}

        {rejectedAction !== null && (
          <div className="mt-2 flex items-start gap-1.5 rounded-md border border-[#FECACA] bg-[#FEF2F2] px-3 py-2 text-xs text-[#B91C1C]">
            <AlertTriangle className="mt-px size-3.5 shrink-0" />
            <span>
              The TMS rejected this change ({formatLabel(ACTION_LABELS, rejectedAction)}). Nothing
              was saved; {isHumanTakeover ? "book" : "take over and book"} a different outcome.
            </span>
          </div>
        )}

        {unknownWrite && (
          <div className="mt-2 rounded-md border border-[#FDE68A] bg-[#FFFBEB] px-3 py-2 text-xs text-[#92400E]">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                <AlertTriangle className="size-3.5 shrink-0 text-[#B45309]" />
                <span className="font-medium">
                  Not confirmed by the TMS: {formatLabel(ACTION_LABELS, unknownWriteAction)}
                </span>
                <span title={unknownWrite.idempotency_key} className="text-[#B45309]">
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
                className="inline-flex h-7 items-center gap-1 rounded-md border border-[#D97706] bg-white px-2.5 text-[11px] font-medium text-[#92400E] hover:bg-[#FEF3C7] disabled:cursor-not-allowed disabled:opacity-50"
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
                    className="rounded border border-[#FCD34D] bg-white px-2 py-1 text-xs text-[#14181F] placeholder:text-[#7C8798] focus:border-[#D97706] focus:outline-none"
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
                    className="rounded border border-[#FCD34D] bg-white px-2 py-1 text-xs text-[#14181F] placeholder:text-[#7C8798] focus:border-[#D97706] focus:outline-none"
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
                    className="rounded border border-[#FCD34D] bg-white px-2 py-1 text-xs text-[#14181F] placeholder:text-[#7C8798] focus:border-[#D97706] focus:outline-none"
                  />
                )}
              </div>
            )}
          </div>
        )}

        {actionError && (
          <div
            role="alert"
            className="mt-2 rounded-md border border-[#FECACA] bg-[#FEF2F2] px-3 py-1.5 text-xs text-[#B91C1C]"
          >
            {actionError}
          </div>
        )}
      </div>

      {/* Airy Conversation Feed */}
      <div className="flex-1 space-y-4 overflow-y-auto overscroll-contain bg-[#FAFBFC] px-5 py-5">
        {detail.messages.length === 0 ? (
          <div className="py-12 text-center text-sm text-[#7C8798]">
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
                <div className="mb-1 flex items-center gap-2 text-[11px] text-[#7C8798]">
                  <span className="font-medium text-[#5A6577]">
                    {isInbound
                      ? "Customer"
                      : isOps
                        ? "Ops operator"
                        : "AI agent"}
                  </span>
                  <span>{formatLabel(CHANNEL_LABELS, msg.channel)}</span>
                  <span className="tabular-nums">{formatTimestamp(msg.created_at)}</span>
                </div>

                <div
                  className={`max-w-[76ch] rounded-lg px-3.5 py-2.5 text-sm leading-relaxed text-pretty whitespace-pre-wrap sm:max-w-[80%] ${
                    isInbound
                      ? "border border-[#E5E7EB] bg-white text-[#14181F]"
                      : isOps
                        ? "bg-[#0F6E6E] text-white"
                        : "border border-[#CDE3E3] bg-[#EEF6F6] text-[#14181F]"
                  }`}
                >
                  {displayedBody}
                </div>
              </div>
            );
          })
        )}
      </div>

      {/* Ops Write-back Panel (task 5.1 — shown only during HUMAN_TAKEOVER) */}
      {isHumanTakeover && !isOptedOut && (
        <div className="border-t border-[#E5E7EB] bg-[#F6F7F8] px-5 py-2.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-[#14181F]">
              Manual TMS booking
            </span>
            <button
              type="button"
              disabled={actionPending}
              onClick={() => {
                setWritebackOpen((open) => !open);
                setWbConfirming(false);
              }}
              className="inline-flex h-7 items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 text-xs font-medium text-[#0F6E6E] hover:bg-[#EEF6F6] disabled:opacity-50"
            >
              <CalendarCheck className="size-3.5" />
              <span>{writebackOpen ? "Hide form" : "Book outcome"}</span>
            </button>
          </div>

          {writebackOpen && (
            <div className="mt-2.5 space-y-2.5 rounded-md border border-[#E5E7EB] bg-white p-3">
              <fieldset
                disabled={wbConfirming}
                className="grid grid-cols-1 gap-2 disabled:opacity-60 sm:grid-cols-3"
              >
                <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577]">
                  <span>Action</span>
                  <select
                    value={wbAction}
                    onChange={(e) => {
                      setWbAction(e.target.value as AllowedAction);
                      setWbConfirming(false);
                    }}
                    className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] focus:border-[#0F6E6E] focus:outline-none"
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
                    <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577]">
                      <span>Date (IST)</span>
                      <select
                        value={wbDate}
                        onChange={(e) => setWbDate(e.target.value)}
                        className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] focus:border-[#0F6E6E] focus:outline-none"
                      >
                        {reattemptDates.map((d) => (
                          <option key={d.value} value={d.value}>
                            {d.label}
                          </option>
                        ))}
                      </select>
                    </label>
                    <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577]">
                      <span>Slot</span>
                      <select
                        value={wbSlot}
                        onChange={(e) => {
                          setWbSlot(
                            e.target.value as "morning" | "afternoon" | "evening",
                          );
                          setWbConfirming(false);
                        }}
                        className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] focus:border-[#0F6E6E] focus:outline-none"
                      >
                        <option value="morning">Morning</option>
                        <option value="afternoon">Afternoon</option>
                        <option value="evening">Evening</option>
                      </select>
                    </label>
                    <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577] sm:col-span-3">
                      <span>Note (optional, masked in logs)</span>
                      <input
                        type="text"
                        value={wbNote}
                        maxLength={255}
                        onChange={(e) => setWbNote(e.target.value)}
                        placeholder="Delivery note…"
                        className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] placeholder:text-[#9CA3AF] focus:border-[#0F6E6E] focus:outline-none"
                      />
                    </label>
                  </>
                )}

                {wbAction === "address_update" && (
                  <>
                    <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577] sm:col-span-2">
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
                        className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] placeholder:text-[#9CA3AF] focus:border-[#0F6E6E] focus:outline-none"
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577]">
                      <span>Pincode (6 digits)</span>
                      <input
                        type="text"
                        inputMode="numeric"
                        maxLength={6}
                        value={wbPincode}
                        onChange={(e) => {
                          setWbPincode(e.target.value.replace(/\D/g, "").slice(0, 6));
                          setWbConfirming(false);
                        }}
                        placeholder="411021"
                        className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 font-mono text-xs text-[#14181F] placeholder:text-[#9CA3AF] focus:border-[#0F6E6E] focus:outline-none"
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577]">
                      <span>Landmark (optional)</span>
                      <input
                        type="text"
                        value={wbLandmark}
                        maxLength={255}
                        onChange={(e) => setWbLandmark(e.target.value)}
                        placeholder="Near…"
                        className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] placeholder:text-[#9CA3AF] focus:border-[#0F6E6E] focus:outline-none"
                      />
                    </label>
                    <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577]">
                      <span>City (optional)</span>
                      <input
                        type="text"
                        value={wbCity}
                        maxLength={128}
                        onChange={(e) => setWbCity(e.target.value)}
                        placeholder="City"
                        className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] placeholder:text-[#9CA3AF] focus:border-[#0F6E6E] focus:outline-none"
                      />
                    </label>
                  </>
                )}

                {wbAction === "rto" && (
                  <label className="flex flex-col gap-1 text-[11px] font-medium text-[#5A6577] sm:col-span-2">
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
                      className="rounded border border-[#E5E7EB] bg-white px-2 py-1.5 text-xs text-[#14181F] focus:border-[#0F6E6E] focus:outline-none"
                    />
                  </label>
                )}

                {wbAction === "prepaid" && (
                  <div className="flex items-end text-xs text-[#5A6577] sm:col-span-2">
                    Requests a prepaid payment link from TMS for {detail.awb}.
                  </div>
                )}
              </fieldset>

              {!wbConfirming ? (
                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    onClick={() => setWritebackOpen(false)}
                    className="h-7 rounded-md border border-[#E5E7EB] bg-white px-2.5 text-xs font-medium text-[#5A6577] hover:bg-[#F6F7F8]"
                  >
                    Cancel
                  </button>
                  <button
                    type="button"
                    disabled={!writebackValid || actionPending}
                    onClick={() => setWbConfirming(true)}
                    className="h-7 rounded-md bg-[#0F6E6E] px-3 text-xs font-medium text-white hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-45"
                  >
                    Review booking
                  </button>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[#CDE3E3] bg-[#EEF6F6] px-3 py-2 text-xs text-[#14181F]">
                  <span>
                    Confirm TMS write for <strong className="font-mono">{detail.awb}</strong>:{" "}
                    <strong>{writebackSummary}</strong>
                    <span
                      className={`mt-0.5 block ${wbOverReturn ? "font-medium text-[#B91C1C]" : "text-[#5A6577]"}`}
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
                      className="h-7 rounded-md border border-[#E5E7EB] bg-white px-2.5 text-xs font-medium text-[#5A6577] hover:bg-[#F6F7F8]"
                    >
                      Back
                    </button>
                    <button
                      type="button"
                      disabled={actionPending}
                      onClick={() => void handleConfirmWriteback()}
                      className="h-7 rounded-md bg-[#0F6E6E] px-3 text-xs font-medium text-white hover:bg-[#0B5656] disabled:opacity-45"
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
      <div className="border-t border-[#E5E7EB] bg-white px-5 py-3">
        {isOptedOut ? (
          <div className="flex items-center gap-2 text-xs text-[#B91C1C]">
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
              className="flex-1 rounded-md border border-[#E5E7EB] bg-[#F6F7F8] px-3 py-2 text-sm text-[#14181F] placeholder:text-[#7C8798] focus:border-[#0F6E6E] focus:bg-white focus:outline-none disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={!replyText.trim() || actionPending}
              className="inline-flex h-9 items-center gap-1.5 rounded-md bg-[#0F6E6E] px-3.5 text-sm font-medium text-white hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:opacity-45"
            >
              <Send className="size-3.5" />
              <span>Send</span>
            </button>
          </form>
        )}
        <div className="mt-1.5 flex items-center justify-between text-[11px] text-[#7C8798]">
          <span>
            {viewMode === "masked"
              ? "Showing redacted text sent to AI."
              : "Showing original text visible only to ops."}
          </span>
          {detail.shipment.courier_remark && (
            <span className="truncate pl-4">
              Courier note: {detail.shipment.courier_remark}
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
