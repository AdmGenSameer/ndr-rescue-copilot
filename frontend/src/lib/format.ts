import type { MessageDelivery } from "./types";

export function formatDurationSeconds(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds <= 0) {
    return "0m";
  }
  const rounded = Math.round(totalSeconds);
  if (rounded < 60) {
    return `${rounded}s`;
  }
  const hours = Math.floor(rounded / 3600);
  const minutes = Math.floor((rounded % 3600) / 60);
  if (hours === 0) {
    return `${minutes}m`;
  }
  return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`;
}

export function formatInr(amount: number, decimals = 2): string {
  const safe = Number.isFinite(amount) ? amount : 0;
  return `₹${safe.toFixed(decimals)}`;
}

export function formatTimestamp(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatTimeOnly(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** Time for today, date for anything older. */
export function formatQueueTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  if (d.toDateString() === new Date().toDateString()) return formatTimeOnly(iso);
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

export const LANGUAGE_LABELS: Record<string, string> = {
  en: "English",
  hi: "Hindi",
  hinglish: "Hinglish",
  ta: "Tamil",
};

export const REASON_LABELS: Record<string, string> = {
  CUSTOMER_NOT_REACHABLE: "Unreachable",
  ADDRESS_ISSUE: "Address issue",
  FUTURE_DELIVERY_REQUESTED: "Future slot",
  CUSTOMER_REFUSED: "Refused",
  COD_NOT_READY: "Cash not ready",
};

export const STATE_LABELS: Record<string, string> = {
  OPEN: "Open",
  AWAITING_REPLY: "Awaiting reply",
  AWAITING_CONFIRMATION: "Awaiting confirm",
  REMINDER_SENT: "Reminder sent",
  VOICE_ESCALATED: "Voice escalated",
  HUMAN_TAKEOVER: "Human takeover",
  RESOLVED: "Resolved",
  RTO_CONFIRMED: "RTO confirmed",
  OPTED_OUT: "Opted out",
  CLOSED_POLITE: "Closed politely",
};

export const ATTENTION_LABELS: Record<string, string> = {
  takeover: "With the desk",
  write_unknown: "TMS write not confirmed",
  write_rejected: "TMS rejected a change",
  flagged: "Flagged by the agent",
  silent: "Customer silent",
};

export const CHANNEL_LABELS: Record<string, string> = {
  whatsapp_web: "Web chat",
  whatsapp: "WhatsApp",
  telegram: "Telegram",
  voice: "Voice call",
  voice_live: "Voice call",
  eval: "Eval runner",
  ops: "Ops operator",
  chat: "Chat",
};

const DELIVERY_LABELS: Record<string, string> = {
  pending: "Waiting to retry",
  sending: "Sending",
  sent: "Sent",
  delivered: "Delivered",
  read: "Read",
  failed: "Not delivered",
  unknown: "Delivery not confirmed",
  skipped: "Not sent",
};

const DELIVERY_ERRORS: Record<string, string> = {
  window_closed: "24 hours have passed since the customer last wrote",
  recipient_not_allowed: "this number isn't on the allowed list",
  opted_out: "the customer opted out",
  no_answer: "no answer from the service",
  interrupted: "the server restarted while sending",
  connection: "couldn't reach the service",
};

/** One line for the desk, for example "Not delivered: 24 hours have passed ...". */
export function deliveryText(delivery: MessageDelivery): string {
  const label = DELIVERY_LABELS[delivery.status] ?? delivery.status;
  if (!delivery.error_code) return label;
  return `${label}: ${DELIVERY_ERRORS[delivery.error_code] ?? `error ${delivery.error_code}`}`;
}

export const ACTION_LABELS: Record<string, string> = {
  reattempt: "Re-attempt",
  address_update: "Address update",
  prepaid: "Switch to prepaid",
  rto: "Return to origin",
  opt_out: "Opted out",
};

export const EVENT_LABELS: Record<string, string> = {
  ndr_ingested: "NDR ingested",
  message_sent: "Message sent",
  message_received: "Message received",
  guard_triggered: "Safety guard triggered",
  needs_attention: "Needs attention",
  channel_connected: "Customer moved the chat to their app",
  pincode_checked: "Pincode checked",
  confirmation_requested: "Confirmation requested",
  tms_write_attempted: "TMS write attempted",
  tms_write_succeeded: "TMS write succeeded",
  tms_write_failed: "TMS write failed",
  reminder_sent: "Reminder sent",
  voice_escalated: "Escalated to voice",
  voice_call_started: "Voice call started",
  voice_call_ended: "Voice call ended",
  human_takeover: "Human takeover",
  human_release: "Released to AI",
  opt_out: "Customer opted out",
  outcome_confirmed: "Outcome confirmed",
  ops_write_unknown: "TMS write outcome unknown",
  ops_write_reconciled: "TMS write settled",
};

export const ACTOR_LABELS: Record<string, string> = {
  agent: "AI agent",
  voice_agent: "Voice agent",
  customer: "Customer",
  ops: "Ops",
  system: "System",
  tms: "TMS",
};

export const REASON_CODES = [
  "CUSTOMER_NOT_REACHABLE",
  "ADDRESS_ISSUE",
  "FUTURE_DELIVERY_REQUESTED",
  "CUSTOMER_REFUSED",
  "COD_NOT_READY",
] as const;

export const CONVERSATION_STATES = [
  "OPEN",
  "AWAITING_REPLY",
  "AWAITING_CONFIRMATION",
  "REMINDER_SENT",
  "VOICE_ESCALATED",
  "HUMAN_TAKEOVER",
  "RESOLVED",
  "RTO_CONFIRMED",
  "OPTED_OUT",
  "CLOSED_POLITE",
] as const;

export function formatLabel(map: Record<string, string>, key: string | null | undefined): string {
  if (!key) return "—";
  if (map[key]) return map[key];
  const cleaned = key.replace(/_/g, " ").trim();
  return cleaned ? cleaned.charAt(0).toUpperCase() + cleaned.slice(1).toLowerCase() : "—";
}

export function getStateDotColor(state: string): string {
  switch (state) {
    case "RESOLVED":
      return "bg-good";
    case "RTO_CONFIRMED":
      return "bg-warn";
    case "OPTED_OUT":
      return "bg-bad";
    case "HUMAN_TAKEOVER":
    case "VOICE_ESCALATED":
      return "bg-accent";
    case "AWAITING_CONFIRMATION":
    case "REMINDER_SENT":
      return "bg-ink-muted";
    case "CLOSED_POLITE":
      return "bg-ink-subtle";
    default:
      return "bg-ink-subtle";
  }
}

export function getStateTextColor(state: string): string {
  switch (state) {
    case "RESOLVED":
      return "text-good";
    case "RTO_CONFIRMED":
      return "text-warn";
    case "OPTED_OUT":
      return "text-bad";
    case "HUMAN_TAKEOVER":
    case "VOICE_ESCALATED":
      return "text-accent";
    default:
      return "text-ink-muted";
  }
}

export function isTerminalOrOptedOut(state: string, optedOut: boolean): boolean {
  if (optedOut) return true;
  return (
    state === "RESOLVED" ||
    state === "RTO_CONFIRMED" ||
    state === "OPTED_OUT" ||
    state === "CLOSED_POLITE"
  );
}
