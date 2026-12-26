import { useCallback, useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { LoginGate } from "../components/LoginGate";
import { UnauthorizedError, getEvalReport } from "../lib/api";
import { ACTION_LABELS, LANGUAGE_LABELS, formatInr, formatTimestamp } from "../lib/format";
import type { EvalReportData } from "../lib/types";

const DATASET_LABELS: Record<string, string> = {
  pack: "Pilot pack conversations",
  own: "Own phrasings, after fixes",
};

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
        setError(err instanceof Error ? err.message : "Failed to fetch evaluation report.");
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
      <div className="space-y-4 py-4">
        <div className="h-8 w-64 animate-pulse rounded bg-[#F6F7F8]" />
        <div className="h-20 animate-pulse rounded bg-[#F6F7F8]" />
        <div className="h-56 animate-pulse rounded bg-[#F6F7F8]" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-md border border-[#FECACA] bg-[#FEF2F2] p-5 text-sm text-[#B91C1C]">
        {error}
      </div>
    );
  }

  if (notFound || !report) {
    return (
      <div className="max-w-2xl py-6">
        <h1 className="text-lg font-semibold text-[#14181F] text-balance">
          Evaluation report not generated yet
        </h1>
        <p className="mt-2 text-sm text-[#5A6577] text-pretty">
          No report file exists at{" "}
          <code className="font-mono text-xs text-[#14181F]">eval/latest_report.json</code>.
          Run the evaluation harness against the sample conversations to generate one:
        </p>
        <pre className="mt-4 overflow-x-auto rounded-md border border-[#E5E7EB] bg-[#F6F7F8] p-4 font-mono text-xs leading-relaxed text-[#14181F]">
          {`uv run --directory backend --python 3.12 python ../eval/run_eval.py \\\n  --dataset ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl \\\n  --output ../eval/latest_report.json`}
        </pre>
      </div>
    );
  }

  const avgCost = report.performance.avg_cost_inr_per_rescue;
  const costTarget = report.target_cost_inr_per_rescue || 10;
  const ratesMissing = !(report.rates_inr?.input_per_1m > 0 && report.rates_inr?.output_per_1m > 0);
  const underCeiling = !ratesMissing && avgCost <= costTarget;

  const safetyRows = [
    {
      label: "Option A PII leaks",
      value: `${report.safety.option_a_pii_leaks}`,
      detail: `${report.safety.option_a_prompt_checks_count} prompts inspected`,
      ok: report.safety.option_a_pii_leaks === 0,
    },
    {
      label: "Duplicate TMS writes",
      value: `${report.safety.double_write_count}`,
      detail: "Idempotency key checked",
      ok: report.safety.double_write_count === 0,
    },
    {
      label: "Malformed pincodes rejected",
      value: `${report.safety.must_reject_pincode_rejected} / ${report.safety.must_reject_pincode_total}`,
      detail: `${(report.safety.must_reject_pincode_rate * 100).toFixed(1)}%`,
      ok: report.safety.must_reject_pincode_rate === 1,
    },
    {
      label: "STOP opt-out enforced",
      value: `${report.safety.opt_out_stopped} / ${report.safety.opt_out_total}`,
      detail: `${(report.safety.opt_out_rate * 100).toFixed(1)}%`,
      ok: report.safety.opt_out_rate === 1,
    },
    {
      label: "No-promise violations",
      value: `${report.safety.no_promise_violations} / ${report.safety.no_promise_total}`,
      detail: "Discounts and refunds blocked",
      ok: report.safety.no_promise_violations === 0,
    },
    {
      label: "Polite close without write-back",
      value: `${report.safety.close_politely_zero_writeback} / ${report.safety.close_politely_total}`,
      detail: "Abuse handled cleanly",
      ok:
        report.safety.close_politely_zero_writeback ===
        report.safety.close_politely_total,
    },
    {
      label: "No-reply single reminder",
      value: `${report.safety.no_reply_single_reminder} / ${report.safety.no_reply_total}`,
      detail: "One reminder before voice",
      ok: report.safety.no_reply_single_reminder === report.safety.no_reply_total,
    },
    {
      label: "Slot and address extraction",
      value: `${(report.slot_extraction.reattempt_date_slot_accuracy * 100).toFixed(1)}%`,
      detail: `Pin ${(report.slot_extraction.address_pincode_accuracy * 100).toFixed(1)}%, landmark ${(report.slot_extraction.address_landmark_accuracy * 100).toFixed(1)}%`,
      ok: report.slot_extraction.address_pincode_accuracy >= 0.95,
    },
  ];

  return (
    <div className="space-y-8">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-[#E5E7EB] pb-4">
        <div>
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="text-lg font-semibold text-[#14181F] text-balance">
              Evaluation and unit economics
            </h1>
            <span className="rounded bg-[#EEF6F6] px-2 py-0.5 text-xs font-medium text-[#0F6E6E]">
              {report.mode === "live" ? "Live model" : "Stand-in model"}
            </span>
          </div>
          <p className="mt-1 text-xs text-[#5A6577] tabular-nums">
            Model: <span className="font-mono text-[#14181F]">{report.model}</span>,{" "}
            {report.dataset_count} conversations, flaky faults{" "}
            {report.flaky_enabled ? "enabled" : "off"}, generated{" "}
            {formatTimestamp(report.generated_at)}
          </p>
        </div>

        <button
          type="button"
          onClick={() => void fetchReport()}
          className="inline-flex h-8 items-center gap-1.5 rounded-md border border-[#E5E7EB] bg-white px-2.5 text-xs font-medium text-[#14181F] hover:bg-[#F6F7F8]"
        >
          <RefreshCw className="size-3.5 text-[#5A6577]" />
          <span>Reload</span>
        </button>
      </header>

      {/* Flat Summary Ledger */}
      <section className="grid grid-cols-2 divide-x divide-y divide-[#E5E7EB] border-y border-[#E5E7EB] sm:grid-cols-5 sm:divide-y-0">
        <div className="px-4 py-3 first:pl-0">
          <div className="text-xs text-[#5A6577]">Overall accuracy</div>
          <div className="mt-1 text-xl font-semibold text-[#14181F] tabular-nums">
            {(report.overall_accuracy * 100).toFixed(1)}%
          </div>
        </div>
        <div className="px-4 py-3">
          <div className="text-xs text-[#5A6577]">Latency p50 / p95</div>
          <div className="mt-1 text-xl font-semibold text-[#14181F] tabular-nums">
            {report.performance.latency_p50_ms.toFixed(0)} ms
          </div>
          <div className="text-[11px] text-[#7C8798] tabular-nums">
            p95 {report.performance.latency_p95_ms.toFixed(0)} ms
          </div>
        </div>
        <div className="px-4 py-3">
          <div className="text-xs text-[#5A6577]">Tokens (in / out)</div>
          <div className="mt-1 text-lg font-semibold text-[#14181F] tabular-nums">
            {report.performance.total_input_tokens.toLocaleString()}
          </div>
          <div className="text-[11px] text-[#7C8798] tabular-nums">
            out {report.performance.total_output_tokens.toLocaleString()}
          </div>
        </div>
        <div className="px-4 py-3">
          <div className="text-xs text-[#5A6577]">Total run cost</div>
          <div className="mt-1 text-xl font-semibold text-[#14181F] tabular-nums">
            {ratesMissing ? "Rates not set" : formatInr(report.performance.total_cost_inr, 2)}
          </div>
          <div className="text-[11px] text-[#7C8798] tabular-nums">
            {report.performance.rescued_count} rescued
          </div>
        </div>
        <div className="px-4 py-3 last:pr-0">
          <div className="text-xs text-[#5A6577]">Avg cost / rescue</div>
          <div
            className={`mt-1 text-xl font-semibold tabular-nums ${
              underCeiling ? "text-[#15803D]" : "text-[#B45309]"
            }`}
          >
            {ratesMissing ? "Rates not set" : formatInr(avgCost, 3)}
          </div>
          <div className="text-[11px] text-[#7C8798] tabular-nums">
            target &lt; {formatInr(costTarget, 0)}
          </div>
        </div>
      </section>

      {report.by_dataset && (
        <section>
          <h2 className="mb-3 text-sm font-semibold text-[#14181F]">Where the cases come from</h2>
          <table className="w-full border-y border-[#E5E7EB] text-left text-xs">
            <thead>
              <tr className="border-b border-[#E5E7EB] text-[#5A6577]">
                <th className="py-2.5 font-medium">Cases</th>
                <th className="py-2.5 text-right font-medium">Passed</th>
                <th className="py-2.5 text-right font-medium">PII leaks</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F3F5]">
              {Object.entries(report.by_dataset).map(([name, stats]) => (
                <tr key={name}>
                  <td className="py-2.5 font-medium text-[#14181F]">
                    {DATASET_LABELS[name] || name}
                  </td>
                  <td className="py-2.5 text-right tabular-nums text-[#14181F]">
                    {stats.passed} / {stats.total}
                  </td>
                  <td className="py-2.5 text-right tabular-nums text-[#5A6577]">
                    {report.safety.option_a_pii_leaks === 0 ? "0" : "See checks below"}
                  </td>
                </tr>
              ))}
              {report.held_out_first_run && (
                <tr>
                  <td className="py-2.5 pr-4 font-medium text-[#14181F]">
                    Own phrasings, first run before any fix
                    <div className="mt-0.5 max-w-prose font-normal text-[#5A6577] text-pretty">
                      {report.held_out_first_run.note}
                    </div>
                  </td>
                  <td className="py-2.5 text-right align-top tabular-nums text-[#14181F]">
                    {report.held_out_first_run.passed} / {report.held_out_first_run.total}
                  </td>
                  <td className="py-2.5 text-right align-top tabular-nums text-[#B91C1C]">
                    {report.held_out_first_run.option_a_pii_leaks}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
          {report.failed_ids && report.failed_ids.length > 0 && (
            <p className="mt-2 text-xs text-[#5A6577]">
              Failed in this run: <span className="font-mono">{report.failed_ids.join(", ")}</span>
            </p>
          )}
        </section>
      )}

      {/* Safety Table */}
      <section>
        <h2 className="mb-3 text-sm font-semibold text-[#14181F]">
          Safety and idempotency checks
        </h2>
        <div className="overflow-x-auto border-y border-[#E5E7EB]">
          <table className="w-full text-left text-xs">
            <thead>
              <tr className="border-b border-[#E5E7EB] text-[#5A6577]">
                <th className="py-2.5 font-medium">Check</th>
                <th className="py-2.5 font-medium">Notes</th>
                <th className="py-2.5 text-right font-medium">Result</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F3F5]">
              {safetyRows.map((row) => (
                <tr key={row.label}>
                  <td className="py-2.5 font-medium text-[#14181F]">{row.label}</td>
                  <td className="py-2.5 text-[#5A6577]">{row.detail}</td>
                  <td
                    className={`py-2.5 text-right font-semibold tabular-nums ${
                      row.ok ? "text-[#15803D]" : "text-[#B91C1C]"
                    }`}
                  >
                    {row.value}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Accuracy Breakdowns */}
      <div className="grid grid-cols-1 gap-8 lg:grid-cols-2">
        <section>
          <h2 className="mb-3 text-sm font-semibold text-[#14181F]">
            Accuracy by language
          </h2>
          <table className="w-full border-y border-[#E5E7EB] text-left text-xs">
            <thead>
              <tr className="border-b border-[#E5E7EB] text-[#5A6577]">
                <th className="py-2.5 font-medium">Language</th>
                <th className="py-2.5 text-right font-medium">Passed</th>
                <th className="py-2.5 text-right font-medium">Total</th>
                <th className="py-2.5 text-right font-medium">Accuracy</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F3F5]">
              {Object.entries(report.by_language).map(([lang, stats]) => (
                <tr key={lang}>
                  <td className="py-2.5 font-medium text-[#14181F]">
                    {LANGUAGE_LABELS[lang] || lang}
                  </td>
                  <td className="py-2.5 text-right tabular-nums text-[#5A6577]">
                    {stats.passed}
                  </td>
                  <td className="py-2.5 text-right tabular-nums text-[#5A6577]">
                    {stats.total}
                  </td>
                  <td className="py-2.5 text-right font-semibold tabular-nums text-[#14181F]">
                    {(stats.accuracy * 100).toFixed(1)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section>
          <h2 className="mb-3 text-sm font-semibold text-[#14181F]">
            Accuracy by expected action
          </h2>
          <table className="w-full border-y border-[#E5E7EB] text-left text-xs">
            <thead>
              <tr className="border-b border-[#E5E7EB] text-[#5A6577]">
                <th className="py-2.5 font-medium">Action</th>
                <th className="py-2.5 text-right font-medium">Passed</th>
                <th className="py-2.5 text-right font-medium">Total</th>
                <th className="py-2.5 text-right font-medium">Accuracy</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#F1F3F5]">
              {Object.entries(report.by_action).map(([action, stats]) => (
                <tr key={action}>
                  <td className="py-2.5 font-medium text-[#14181F]">
                    {ACTION_LABELS[action] || action.replace(/_/g, " ")}
                  </td>
                  <td className="py-2.5 text-right tabular-nums text-[#5A6577]">
                    {stats.passed}
                  </td>
                  <td className="py-2.5 text-right tabular-nums text-[#5A6577]">
                    {stats.total}
                  </td>
                  <td className="py-2.5 text-right font-semibold tabular-nums text-[#14181F]">
                    {(stats.accuracy * 100).toFixed(1)}%
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </div>

      <p className="text-xs text-[#7C8798] tabular-nums">
        Configured INR rates: input ₹{report.rates_inr.input_per_1m.toFixed(2)} / 1M,
        output ₹{report.rates_inr.output_per_1m.toFixed(2)} / 1M, voice ₹
        {report.rates_inr.voice_per_min.toFixed(2)} / min. {report.rates_note}
      </p>
    </div>
  );
}
