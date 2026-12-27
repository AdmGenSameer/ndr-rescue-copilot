import { useState, type FormEvent } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Mic,
  MicOff,
  PhoneOff,
  Radio,
  Send,
  Wrench,
  X,
} from "lucide-react";
import { useVoiceCall } from "../lib/useVoiceCall";

interface VoiceCallModalProps {
  conversationId: string | null;
  awb?: string;
  brandName?: string;
  isOpen: boolean;
  onClose: () => void;
  onUnauthorized?: () => void;
}

export function VoiceCallModal({
  conversationId,
  awb,
  brandName,
  isOpen,
  onClose,
  onUnauthorized,
}: VoiceCallModalProps) {
  const [textInput, setTextInput] = useState("");
  const {
    status,
    micActive,
    micMuted,
    setMicMuted,
    micWarning,
    errorCode,
    errorMessage,
    transcripts,
    toolEvents,
    sendTextFallback,
    hangup,
  } = useVoiceCall(conversationId, isOpen, onUnauthorized);

  if (!isOpen || !conversationId) return null;

  const handleTextSubmit = (e: FormEvent) => {
    e.preventDefault();
    if (sendTextFallback(textInput)) {
      setTextInput("");
    }
  };

  const handleHangupAndClose = () => {
    hangup();
    onClose();
  };

  const statusBadge = () => {
    switch (status) {
      case "connected":
        return "bg-emerald-50 text-emerald-700 border-emerald-200";
      case "connecting":
        return "bg-amber-50 text-amber-700 border-amber-200";
      case "interrupted":
        return "bg-sky-50 text-sky-700 border-sky-200";
      case "error":
        return "bg-rose-50 text-rose-700 border-rose-200";
      default:
        return "bg-slate-100 text-slate-700 border-slate-200";
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Gemini Live Voice Call"
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/60 p-4 backdrop-blur-xs"
    >
      <div className="flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-200 bg-slate-900 px-5 py-4 text-white">
          <div className="flex items-center gap-3">
            <div className="flex h-9 w-9 items-center justify-center rounded-full bg-emerald-500/20 text-emerald-300">
              <Radio className="h-5 w-5" />
            </div>
            <div>
              <h2 className="text-sm font-semibold">
                Gemini Live Outbound Voice Bridge
              </h2>
              <p className="text-xs text-slate-300">
                {brandName ? `${brandName} · ` : ""}
                <span className="font-mono">{awb || conversationId}</span> · 16 kHz in /
                24 kHz out · audio is processed by Google
              </p>
            </div>
          </div>

          <button
            type="button"
            onClick={handleHangupAndClose}
            aria-label="Close voice modal"
            className="rounded-lg p-1.5 text-slate-300 hover:bg-slate-800 hover:text-white"
          >
            <X className="h-5 w-5" />
          </button>
        </div>

        {/* Status & Controls Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-5 py-3">
          <div className="flex items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold uppercase ${statusBadge()}`}
            >
              <span
                className={`h-2 w-2 rounded-full ${
                  status === "connected"
                    ? "animate-pulse bg-emerald-500"
                    : status === "error"
                      ? "bg-rose-500"
                      : "bg-slate-400"
                }`}
              />
              {status}
            </span>

            {micActive && (
              <span className="text-xs font-medium text-slate-600">
                {micMuted ? "Mic muted" : "Mic live (16 kHz PCM)"}
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={!micActive || status !== "connected"}
              onClick={() => setMicMuted((prev) => !prev)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {micMuted ? (
                <>
                  <MicOff className="h-3.5 w-3.5 text-rose-600" />
                  <span>Unmute</span>
                </>
              ) : (
                <>
                  <Mic className="h-3.5 w-3.5 text-emerald-600" />
                  <span>Mute</span>
                </>
              )}
            </button>

            <button
              type="button"
              onClick={handleHangupAndClose}
              className="inline-flex items-center gap-1.5 rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-rose-700"
            >
              <PhoneOff className="h-3.5 w-3.5" />
              <span>Hang Up</span>
            </button>
          </div>
        </div>

        {/* Notices */}
        {errorCode === "voice_not_configured" ? (
          <div className="m-4 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            <div className="flex items-start gap-2.5">
              <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-600" />
              <div>
                <p className="font-semibold">Voice Bridge Not Configured</p>
                <p className="mt-1 text-xs leading-relaxed text-amber-800">
                  {errorMessage ||
                    "Set GEMINI_API_KEY and VOICE_LIVE_MODEL in the backend environment to enable live Gemini Live audio sessions."}
                </p>
              </div>
            </div>
          </div>
        ) : errorMessage ? (
          <div className="m-4 rounded-xl border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700">
            <strong>Error ({errorCode || "voice"}): </strong>
            {errorMessage}
          </div>
        ) : null}

        {micWarning && (
          <div className="mx-5 mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            {micWarning}
          </div>
        )}

        {/* Tool Execution Chips */}
        {toolEvents.length > 0 && (
          <div className="border-b border-slate-200 bg-slate-50/60 px-5 py-2.5">
            <div className="mb-1.5 flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-slate-500">
              <Wrench className="h-3.5 w-3.5" />
              <span>Executed Voice Tools</span>
            </div>
            <div className="flex flex-wrap gap-2">
              {toolEvents.map((tool) => {
                const ok = tool.result.ok !== false;
                return (
                  <div
                    key={tool.id}
                    className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs ${
                      ok
                        ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                        : "border-rose-200 bg-rose-50 text-rose-800"
                    }`}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    <span className="font-mono font-semibold">{tool.name}</span>
                    {typeof tool.result.action === "string" && (
                      <span>→ {tool.result.action}</span>
                    )}
                    {typeof tool.result.error === "string" && (
                      <span>({tool.result.error})</span>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Live Transcripts */}
        <div className="flex-1 space-y-2.5 overflow-y-auto p-5">
          {transcripts.length === 0 ? (
            <div className="py-10 text-center text-xs text-slate-500">
              {status === "connected"
                ? "Connected — speak into your mic or send a text fallback turn below."
                : "Waiting for Gemini Live session transcript…"}
            </div>
          ) : (
            transcripts.map((t) => (
              <div
                key={t.id}
                className={`flex ${t.role === "customer" ? "justify-end" : "justify-start"}`}
              >
                <div
                  className={`max-w-[82%] rounded-xl border px-3.5 py-2 text-sm ${
                    t.role === "customer"
                      ? "border-sky-200 bg-sky-50 text-slate-900"
                      : "border-slate-200 bg-slate-50 text-slate-900"
                  }`}
                >
                  <div className="mb-0.5 flex items-center justify-between gap-3 text-[10px] font-semibold uppercase text-slate-500">
                    <span>{t.role === "customer" ? "Customer" : "AI Voice Agent"}</span>
                    <span className="tabular-nums">{t.timestamp}</span>
                  </div>
                  <p className="whitespace-pre-wrap">{t.text}</p>
                </div>
              </div>
            ))
          )}
        </div>

        {/* Text Fallback Input */}
        <form
          onSubmit={handleTextSubmit}
          className="flex items-center gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3"
        >
          <input
            type="text"
            value={textInput}
            onChange={(e) => setTextInput(e.target.value)}
            disabled={status !== "connected" && status !== "interrupted"}
            placeholder="Text fallback (sends JSON text turn without mic)…"
            className="flex-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 placeholder:text-slate-400 focus:border-slate-900 focus:outline-none disabled:opacity-50"
          />
          <button
            type="submit"
            disabled={
              !textInput.trim() || (status !== "connected" && status !== "interrupted")
            }
            className="inline-flex items-center gap-1.5 rounded-lg bg-slate-900 px-3.5 py-2 text-xs font-semibold text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
          >
            <Send className="h-3.5 w-3.5" />
            <span>Send Text</span>
          </button>
        </form>
      </div>
    </div>
  );
}
