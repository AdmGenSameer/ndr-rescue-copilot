import { useState, type FormEvent } from "react";
import {
  Bot,
  ExternalLink,
  Eye,
  EyeOff,
  PhoneCall,
  Send,
  ShieldCheck,
  ShieldOff,
  UserCheck,
} from "lucide-react";
import {
  formatInr,
  formatTimestamp,
  getStateBadgeClasses,
  isTerminalOrOptedOut,
} from "../lib/format";
import type { ConversationDetail } from "../lib/types";

interface ChatThreadProps {
  detail: ConversationDetail;
  onTakeover: () => Promise<void>;
  onRelease: () => Promise<void>;
  onSendReply: (text: string) => Promise<void>;
  onOpenVoiceModal: () => void;
  actionPending: boolean;
  actionError: string | null;
}

export function ChatThread({
  detail,
  onTakeover,
  onRelease,
  onSendReply,
  onOpenVoiceModal,
  actionPending,
  actionError,
}: ChatThreadProps) {
  const [viewMode, setViewMode] = useState<"masked" | "raw">("masked");
  const [replyText, setReplyText] = useState("");

  const isOptedOut = detail.opted_out || detail.state === "OPTED_OUT";
  const isHumanTakeover = detail.state === "HUMAN_TAKEOVER";
  const voiceDisabled =
    isTerminalOrOptedOut(detail.state, detail.opted_out) || isHumanTakeover;

  const handleReplySubmit = async (e: FormEvent) => {
    e.preventDefault();
    const cleaned = replyText.trim();
    if (!cleaned || isOptedOut || actionPending) return;
    await onSendReply(cleaned);
    setReplyText("");
  };

  return (
    <div className="flex h-full flex-col overflow-hidden rounded-xl border border-[#E9ECEF] bg-white shadow-2xs">
      {/* Detail Header */}
      <div className="border-b border-[#E9ECEF] bg-white p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="font-mono text-base font-bold text-slate-900">
                {detail.awb}
              </h2>
              <span
                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold ${getStateBadgeClasses(
                  detail.state,
                )}`}
              >
                {detail.state}
              </span>
              <span className="rounded-md bg-slate-100 px-2 py-0.5 text-xs font-medium uppercase text-slate-700">
                {detail.language}
              </span>
              {detail.final_action && (
                <span className="rounded-md bg-emerald-50 px-2 py-0.5 text-xs font-semibold text-emerald-700">
                  Outcome: {detail.final_action}
                </span>
              )}
            </div>

            <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-600">
              <span>
                Brand: <strong className="text-slate-900">{detail.brand_name}</strong>
              </span>
              <span>
                Reason: <strong className="text-slate-900">{detail.reason_code}</strong>
              </span>
              <span>
                Location:{" "}
                <strong className="text-slate-900">
                  {detail.shipment.city || "—"} ({detail.shipment.pincode || "—"})
                </strong>
              </span>
              <span>
                COD:{" "}
                <strong className="text-slate-900 tabular-nums">
                  {detail.shipment.cod_amount !== null
                    ? formatInr(detail.shipment.cod_amount, 2)
                    : detail.shipment.payment_mode}
                </strong>
              </span>
              <span>
                Cost:{" "}
                <strong className="text-slate-900 tabular-nums">
                  {formatInr(detail.estimated_cost_inr, 3)}
                </strong>{" "}
                ({detail.input_tokens + detail.output_tokens} tok, {detail.voice_seconds}s
                voice)
              </span>
            </div>

            {detail.shipment.courier_remark && (
              <p className="mt-1 text-xs text-slate-500">
                Courier remark: {detail.shipment.courier_remark}
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <a
              href={`/chat/${detail.id}`}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <ExternalLink className="h-3.5 w-3.5" />
              <span>Customer Chat</span>
            </a>

            {!isHumanTakeover ? (
              <button
                type="button"
                disabled={isOptedOut || actionPending}
                onClick={() => void onTakeover()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-orange-200 bg-orange-50 px-3 py-1.5 text-xs font-semibold text-orange-800 hover:bg-orange-100 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <UserCheck className="h-3.5 w-3.5" />
                <span>Take Over</span>
              </button>
            ) : (
              <button
                type="button"
                disabled={isOptedOut || actionPending}
                onClick={() => void onRelease()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-sky-200 bg-sky-50 px-3 py-1.5 text-xs font-semibold text-sky-800 hover:bg-sky-100 disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Bot className="h-3.5 w-3.5" />
                <span>Release to AI</span>
              </button>
            )}

            <button
              type="button"
              disabled={voiceDisabled || actionPending}
              onClick={onOpenVoiceModal}
              title={
                voiceDisabled
                  ? "Voice calls are disabled for opted-out, taken-over, or terminal conversations"
                  : "Start Gemini Live outbound voice call"
              }
              className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-semibold text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-45"
            >
              <PhoneCall className="h-3.5 w-3.5" />
              <span>Start AI Voice Call</span>
            </button>
          </div>
        </div>

        {/* Option A Masked vs Raw Toggle */}
        <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2">
          <div className="flex items-center gap-2 text-xs text-slate-600">
            <ShieldCheck className="h-4 w-4 text-emerald-600" />
            <span>
              {viewMode === "masked" ? (
                <>
                  <strong>Masked (LLM View)</strong> — Option A zero-PII redaction
                  verified (`body_masked`).
                </>
              ) : (
                <>
                  <strong>Raw (Ops View)</strong> — Full customer text (`body_raw`, never
                  sent to LLM).
                </>
              )}
            </span>
          </div>

          <div
            role="group"
            aria-label="Message view mode"
            className="inline-flex rounded-md border border-slate-200 bg-white p-0.5"
          >
            <button
              type="button"
              onClick={() => setViewMode("masked")}
              className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs font-medium transition ${
                viewMode === "masked"
                  ? "bg-slate-900 text-white"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <EyeOff className="h-3 w-3" />
              <span>Masked (LLM View)</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode("raw")}
              className={`inline-flex items-center gap-1 rounded px-2.5 py-1 text-xs font-medium transition ${
                viewMode === "raw"
                  ? "bg-slate-900 text-white"
                  : "text-slate-600 hover:text-slate-900"
              }`}
            >
              <Eye className="h-3 w-3" />
              <span>Raw (Ops View)</span>
            </button>
          </div>
        </div>

        {detail.pending_action && (
          <div className="mt-2 rounded-lg border border-sky-200 bg-sky-50 px-3 py-1.5 text-xs text-sky-900">
            <span className="font-semibold">Pending Confirmation: </span>
            <code className="font-mono text-[11px]">
              {JSON.stringify(detail.pending_action)}
            </code>
          </div>
        )}

        {actionError && (
          <div className="mt-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs text-rose-700">
            {actionError}
          </div>
        )}
      </div>

      {/* Messages Feed */}
      <div className="flex-1 space-y-3 overflow-y-auto bg-[#F8F9FA] p-4">
        {detail.messages.length === 0 ? (
          <div className="py-10 text-center text-xs text-slate-500">
            No messages recorded yet.
          </div>
        ) : (
          detail.messages.map((msg) => {
            const isInbound = msg.direction === "inbound";
            const displayedBody =
              viewMode === "masked" ? msg.body_masked : msg.body_raw;
            return (
              <div
                key={msg.id}
                className={`flex ${isInbound ? "justify-start" : "justify-end"}`}
              >
                <div
                  className={`max-w-[82%] rounded-xl border px-3.5 py-2.5 shadow-2xs ${
                    isInbound
                      ? "border-slate-200 bg-white text-slate-900"
                      : msg.channel === "ops"
                        ? "border-orange-200 bg-orange-50 text-slate-900"
                        : "border-slate-800 bg-slate-900 text-white"
                  }`}
                >
                  <div className="mb-1 flex items-center justify-between gap-4 text-[10px] opacity-75">
                    <span className="font-semibold uppercase tracking-wide">
                      {isInbound
                        ? `Customer (${msg.channel})`
                        : msg.channel === "ops"
                          ? "Ops Operator"
                          : `AI Agent (${msg.channel})`}
                    </span>
                    <span className="tabular-nums">{formatTimestamp(msg.created_at)}</span>
                  </div>
                  <p className="whitespace-pre-wrap text-sm leading-relaxed">
                    {displayedBody}
                  </p>
                </div>
              </div>
            );
          })
        )}
      </div>

      {/* Manual Ops Reply Composer */}
      <div className="border-t border-[#E9ECEF] bg-white p-3">
        {isOptedOut ? (
          <div className="flex items-center gap-2 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-medium text-rose-700">
            <ShieldOff className="h-4 w-4 shrink-0" />
            <span>
              Customer sent STOP / opted out. Outbound messages and voice calls are
              permanently blocked for this tenant + phone.
            </span>
          </div>
        ) : (
          <form onSubmit={handleReplySubmit} className="flex items-center gap-2">
            <input
              type="text"
              value={replyText}
              onChange={(e) => setReplyText(e.target.value)}
              disabled={actionPending}
              placeholder="Send manual Ops reply (persisted & scrubbed)…"
              className="flex-1 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:bg-white focus:outline-none disabled:opacity-60"
            />
            <button
              type="submit"
              disabled={!replyText.trim() || actionPending}
              className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Send className="h-4 w-4" />
              <span>Send</span>
            </button>
          </form>
        )}
      </div>
    </div>
  );
}
