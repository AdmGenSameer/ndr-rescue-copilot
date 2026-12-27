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
    <div className="shrink-0 px-4 py-2.5 lg:min-w-0 lg:shrink lg:py-3">
      <dt className="text-xs whitespace-nowrap text-ink-muted">{label}</dt>
      <dd className="mt-0.5 flex items-baseline gap-1.5 whitespace-nowrap tabular-nums">
        <span
          className={`text-lg font-semibold lg:text-xl ${warn ? "text-[#92400E]" : "text-ink"}`}
        >
          {value}
        </span>
        {hint && <span className="truncate text-xs text-ink-muted">{hint}</span>}
      </dd>
    </div>
  );
}

const count = (value: number | undefined) => (value === undefined ? "—" : value.toLocaleString());

export function MetricsBar({ metrics }: MetricsBarProps) {
  const contacted = metrics?.contacted ?? 0;
  const resolved = metrics?.resolved ?? 0;
  const rescued = metrics?.rescued_count ?? 0;
  const avgCost = metrics?.avg_cost_inr_per_rescue ?? 0;
  const ratesMissing = metrics !== null && !metrics.rates_configured;
  const overTarget = avgCost > TARGET_COST_INR;

  return (
    <section aria-label="Recovery metrics" className="border-b border-rule bg-white">
      {/* One row that scrolls sideways on a phone, so the queue stays on the first screen. */}
      <dl
        tabIndex={0}
        className="flex divide-x divide-rule overflow-x-auto focus-visible:-outline-offset-2 lg:grid lg:grid-cols-[repeat(5,minmax(0,1fr))_minmax(0,1.35fr)_minmax(0,1.35fr)] lg:overflow-visible"
      >
        <Stat
          label="Rescued"
          value={contacted > 0 && metrics ? `${metrics.rescued_pct.toFixed(1)}%` : "—"}
          hint={rescued > 0 ? `${rescued.toLocaleString()} orders` : undefined}
        />
        <Stat label="Contacted" value={count(metrics?.contacted)} />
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
