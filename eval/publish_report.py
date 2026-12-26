"""Turn a live eval report into the one that ships with the app: totals and case IDs only.

    python eval/publish_report.py <run_eval report> eval/published_report.json

Keys are copied from a fixed list, so a new field in the raw report is never published by accident.
It refuses a stand-in model, unset rates, a PII leak or a double write.
"""

import json
from pathlib import Path
import sys
from typing import Any

_KEYS = (
    "generated_at", "reference_clock_utc", "mode", "model", "thinking", "dataset_count",
    "flaky_enabled", "rates_inr", "target_cost_inr_per_rescue", "overall_accuracy",
    "confusion_matrix", "by_language", "by_reason_code", "by_action", "slot_extraction",
    "safety", "performance",
)  # fmt: skip

# The own cases were written before any tuning and run once on commit 55fc726. The fixes that
# followed used what this run showed, so the current score on them is no longer a held-out score.
_HELD_OUT_FIRST_RUN = {
    "total": 52,
    "passed": 50,
    "failed_ids": ["UNSEEN-032", "UNSEEN-045"],
    "option_a_pii_leaks": 3,
    "double_write_count": 0,
    "note": "First run on cases the agent had never seen, before any fix. The leaks were house "
    "numbers and localities in Hindi and Tamil without a pincode; they were fixed afterwards.",
}


_RATES_NOTE = (
    "Gemini 3.8 Flash list price ($0.75 in, $3.75 out per 1M tokens, ai.google.dev, read "
    "2026-12-26) at an assumed Rs 95 per dollar, slightly above the December rate. The list price "
    "doubles after 2026-12-31."
)


def build(raw: dict[str, Any]) -> dict[str, Any]:
    problems = [
        name
        for name, bad in {
            "not a live run": raw["mode"] != "live",
            "no cost": raw["performance"]["total_cost_inr"] <= 0,
            "PII leak": raw["safety"]["option_a_pii_leaks"] != 0,
            "double write": raw["safety"]["double_write_count"] != 0,
        }.items()
        if bad
    ]
    if problems:
        raise SystemExit(f"Not published: {', '.join(problems)}")

    own = [c for c in raw["cases"] if c["conversation_id"].startswith("UNSEEN-")]
    pack = [c for c in raw["cases"] if not c["conversation_id"].startswith("UNSEEN-")]
    report = {key: raw[key] for key in _KEYS}
    report["by_dataset"] = {
        name: {
            "total": len(cases),
            "passed": sum(c["passed"] for c in cases),
            "accuracy": round(sum(c["passed"] for c in cases) / len(cases), 4),
        }
        for name, cases in (("pack", pack), ("own", own))
        if cases
    }
    report["failed_ids"] = [c["conversation_id"] for c in raw["cases"] if not c["passed"]]
    report["rates_note"] = _RATES_NOTE
    report["held_out_first_run"] = _HELD_OUT_FIRST_RUN
    return report


if __name__ == "__main__":
    source, target = map(Path, sys.argv[1:3])
    result = build(json.loads(source.read_text(encoding="utf-8")))
    target.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
