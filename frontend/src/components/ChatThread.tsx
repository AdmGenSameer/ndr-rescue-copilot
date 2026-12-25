import { useState, type FormEvent } from "react";
import {
  Activity,
  Bot,
  Check,
  Copy,
  ExternalLink,
  Link2,
  PhoneCall,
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
import type { ConversationDetail } from "../lib/types";

interface ChatThreadProps {
  detail: ConversationDetail;
  onTakeover: () => Promise<void>;
  onRelease: () => Promise<void>;
  onSendReply: (text: string) => Promise<void>;
  onOpenVoiceModal: () => void;
  onShowAuditTab?: () => void;
  actionPending: boolean;
  actionError: string | null;
}

export function ChatThread({
  detail,
  onTakeover,
  onRelease,
  onSendReply,
  onOpenVoiceModal,
  onShowAuditTab,
  actionPending,
  actionError,
}: ChatThreadProps) {
  const [viewMode, setViewMode] = useState<"masked" | "raw">("masked");
  const [replyText, setReplyText] = useState("");
  const [copiedId, setCopiedId] = useState(false);
  const [copiedLink, setCopiedLink] = useState(false);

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
    await onSendReply(cleaned);
    setReplyText("");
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
              title={
                voiceDisabled
                  ? "Voice calls are disabled for opted-out, taken-over, or closed conversations"
                  : "Start Gemini Live outbound voice call"
              }
              className="inline-flex h-8 items-center gap-1.5 rounded-md border border-transparent bg-[#0F6E6E] px-2.5 text-xs font-medium text-white transition-colors hover:bg-[#0B5656] disabled:cursor-not-allowed disabled:border-[#E5E7EB] disabled:bg-[#F6F7F8] disabled:text-[#94A3B8]"
            >
              <PhoneCall className="size-3.5" />
              <span>Voice call</span>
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

        {detail.pending_action && (
          <div className="mt-2 rounded-md border border-[#E5E7EB] bg-[#F6F7F8] px-3 py-1.5 text-xs text-[#14181F]">
            <span className="font-medium">Pending confirmation: </span>
            <span className="text-[#5A6577]">
              {Object.entries(detail.pending_action)
                .filter(([, v]) => v !== null && v !== undefined && v !== "")
                .map(([k, v]) => `${k.replace(/_/g, " ")}: ${String(v)}`)
                .join(", ")}
            </span>
          </div>
        )}

        {actionError && (
          <div className="mt-2 rounded-md border border-[#FECACA] bg-[#FEF2F2] px-3 py-1.5 text-xs text-[#B91C1C]">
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
