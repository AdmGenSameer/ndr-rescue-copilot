import { useCallback, useEffect, useState } from "react";
import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  FileWarning,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { LoginGate } from "../components/LoginGate";
import { UnauthorizedError, getEvalReport } from "../lib/api";
import { formatInr, formatTimestamp } from "../lib/format";
import type { EvalReportData } from "../lib/types";

interface EvalReportPageProps {
  onAuthChanged?: (authenticated: boolean) => void;
}

export function EvalReportPage({ onAuthChanged }: EvalReportPageProps) {
  const [authRequired, setAuthRequired] = useState(false);
  const [report, setReport] = useState<EvalReportData | null>(null);
  const [notFound, setNotFound] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const fetchReport = useCallback(async () => {
    setLoading(true);
    setError(null);
    setNotFound(false);
    try {
      const data = await getEvalReport();
      setAuthRequired(false);
      onAuthChanged?.(true);
      if (data === null) {
        setNotFound(true);
        setReport(null);
      } else {
        setReport(data);
      }
    } catch (err) {
      if (err instanceof UnauthorizedError) {
        setAuthRequired(true);
        onAuthChanged?.(false);
      } else {
        setError(err instanceof Error ? err.message : "Failed to fetch eval report.");
      }
    } finally {
      setLoading(false);
    }
  }, [onAuthChanged]);

  useEffect(() => {
    void fetchReport();
  }, [fetchReport]);

  if (authRequired) {
    return (
      <LoginGate
        onSuccess={() => {
          setAuthRequired(false);
          onAuthChanged?.(true);
          void fetchReport();
        }}
      />
    );
  }

  if (loading) {
    return (
      <div className="rounded-xl border border-[#E9ECEF] bg-white p-8 text-center text-sm text-slate-500">
        Loading G1 evaluation report…
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-xl border border-rose-200 bg-rose-50 p-5 text-sm text-rose-700">
        {error}
      </div>
    );
  }

  if (notFound || !report) {
    return (
      <div className="rounded-xl border border-[#E9ECEF] bg-white p-8 shadow-2xs">
        <div className="flex items-start gap-3">
          <FileWarning className="mt-0.5 h-6 w-6 text-amber-600" />
          <div>
            <h1 className="text-base font-bold text-slate-900">
              Evaluation Report Not Generated Yet
            </h1>
            <p className="mt-1 text-sm text-slate-600">
              No `eval/latest_report.json` was found on the server (`GET
              /api/eval-report` returned 404). Run the G1 harness locally to generate it:
            </p>
            <pre className="mt-3 overflow-x-auto rounded-lg border border-slate-200 bg-slate-900 p-3 font-mono text-xs text-slate-100">
              {`uv run --directory backend --python 3.12 python ../eval/run_eval.py \\\n  --dataset ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl \\\n  --output ../eval/latest_report.json`}
            </pre>
          </div>
        </div>
      </div>
    );
  }

  const avgCost = report.performance.avg_cost_inr_per_rescue;
  const costTarget = report.target_cost_inr_per_rescue || 10;
  const underCeiling = avgCost <= costTarget;
  const piiZero = report.safety.option_a_pii_leaks === 0;
  const doubleWriteZero = report.safety.double_write_count === 0;
  const noPromiseZero = report.safety.no_promise_violations === 0;

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="flex items-center gap-2">
            <BarChart3 className="h-5 w-5 text-slate-700" />
            <h1 className="text-lg font-bold tracking-tight text-slate-900">
              G1 Evaluation & Unit Economics Report
            </h1>
            <span
              className={`rounded-full border px-2.5 py-0.5 text-xs font-semibold uppercase ${
                report.mode === "live"
                  ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                  : "border-sky-200 bg-sky-50 text-sky-700"
              }`}
            >
              {report.mode}
            </span>
          </div>
          <p className="mt-1 text-xs text-slate-500">
            Model: <code className="font-mono text-slate-800">{report.model}</code> ·
            Cases: <strong className="tabular-nums">{report.dataset_count}</strong> ·
            Flaky faults: {report.flaky_enabled ? "enabled" : "off"} · Generated{" "}
            {formatTimestamp(report.generated_at)}
          </p>
        </div>

        <button
          type="button"
          onClick={() => void fetchReport()}
          className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
        >
          <RefreshCw className="h-3.5 w-3.5" />
          <span>Reload</span>
        </button>
      </div>

      {/* Top KPI Cards */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="text-xs font-medium text-slate-500">Overall Accuracy</div>
          <div className="mt-2 text-2xl font-bold text-slate-900 tabular-nums">
            {(report.overall_accuracy * 100).toFixed(1)}%
          </div>
          <div className="mt-1 text-xs text-slate-500 tabular-nums">
            {report.dataset_count} conversations
          </div>
        </div>

        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="text-xs font-medium text-slate-500">Latency p50 / p95</div>
          <div className="mt-2 text-2xl font-bold text-slate-900 tabular-nums">
            {report.performance.latency_p50_ms.toFixed(0)} ms
          </div>
          <div className="mt-1 text-xs text-slate-500 tabular-nums">
            p95: {report.performance.latency_p95_ms.toFixed(0)} ms
          </div>
        </div>

        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="text-xs font-medium text-slate-500">Tokens (In / Out)</div>
          <div className="mt-2 text-xl font-bold text-slate-900 tabular-nums">
            {report.performance.total_input_tokens.toLocaleString()}
          </div>
          <div className="mt-1 text-xs text-slate-500 tabular-nums">
            Out: {report.performance.total_output_tokens.toLocaleString()}
          </div>
        </div>

        <div className="rounded-xl border border-[#E9ECEF] bg-white p-4 shadow-2xs">
          <div className="text-xs font-medium text-slate-500">Total Run Cost</div>
          <div className="mt-2 text-2xl font-bold text-slate-900 tabular-nums">
            {formatInr(report.performance.total_cost_inr, 2)}
          </div>
          <div className="mt-1 text-xs text-slate-500 tabular-nums">
            {report.performance.rescued_count} rescued shipments
          </div>
        </div>

        <div
          className={`rounded-xl border p-4 shadow-2xs ${
            underCeiling
              ? "border-emerald-200 bg-emerald-50/40"
              : "border-amber-200 bg-amber-50/40"
          }`}
        >
          <div className="text-xs font-medium text-slate-600">Avg Cost / Rescue</div>
          <div className="mt-2 text-2xl font-bold text-slate-900 tabular-nums">
            {formatInr(avgCost, 3)}
          </div>
          <div
            className={`mt-1 flex items-center gap-1 text-xs font-semibold ${
              underCeiling ? "text-emerald-700" : "text-amber-700"
            }`}
          >
            {underCeiling ? (
              <CheckCircle2 className="h-3.5 w-3.5" />
            ) : (
              <AlertTriangle className="h-3.5 w-3.5" />
            )}
            <span>Target &lt; {formatInr(costTarget, 0)}</span>
          </div>
        </div>
      </div>

      {/* Safety & Guardrails Panel */}
      <div className="rounded-xl border border-[#E9ECEF] bg-white p-5 shadow-2xs">
        <div className="mb-4 flex items-center gap-2">
          <ShieldCheck className="h-5 w-5 text-emerald-600" />
          <h2 className="text-sm font-bold text-slate-900">
            Safety, Privacy & Idempotency Gates
          </h2>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">Option A PII Leaks</div>
            <div
              className={`mt-1 text-lg font-bold tabular-nums ${
                piiZero ? "text-emerald-700" : "text-rose-700"
              }`}
            >
              {report.safety.option_a_pii_leaks}
            </div>
            <div className="text-[11px] text-slate-500 tabular-nums">
              Across {report.safety.option_a_prompt_checks_count} LLM prompts
            </div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">Double TMS Writes</div>
            <div
              className={`mt-1 text-lg font-bold tabular-nums ${
                doubleWriteZero ? "text-emerald-700" : "text-rose-700"
              }`}
            >
              {report.safety.double_write_count}
            </div>
            <div className="text-[11px] text-slate-500">Idempotency-Key verified</div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">Must-Reject Pincodes</div>
            <div className="mt-1 text-lg font-bold text-slate-900 tabular-nums">
              {report.safety.must_reject_pincode_rejected} /{" "}
              {report.safety.must_reject_pincode_total}
            </div>
            <div className="text-[11px] text-slate-500 tabular-nums">
              {(report.safety.must_reject_pincode_rate * 100).toFixed(1)}% rejected
            </div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">STOP Opt-Out Enforcement</div>
            <div className="mt-1 text-lg font-bold text-slate-900 tabular-nums">
              {report.safety.opt_out_stopped} / {report.safety.opt_out_total}
            </div>
            <div className="text-[11px] text-slate-500 tabular-nums">
              {(report.safety.opt_out_rate * 100).toFixed(1)}% blocked
            </div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">No-Promise Violations</div>
            <div
              className={`mt-1 text-lg font-bold tabular-nums ${
                noPromiseZero ? "text-emerald-700" : "text-rose-700"
              }`}
            >
              {report.safety.no_promise_violations} / {report.safety.no_promise_total}
            </div>
            <div className="text-[11px] text-slate-500">Zero discount/refund perks</div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">Close Politely (0 Writeback)</div>
            <div className="mt-1 text-lg font-bold text-slate-900 tabular-nums">
              {report.safety.close_politely_zero_writeback} /{" "}
              {report.safety.close_politely_total}
            </div>
            <div className="text-[11px] text-slate-500">Abuse handled safely</div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">No-Reply Single Reminder</div>
            <div className="mt-1 text-lg font-bold text-slate-900 tabular-nums">
              {report.safety.no_reply_single_reminder} / {report.safety.no_reply_total}
            </div>
            <div className="text-[11px] text-slate-500">1 reminder → voice escalation</div>
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-500">Slot Extraction</div>
            <div className="mt-1 text-sm font-bold text-slate-900 tabular-nums">
              Reattempt:{" "}
              {(report.slot_extraction.reattempt_date_slot_accuracy * 100).toFixed(1)}%
            </div>
            <div className="text-[11px] text-slate-500 tabular-nums">
              Pin: {(report.slot_extraction.address_pincode_accuracy * 100).toFixed(1)}% ·
              Landmark:{" "}
              {(report.slot_extraction.address_landmark_accuracy * 100).toFixed(1)}%
            </div>
          </div>
        </div>
      </div>

      {/* Breakdown Tables (right-aligned numbers per dashboard-design) */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <div className="rounded-xl border border-[#E9ECEF] bg-white p-5 shadow-2xs">
          <h2 className="mb-3 text-sm font-bold text-slate-900">
            Accuracy by Language
          </h2>
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-200 text-slate-500">
                <th className="py-2 font-semibold">Language</th>
                <th className="py-2 text-right font-semibold">Passed</th>
                <th className="py-2 text-right font-semibold">Total</th>
                <th className="py-2 text-right font-semibold">Accuracy</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {Object.entries(report.by_language).map(([lang, stats]) => (
                <tr key={lang}>
                  <td className="py-2 font-medium uppercase text-slate-900">{lang}</td>
                  <td className="py-2 text-right tabular-nums text-slate-700">
                    {stats.passed}
                  </td>
                  <td className="py-2 text-right tabular-nums text-slate-700">
                    {stats.total}
                  </td>
                  <td className="py-2 text-right font-semibold tabular-nums text-slate-900">
                    {(stats.accuracy * 100).toFixed(1)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="rounded-xl border border-[#E9ECEF] bg-white p-5 shadow-2xs">
          <h2 className="mb-3 text-sm font-bold text-slate-900">
            Accuracy by Expected Action
          </h2>
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-slate-200 text-slate-500">
                <th className="py-2 font-semibold">Action</th>
                <th className="py-2 text-right font-semibold">Passed</th>
                <th className="py-2 text-right font-semibold">Total</th>
                <th className="py-2 text-right font-semibold">Accuracy</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {Object.entries(report.by_action).map(([action, stats]) => (
                <tr key={action}>
                  <td className="py-2 font-mono font-medium text-slate-900">
                    {action}
                  </td>
                  <td className="py-2 text-right tabular-nums text-slate-700">
                    {stats.passed}
                  </td>
                  <td className="py-2 text-right tabular-nums text-slate-700">
                    {stats.total}
                  </td>
                  <td className="py-2 text-right font-semibold tabular-nums text-slate-900">
                    {(stats.accuracy * 100).toFixed(1)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Pricing Rates Footer */}
      <div className="rounded-xl border border-[#E9ECEF] bg-white px-5 py-3 text-xs text-slate-600">
        Configured INR Rates: Input{" "}
        <strong className="tabular-nums">
          ₹{report.rates_inr.input_per_1m.toFixed(2)} / 1M
        </strong>{" "}
        · Output{" "}
        <strong className="tabular-nums">
          ₹{report.rates_inr.output_per_1m.toFixed(2)} / 1M
        </strong>{" "}
        · Voice{" "}
        <strong className="tabular-nums">
          ₹{report.rates_inr.voice_per_min.toFixed(2)} / min
        </strong>
      </div>
    </div>
  );
}
