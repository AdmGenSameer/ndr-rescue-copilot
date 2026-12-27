import { formatDurationSeconds, formatInr } from "../lib/format";
import type { MetricsResponse } from "../lib/types";

interface MetricsBarProps {
  metrics: MetricsResponse | null;
}

const TARGET_COST_INR = 10;

interface StatProps {
  label: string;
  value: string;
  hint?: string;
  /** Colour is kept for a number someone should act on. */
  warn?: boolean;
}

function Stat({ label, value, hint, warn = false }: StatProps) {
  return (
    <div className="shrink-0">
      <dt className="text-[13px] whitespace-nowrap text-ink-muted">{label}</dt>
      <dd className="mt-0.5 flex items-baseline gap-1.5 whitespace-nowrap tabular-nums">
        <span className={`text-base font-semibold ${warn ? "text-[#92400E]" : "text-ink"}`}>
          {value}
        </span>
        {hint && <span className="text-xs text-ink-muted">{hint}</span>}
      </dd>
    </div>
  );
}

const count = (value: number | undefined) => (value === undefined ? "—" : value.toLocaleString());

export function MetricsBar({ metrics }: MetricsBarProps) {
  const contacted = metrics?.contacted ?? 0;
  const resolved = metrics?.resolved ?? 0;
  const rescued = metrics?.rescued_count ?? 0;
  const rescuedPct = metrics?.rescued_pct ?? 0;
  const avgCost = metrics?.avg_cost_inr_per_rescue ?? 0;
  const ratesMissing = metrics !== null && !metrics.rates_configured;
  const overTarget = avgCost > TARGET_COST_INR;

  return (
    <section
      aria-label="Recovery metrics"
      className="flex flex-col gap-x-10 gap-y-3 border-b border-rule bg-white px-4 py-3 sm:px-5 lg:flex-row lg:items-center"
    >
      {/* The number the desk is judged on; the rest explains it. */}
      <div className="lg:w-72 lg:shrink-0">
        <p className="flex items-baseline gap-2 tabular-nums">
          <span className="text-3xl leading-none font-semibold text-accent">
            {contacted > 0 ? `${rescuedPct.toFixed(1)}%` : "—"}
          </span>
          <span className="text-sm text-ink">
            {contacted > 0
              ? `rescued, ${rescued.toLocaleString()} of ${contacted.toLocaleString()} orders`
              : metrics
                ? "No customers contacted yet"
                : "Loading"}
          </span>
        </p>
        <div aria-hidden="true" className="mt-2.5 h-1.5 overflow-hidden rounded-full bg-rule">
          <div
            className="h-full rounded-full bg-accent"
            style={{ width: `${Math.min(rescuedPct, 100)}%` }}
          />
        </div>
      </div>

      {/* Scrolls sideways on a phone, so the queue stays on the first screen. */}
      <dl
        tabIndex={0}
        className="-mx-4 flex gap-7 overflow-x-auto px-4 sm:-mx-5 sm:px-5 lg:mx-0 lg:min-w-0 lg:flex-1 lg:justify-between lg:px-0"
      >
        <Stat
          label="Resolved"
          value={count(metrics?.resolved)}
          hint={contacted > 0 ? `${Math.round((resolved / contacted) * 100)}%` : undefined}
        />
        <Stat label="Returned (RTO)" value={count(metrics?.rto_confirmed)} />
        <Stat label="Opted out" value={count(metrics?.opted_out)} />
        <Stat
          label="Median time to resolve"
          value={
            metrics && resolved > 0
              ? formatDurationSeconds(metrics.median_time_to_resolve_seconds)
              : "—"
          }
          hint="goal under 2h"
        />
        <Stat
          label="Cost per rescue"
          value={ratesMissing ? "Rates not set" : rescued > 0 ? formatInr(avgCost, 2) : "—"}
          hint={ratesMissing ? undefined : `goal under ₹${TARGET_COST_INR}`}
          warn={ratesMissing || overTarget}
        />
      </dl>
    </section>
  );
}
