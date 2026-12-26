import { formatDurationSeconds, formatInr } from "../lib/format";
import type { MetricsResponse } from "../lib/types";

interface MetricsBarProps {
  metrics: MetricsResponse | null;
  loading?: boolean;
}

const TARGET_COST_INR = 10;

interface StatCellProps {
  label: string;
  value: string;
  hint?: string;
  tone?: "default" | "good" | "warn" | "bad";
}

function StatCell({ label, value, hint, tone = "default" }: StatCellProps) {
  const valueClass =
    tone === "good"
      ? "text-[#15803D]"
      : tone === "warn"
        ? "text-[#B45309]"
        : tone === "bad"
          ? "text-[#B91C1C]"
          : "text-[#14181F]";

  return (
    <div className="min-w-0 px-4 py-3 first:pl-5 last:pr-5">
      <div className="truncate text-xs text-[#5A6577]">{label}</div>
      <div className="mt-1 flex items-baseline gap-2">
        <span className={`text-xl font-semibold tabular-nums ${valueClass}`}>
          {value}
        </span>
        {hint && (
          <span className="truncate text-xs text-[#7C8798] tabular-nums">
            {hint}
          </span>
        )}
      </div>
    </div>
  );
}

export function MetricsBar({ metrics, loading = false }: MetricsBarProps) {
  const empty = loading && !metrics;
  const contacted = metrics?.contacted ?? 0;
  const resolved = metrics?.resolved ?? 0;
  const rescuedPct = metrics?.rescued_pct ?? 0;
  const rescuedCount = metrics?.rescued_count ?? 0;
  const rtoConfirmed = metrics?.rto_confirmed ?? 0;
  const optedOut = metrics?.opted_out ?? 0;
  const medianSeconds = metrics?.median_time_to_resolve_seconds ?? 0;
  const avgCost = metrics?.avg_cost_inr_per_rescue ?? 0;
  const underBudget = avgCost <= TARGET_COST_INR;
  const ratesMissing = metrics !== null && metrics !== undefined && !metrics.rates_configured;

  return (
    <section
      aria-label="Recovery metrics"
      className="grid grid-cols-2 divide-x divide-y divide-[#E5E7EB] border-b border-[#E5E7EB] bg-white sm:grid-cols-4 lg:grid-cols-7 lg:divide-y-0"
    >
      <StatCell
        label="Contacted"
        value={empty ? "—" : contacted.toLocaleString()}
      />
      <StatCell
        label="Resolved"
        value={empty ? "—" : resolved.toLocaleString()}
        hint={
          empty || contacted === 0
            ? undefined
            : `${Math.round((resolved / contacted) * 100)}%`
        }
      />
      <StatCell
        label="Rescued"
        value={empty ? "—" : `${rescuedPct.toFixed(1)}%`}
        hint={empty ? undefined : `${rescuedCount}`}
        tone={rescuedPct > 0 ? "good" : "default"}
      />
      <StatCell
        label="RTO confirmed"
        value={empty ? "—" : rtoConfirmed.toLocaleString()}
        tone={rtoConfirmed > 0 ? "warn" : "default"}
      />
      <StatCell
        label="Opted out"
        value={empty ? "—" : optedOut.toLocaleString()}
        tone={optedOut > 0 ? "bad" : "default"}
      />
      <StatCell
        label="Median TTR"
        value={empty ? "—" : formatDurationSeconds(medianSeconds)}
        hint="target < 2h"
      />
      <StatCell
        label="Avg cost / rescue"
        value={empty ? "—" : ratesMissing ? "Rates not set" : formatInr(avgCost, 2)}
        hint={ratesMissing ? undefined : underBudget ? "< ₹10" : "> ₹10"}
        tone={ratesMissing || !underBudget ? "warn" : "good"}
      />
    </section>
  );
}
