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

export const LANGUAGE_LABELS: Record<string, string> = {
  en: "English",
  hi: "Hindi",
  hinglish: "Hinglish",
  ta: "Tamil",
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

export function getStateBadgeClasses(state: string): string {
  switch (state) {
    case "RESOLVED":
      return "bg-emerald-50 text-emerald-700 border-emerald-200";
    case "RTO_CONFIRMED":
      return "bg-amber-50 text-amber-800 border-amber-200";
    case "OPTED_OUT":
      return "bg-rose-50 text-rose-700 border-rose-200";
    case "CLOSED_POLITE":
      return "bg-slate-100 text-slate-700 border-slate-300";
    case "VOICE_ESCALATED":
      return "bg-violet-50 text-violet-700 border-violet-200";
    case "HUMAN_TAKEOVER":
      return "bg-orange-50 text-orange-700 border-orange-200";
    case "AWAITING_CONFIRMATION":
      return "bg-sky-50 text-sky-700 border-sky-200";
    case "REMINDER_SENT":
      return "bg-indigo-50 text-indigo-700 border-indigo-200";
    default:
      return "bg-blue-50 text-blue-700 border-blue-200";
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
