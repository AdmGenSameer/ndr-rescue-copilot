import { Activity } from "lucide-react";
import { formatTimestamp } from "../lib/format";
import type { TimelineEvent } from "../lib/types";

interface ShipmentTimelineProps {
  awb: string;
  events: TimelineEvent[];
}

function actorBadgeClass(actor: string): string {
  switch (actor) {
    case "tms":
      return "bg-emerald-50 text-emerald-700 border-emerald-200";
    case "voice_agent":
      return "bg-violet-50 text-violet-700 border-violet-200";
    case "ops":
      return "bg-orange-50 text-orange-700 border-orange-200";
    case "customer":
      return "bg-sky-50 text-sky-700 border-sky-200";
    case "agent":
      return "bg-slate-100 text-slate-800 border-slate-200";
    default:
      return "bg-slate-50 text-slate-600 border-slate-200";
  }
}

export function ShipmentTimeline({ awb, events }: ShipmentTimelineProps) {
  return (
    <div className="flex h-full flex-col overflow-hidden rounded-xl border border-[#E9ECEF] bg-white shadow-2xs">
      <div className="flex items-center justify-between border-b border-[#E9ECEF] bg-slate-50/70 px-4 py-3">
        <div className="flex items-center gap-2">
          <Activity className="h-4 w-4 text-slate-500" />
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-700">
            Audit Timeline
          </h3>
        </div>
        <span className="font-mono text-[11px] text-slate-500">{awb}</span>
      </div>

      <div className="flex-1 overflow-y-auto p-4">
        {events.length === 0 ? (
          <div className="py-8 text-center text-xs text-slate-500">
            No timeline events recorded.
          </div>
        ) : (
          <ol className="relative space-y-4 border-l border-slate-200 pl-4">
            {events.map((evt) => {
              const hasPayload =
                evt.payload_masked && Object.keys(evt.payload_masked).length > 0;
              return (
                <li key={evt.id} className="relative">
                  <span className="absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full border-2 border-white bg-slate-400" />
                  <div className="flex flex-wrap items-center justify-between gap-1.5">
                    <span className="text-xs font-semibold text-slate-900">
                      {evt.event_type}
                    </span>
                    <span
                      className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase ${actorBadgeClass(
                        evt.actor,
                      )}`}
                    >
                      {evt.actor}
                    </span>
                  </div>
                  <div className="mt-0.5 text-[11px] text-slate-400 tabular-nums">
                    {formatTimestamp(evt.created_at)}
                  </div>
                  {hasPayload && (
                    <pre className="mt-1.5 overflow-x-auto rounded-lg border border-slate-200 bg-slate-50 p-2 font-mono text-[11px] leading-relaxed text-slate-700">
                      {JSON.stringify(evt.payload_masked, null, 2)}
                    </pre>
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
