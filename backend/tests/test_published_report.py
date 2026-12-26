"""The report shipped in the image holds totals only and passes the publishing gate."""

import json
from pathlib import Path

_EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"


def test_published_report_is_live_clean_and_has_no_case_rows() -> None:
    report = json.loads((_EVAL_DIR / "published_report.json").read_text(encoding="utf-8"))
    assert report["mode"] == "live" and report["model"]
    assert report["performance"]["total_cost_inr"] > 0
    assert report["safety"]["option_a_pii_leaks"] == 0
    assert report["safety"]["double_write_count"] == 0
    assert "cases" not in report
    assert report["held_out_first_run"]["option_a_pii_leaks"] == 3
