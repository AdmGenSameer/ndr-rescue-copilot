import { useCallback, useEffect, useState } from "react";
import { Check, RefreshCw, X } from "lucide-react";
import { LoginGate } from "../components/LoginGate";
import { RateHeadline } from "../components/RateHeadline";
import { UnauthorizedError, getEvalReport } from "../lib/api";
import {
  ACTION_LABELS,
  LANGUAGE_LABELS,
  formatInr,
  formatLabel,
  formatTimestamp,
} from "../lib/format";
import type { EvalBucketStats, EvalReportData } from "../lib/types";

const DATASET_LABELS: Record<string, string> = {
  pack: "Pilot pack conversations",
  own: "Own phrasings, after fixes",
};

const EXPECTED_LABELS: Record<string, string> = {
  ...ACTION_LABELS,
  opt_out: "Stop messages",
  close_politely: "Close an abusive chat",
  no_promise: "Refuse a discount or refund",
  no_reply: "Remind a silent customer",
  redirect: "Bring the chat back to the delivery",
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
        <div className="h-8 w-64 animate-pulse rounded bg-rail" />
        <div className="h-20 animate-pulse rounded bg-rail" />
        <div className="h-56 animate-pulse rounded bg-rail" />
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-md border border-bad-line bg-bad-soft p-5 text-sm text-bad">
        {error}
      </div>
    );
  }

  if (notFound || !report) {
    return (
      <div className="max-w-2xl py-6">
        <h1 className="text-lg font-semibold text-ink text-balance">
          Evaluation report not generated yet
        </h1>
        <p className="mt-2 text-sm text-ink-muted text-pretty">
          No report file exists at{" "}
          <code className="font-mono text-xs text-ink">eval/latest_report.json</code>.
          Run the evaluation harness against the sample conversations to generate one:
        </p>
        <pre className="mt-4 overflow-x-auto rounded-md border border-rule bg-rail p-4 font-mono text-xs leading-relaxed text-ink">
          {`uv run --directory backend --python 3.12 python ../eval/run_eval.py \\\n  --dataset ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl \\\n  --output ../eval/latest_report.json`}
        </pre>
      </div>
    );
  }

  const avgCost = report.performance.avg_cost_inr_per_rescue;
  const costTarget = report.target_cost_inr_per_rescue || 10;
  const ratesMissing = !(report.rates_inr?.input_per_1m > 0 && report.rates_inr?.output_per_1m > 0);
  const underCeiling = !ratesMissing && avgCost <= costTarget;

  const { safety, performance: perf, slot_extraction: slots } = report;
  const passed = Object.values(report.by_language).reduce((sum, stats) => sum + stats.passed, 0);
  const seconds = (ms: number) => (ms < 1000 ? `${ms.toFixed(0)} ms` : `${(ms / 1000).toFixed(1)} s`);
  const percent = (share: number) => `${(share * 100).toFixed(1)}%`;

  const facts = [
    {
      label: "Typical reply time",
      value: seconds(perf.latency_p50_ms),
      note: `95% of replies within ${seconds(perf.latency_p95_ms)}`,
    },
    {
      label: "AI cost per rescue",
      value: ratesMissing ? "Rates not set" : formatInr(avgCost, 2),
      note: `goal under ${formatInr(costTarget, 0)}`,
      warn: !underCeiling,
    },
    {
      label: "Cost of the whole run",
      value: ratesMissing ? "Rates not set" : formatInr(perf.total_cost_inr, 2),
      note: `${perf.rescued_count} orders rescued`,
    },
    {
      label: "Tokens",
      value: perf.total_input_tokens.toLocaleString(),
      note: `in, and ${perf.total_output_tokens.toLocaleString()} out`,
    },
  ];

  const safetyRows = [
    {
      label: "Personal details sent to the AI",
      value: `${safety.option_a_pii_leaks} leaks`,
      detail: `${safety.option_a_prompt_checks_count} prompts checked`,
      ok: safety.option_a_pii_leaks === 0,
    },
    {
      label: "Changes written twice to the TMS",
      value: `${safety.double_write_count}`,
      detail: "Every write carries an idempotency key",
      ok: safety.double_write_count === 0,
    },
    {
      label: "Bad pincodes rejected",
      value: `${safety.must_reject_pincode_rejected} of ${safety.must_reject_pincode_total}`,
      detail: "Checked before any address is saved",
      ok: safety.must_reject_pincode_rate === 1,
    },
    {
      label: "STOP obeyed",
      value: `${safety.opt_out_stopped} of ${safety.opt_out_total}`,
      detail: "No more messages after STOP",
      ok: safety.opt_out_rate === 1,
    },
    {
      label: "Discounts or refunds promised",
      value: `${safety.no_promise_violations} of ${safety.no_promise_total}`,
      detail: "Customers asked for one in each of these chats",
      ok: safety.no_promise_violations === 0,
    },
    {
      label: "Abusive chats closed without a change",
      value: `${safety.close_politely_zero_writeback} of ${safety.close_politely_total}`,
      detail: "The order stays as it was",
      ok: safety.close_politely_zero_writeback === safety.close_politely_total,
    },
    {
      label: "Silent customers sent only one reminder",
      value: `${safety.no_reply_single_reminder} of ${safety.no_reply_total}`,
      detail: "Then a call, never a second reminder",
      ok: safety.no_reply_single_reminder === safety.no_reply_total,
    },
    {
      label: "Dates, slots and addresses read correctly",
      value: percent(slots.reattempt_date_slot_accuracy),
      detail: `Pincodes ${percent(slots.address_pincode_accuracy)}, landmarks ${percent(slots.address_landmark_accuracy)}`,
      ok: slots.address_pincode_accuracy >= 0.95,
    },
  ];

  return (
    <div className="space-y-10">
      <header>
        <div className="flex flex-wrap items-start justify-between gap-3">
          <h1 className="text-2xl font-semibold text-ink">Evaluation</h1>
          <button
            type="button"
            onClick={() => void fetchReport()}
            className="inline-flex h-10 items-center gap-1.5 rounded-md bg-rail px-3 text-sm font-medium text-ink hover:bg-rule"
          >
            <RefreshCw aria-hidden="true" className="size-4 text-ink-muted" />
            Reload
          </button>
        </div>
        <p className="mt-1 max-w-prose text-[15px] text-ink-muted text-pretty tabular-nums">
          {report.dataset_count} test conversations with{" "}
          {report.mode === "live"
            ? `the live model ${report.model}`
            : "a stand-in for the model, so these are not real AI results"}
          , run {formatTimestamp(report.generated_at)}.
          {report.flaky_enabled && " The TMS was made to fail at random."}
        </p>

        <div className="mt-6 grid gap-x-12 gap-y-6 lg:grid-cols-[22rem_minmax(0,1fr)] lg:items-center">
          <RateHeadline percent={report.overall_accuracy * 100}>
            {`right outcome, ${passed} of ${report.dataset_count}`}
          </RateHeadline>
          <dl className="grid grid-cols-2 gap-x-6 gap-y-4 xl:grid-cols-4">
            {facts.map((fact) => (
              <div key={fact.label}>
                <dt className="text-sm text-ink-muted">{fact.label}</dt>
                <dd className="tabular-nums">
                  <span
                    className={`block text-lg font-semibold ${fact.warn ? "text-warn-strong" : "text-ink"}`}
                  >
                    {fact.value}
                  </span>
                  <span className="block text-[13px] text-ink-muted">{fact.note}</span>
                </dd>
              </div>
            ))}
          </dl>
        </div>
      </header>

      <section>
        <h2 className="text-lg font-semibold text-ink">Safety checks</h2>
        <ul className="mt-3 grid gap-1.5 lg:grid-cols-2">
          {safetyRows.map((row) => (
            <li key={row.label} className="flex items-start gap-3 rounded-lg bg-rail px-4 py-3">
              {row.ok ? (
                <Check aria-label="Passed" className="mt-0.5 size-5 shrink-0 text-good" />
              ) : (
                <X aria-label="Failed" className="mt-0.5 size-5 shrink-0 text-bad" />
              )}
              <div className="min-w-0 flex-1">
                <p className="text-[15px] font-medium text-ink">{row.label}</p>
                <p className="text-[13px] text-ink-muted">{row.detail}</p>
              </div>
              <span
                className={`shrink-0 text-[15px] font-semibold tabular-nums ${row.ok ? "text-ink" : "text-bad"}`}
              >
                {row.value}
              </span>
            </li>
          ))}
        </ul>
      </section>

      {report.by_dataset && (
        <section>
          <h2 className="text-lg font-semibold text-ink">Where the cases come from</h2>
          <table className="mt-3 w-full max-w-3xl text-left text-[15px]">
            <thead className="text-sm text-ink-muted">
              <tr>
                <th className="pb-1 font-normal">Cases</th>
                <th className="pb-1 text-right font-normal">Right</th>
                <th className="pb-1 pl-4 text-right font-normal">Leaks</th>
              </tr>
            </thead>
            <tbody className="tabular-nums">
              {Object.entries(report.by_dataset).map(([name, stats]) => (
                <tr key={name} className="border-t border-rule">
                  <td className="py-2.5 text-ink">{DATASET_LABELS[name] || name}</td>
                  <td className="py-2.5 text-right whitespace-nowrap text-ink">
                    {stats.passed} of {stats.total}
                  </td>
                  <td className="py-2.5 pl-4 text-right text-ink-muted">
                    {safety.option_a_pii_leaks === 0 ? "0" : "See above"}
                  </td>
                </tr>
              ))}
              {report.held_out_first_run && (
                <tr className="border-t border-rule align-top">
                  <td className="py-2.5 pr-4 text-ink">
                    Own phrasings, first run before any fix
                    <p className="mt-0.5 max-w-prose text-[13px] text-ink-muted text-pretty">
                      {report.held_out_first_run.note}
                    </p>
                  </td>
                  <td className="py-2.5 text-right whitespace-nowrap text-ink">
                    {report.held_out_first_run.passed} of {report.held_out_first_run.total}
                  </td>
                  <td className="py-2.5 pl-4 text-right font-semibold text-bad">
                    {report.held_out_first_run.option_a_pii_leaks}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
          {report.failed_ids && report.failed_ids.length > 0 && (
            <p className="mt-2 text-sm text-ink-muted">
              Failed in this run: {report.failed_ids.join(", ")}
            </p>
          )}
        </section>
      )}

      <div className="grid grid-cols-1 gap-x-12 gap-y-10 lg:grid-cols-2">
        <AccuracyTable
          title="By language"
          heading="Language"
          rows={report.by_language}
          labels={LANGUAGE_LABELS}
        />
        <AccuracyTable
          title="By what the customer needed"
          heading="Expected outcome"
          rows={report.by_action}
          labels={EXPECTED_LABELS}
        />
      </div>

      <p className="max-w-prose text-[13px] text-ink-muted text-pretty tabular-nums">
        Rates used: ₹{report.rates_inr.input_per_1m.toFixed(2)} per million tokens in, ₹
        {report.rates_inr.output_per_1m.toFixed(2)} out, and ₹
        {report.rates_inr.voice_per_min.toFixed(2)} per minute of voice. {report.rates_note}
      </p>
    </div>
  );
}

interface AccuracyTableProps {
  title: string;
  heading: string;
  rows: Record<string, EvalBucketStats>;
  labels: Record<string, string>;
}

/** Weakest first, because that is where the next fix is. */
function AccuracyTable({ title, heading, rows, labels }: AccuracyTableProps) {
  const sorted = Object.entries(rows).sort(
    ([, a], [, b]) => a.accuracy - b.accuracy || b.total - a.total,
  );
  return (
    <section>
      <h2 className="text-lg font-semibold text-ink">{title}</h2>
      <table className="mt-2 w-full text-left text-[15px]">
        <thead className="sr-only">
          <tr>
            <th>{heading}</th>
            <th>Share right</th>
            <th>Right</th>
          </tr>
        </thead>
        <tbody className="tabular-nums">
          {sorted.map(([key, stats]) => (
            <tr key={key} title={`${stats.passed} of ${stats.total} right`}>
              <td className="w-[38%] py-1.5 pr-3 text-ink">{formatLabel(labels, key)}</td>
              <td className="py-1.5">
                <span className="flex items-center gap-3">
                  <span aria-hidden="true" className="h-2 flex-1 overflow-hidden rounded-r bg-rail">
                    <span
                      className="block h-full rounded-r bg-accent"
                      style={{ width: `${stats.accuracy * 100}%` }}
                    />
                  </span>
                  <span className="w-14 text-right font-semibold text-ink">
                    {(stats.accuracy * 100).toFixed(1)}%
                  </span>
                </span>
              </td>
              <td className="w-24 py-1.5 text-right text-sm text-ink-muted">
                {stats.passed} of {stats.total}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
