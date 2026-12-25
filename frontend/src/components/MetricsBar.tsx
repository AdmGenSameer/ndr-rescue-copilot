import {
  CheckCircle2,
  Clock,
  IndianRupee,
  PackageCheck,
  RotateCcw,
  ShieldOff,
  Users,
  AlertTriangle,
} from "lucide-react";
import { formatDurationSeconds, formatInr } from "../lib/format";
import type { MetricsResponse } from "../lib/types";

interface MetricsBarProps {
  metrics: MetricsResponse | null;
  includeEval: boolean;
  onToggleIncludeEval: (next: boolean) => void;
  loading?: boolean;
}

const TARGET_COST_INR = 10;

export function MetricsBar({
  metrics,
  includeEval,
  onToggleIncludeEval,
  loading = false,
}: MetricsBarProps) {
  const contacted = metrics?.contacted ?? 0;
  const resolved = metrics?.resolved ?? 0;
  const rescuedPct = metrics?.rescued_pct ?? 0;
  const rescuedCount = metrics?.rescued_count ?? 0;
  const rtoConfirmed = metrics?.rto_confirmed ?? 0;
  const optedOut = metrics?.opted_out ?? 0;
  const medianSeconds = metrics?.median_time_to_resolve_seconds ?? 0;
  const avgCost = metrics?.avg_cost_inr_per_rescue ?? 0;
  const underBudget = avgCost <= TARGET_COST_INR;

  return (
    <section aria-label="NDR Recovery KPIs" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
            Live Recovery Metrics
          </h2>
        </div>

        <label className="inline-flex cursor-pointer items-center gap-2 rounded-lg border border-[#E9ECEF] bg-white px-3 py-1.5 text-xs font-medium text-slate-700 shadow-2xs">
          <input
            type="checkbox"
            checked={includeEval}
            onChange={(e) => onToggleIncludeEval(e.target.checked)}
            className="h-3.5 w-3.5 rounded border-slate-300 text-slate-900 focus:ring-slate-900"
          />
          <span>Include Eval Runs</span>
        </label>
      </div>

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-7">
        {/* Contacted */}
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span>Contacted</span>
            <Users className="h-4 w-4 text-slate-400" />
          </div>
          <div className="mt-2 text-2xl font-bold tracking-tight text-slate-900 tabular-nums">
            {loading && !metrics ? "—" : contacted.toLocaleString()}
          </div>
          <div className="mt-1 text-xs text-slate-500">Total NDR threads</div>
        </div>

        {/* Resolved */}
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span>Resolved</span>
            <PackageCheck className="h-4 w-4 text-slate-400" />
          </div>
          <div className="mt-2 text-2xl font-bold tracking-tight text-slate-900 tabular-nums">
            {loading && !metrics ? "—" : resolved.toLocaleString()}
          </div>
          <div className="mt-1 text-xs text-slate-500 tabular-nums">
            {contacted > 0 ? `${Math.round((resolved / contacted) * 100)}%` : "0%"} terminal
          </div>
        </div>

        {/* Rescued % */}
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span>Rescued %</span>
            <CheckCircle2 className="h-4 w-4 text-emerald-600" />
          </div>
          <div className="mt-2 text-2xl font-bold tracking-tight text-emerald-700 tabular-nums">
            {loading && !metrics ? "—" : `${rescuedPct.toFixed(1)}%`}
          </div>
          <div className="mt-1 text-xs font-medium text-emerald-700 tabular-nums">
            {rescuedCount.toLocaleString()} rescued
          </div>
        </div>

        {/* RTO Confirmed */}
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span>RTO Confirmed</span>
            <RotateCcw className="h-4 w-4 text-amber-600" />
          </div>
          <div className="mt-2 text-2xl font-bold tracking-tight text-slate-900 tabular-nums">
            {loading && !metrics ? "—" : rtoConfirmed.toLocaleString()}
          </div>
          <div className="mt-1 text-xs text-amber-700">Customer-verified RTO</div>
        </div>

        {/* Opted Out */}
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span>Opted Out</span>
            <ShieldOff className="h-4 w-4 text-rose-500" />
          </div>
          <div className="mt-2 text-2xl font-bold tracking-tight text-slate-900 tabular-nums">
            {loading && !metrics ? "—" : optedOut.toLocaleString()}
          </div>
          <div className="mt-1 text-xs text-rose-600">STOP permanently blocked</div>
        </div>

        {/* Median Time to Resolve */}
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="flex items-center justify-between text-xs font-medium text-slate-500">
            <span>Median TTR</span>
            <Clock className="h-4 w-4 text-slate-400" />
          </div>
          <div className="mt-2 text-2xl font-bold tracking-tight text-slate-900 tabular-nums">
            {loading && !metrics ? "—" : formatDurationSeconds(medianSeconds)}
          </div>
          <div className="mt-1 text-xs text-slate-500">Target &lt; 2h</div>
        </div>

        {/* Avg Cost / Rescued Shipment */}
        <div
          className={`rounded-xl border p-4 shadow-2xs ${
            underBudget
              ? "border-emerald-200 bg-emerald-50/40"
              : "border-amber-200 bg-amber-50/40"
          }`}
        >
          <div className="flex items-center justify-between text-xs font-medium text-slate-600">
            <span>Avg Cost / Rescue</span>
            <IndianRupee
              className={`h-4 w-4 ${underBudget ? "text-emerald-600" : "text-amber-600"}`}
            />
          </div>
          <div className="mt-2 text-2xl font-bold tracking-tight text-slate-900 tabular-nums">
            {loading && !metrics ? "—" : formatInr(avgCost, 2)}
          </div>
          <div
            className={`mt-1 flex items-center gap-1 text-xs font-semibold ${
              underBudget ? "text-emerald-700" : "text-amber-700"
            }`}
          >
            {underBudget ? (
              <>
                <CheckCircle2 className="h-3.5 w-3.5" />
                <span>Within &lt; ₹10 target</span>
              </>
            ) : (
              <>
                <AlertTriangle className="h-3.5 w-3.5" />
                <span>Above ₹10 ceiling</span>
              </>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
