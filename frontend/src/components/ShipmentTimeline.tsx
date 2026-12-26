import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import {
  ACTOR_LABELS,
  EVENT_LABELS,
  formatLabel,
  formatTimestamp,
} from "../lib/format";
import type { TimelineEvent } from "../lib/types";

interface ShipmentTimelineProps {
  awb: string;
  events: TimelineEvent[];
}

function eventDotColor(eventType: string): string {
  if (["tms_write_succeeded", "outcome_confirmed"].includes(eventType)) return "bg-[#15803D]";
  if (["tms_write_failed", "ops_write_unknown", "opt_out", "needs_attention"].includes(eventType)) return "bg-[#B91C1C]";
  if (eventType === "guard_triggered" || eventType === "voice_escalated") {
    return "bg-[#B45309]";
  }
  if (eventType === "human_takeover" || eventType === "human_release") {
    return "bg-[#0F6E6E]";
  }
  return "bg-[#94A3B8]";
}

function formatPayloadValue(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return JSON.stringify(value);
}

export function ShipmentTimeline({ awb, events }: ShipmentTimelineProps) {
  const [expandedJsonIds, setExpandedJsonIds] = useState<Record<string, boolean>>({});

  const toggleJson = (id: string) => {
    setExpandedJsonIds((prev) => ({ ...prev, [id]: !prev[id] }));
  };

  return (
    <div className="flex h-full min-h-0 flex-col bg-white">
      <div className="flex items-center justify-between border-b border-[#E5E7EB] px-4 py-3">
        <span className="text-sm font-medium text-[#14181F]">Audit trail</span>
        <span className="font-mono text-[11px] text-[#7C8798]">{awb}</span>
      </div>

      <div className="flex-1 overflow-y-auto overscroll-contain px-4 py-4">
        {events.length === 0 ? (
          <div className="py-10 text-center text-xs text-[#7C8798]">
            No events recorded for this shipment.
          </div>
        ) : (
          <ol className="relative min-w-0 space-y-4 border-l border-[#E5E7EB] pl-4">
            {events.map((evt) => {
              const entries = evt.payload_masked
                ? Object.entries(evt.payload_masked).filter(
                    ([, v]) => v !== null && v !== undefined && v !== "",
                  )
                : [];
              const showJson = Boolean(expandedJsonIds[evt.id]);

              return (
                <li key={evt.id} className="relative min-w-0">
                  <span
                    className={`absolute -left-[20px] top-1.5 size-2 rounded-full ring-2 ring-white ${eventDotColor(
                      evt.event_type,
                    )}`}
                  />

                  <div className="flex min-w-0 items-baseline justify-between gap-2">
                    <span className="min-w-0 text-xs font-medium text-[#14181F]">
                      {formatLabel(EVENT_LABELS, evt.event_type)}
                    </span>
                    <span className="shrink-0 text-[11px] text-[#7C8798]">
                      {formatLabel(ACTOR_LABELS, evt.actor)}
                    </span>
                  </div>

                  <div className="mt-0.5 text-[11px] text-[#7C8798] tabular-nums">
                    {formatTimestamp(evt.created_at)}
                  </div>

                  {entries.length > 0 && (
                    <div className="mt-2 min-w-0 space-y-1 overflow-hidden rounded-md bg-[#F6F7F8] px-2.5 py-2">
                      {!showJson ? (
                        <dl className="min-w-0 space-y-1.5 text-[11px]">
                          {entries.map(([key, value]) => (
                            <div
                              key={key}
                              className="grid min-w-0 grid-cols-[auto_minmax(0,1fr)] items-baseline gap-x-3"
                            >
                              <dt className="whitespace-nowrap text-[#7C8798]">
                                {key.replace(/_/g, " ")}
                              </dt>
                              <dd className="min-w-0 break-all font-mono text-[#14181F]">
                                {formatPayloadValue(value)}
                              </dd>
                            </div>
                          ))}
                        </dl>
                      ) : (
                        <pre className="max-w-full overflow-x-auto font-mono text-[11px] leading-relaxed text-[#14181F]">
                          {JSON.stringify(evt.payload_masked, null, 2)}
                        </pre>
                      )}

                      <button
                        type="button"
                        onClick={() => toggleJson(evt.id)}
                        className="mt-1 inline-flex items-center gap-0.5 text-[10px] font-medium text-[#5A6577] hover:text-[#14181F]"
                      >
                        {showJson ? (
                          <ChevronDown className="size-3" />
                        ) : (
                          <ChevronRight className="size-3" />
                        )}
                        <span>{showJson ? "Summary" : "Raw JSON"}</span>
                      </button>
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        )}
      </div>
    </div>
  );
}
