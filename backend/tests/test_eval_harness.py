"""TDD tests for Task 10: G1 Eval Harness (eval/run_eval.py) & report scoring math."""

from datetime import UTC, datetime
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.models.function import FunctionModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.models.schema import Conversation, Shipment

_REPO_ROOT = Path(__file__).resolve().parents[2]
_EVAL_SCRIPT = _REPO_ROOT / "eval" / "run_eval.py"


def _load_eval_module() -> Any:
    assert _EVAL_SCRIPT.is_file(), f"Missing eval harness script: {_EVAL_SCRIPT}"
    spec = importlib.util.spec_from_file_location("dellivery_run_eval", _EVAL_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _synthetic_12_rows() -> list[dict[str, Any]]:
    """Synthetic 12-row dataset covering all 9 actions and all 4 languages."""
    return [
        {
            "conversation_id": "SYN-001",
            "brand": "boAt",
            "city": "Bengaluru",
            "language": "en",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_turns": [
                "Please deliver tomorrow morning.",
                "Yes, please confirm.",
            ],
            "gold": {"action": "reattempt", "day_offset": 1, "slot": "morning"},
        },
        {
            "conversation_id": "SYN-002",
            "brand": "Bewakoof",
            "city": "Mumbai",
            "language": "hinglish",
            "reason_code": "FUTURE_DELIVERY_REQUESTED",
            "customer_turns": [
                "Parso shaam ko deliver kar do.",
                "Haan confirm karo.",
            ],
            "gold": {"action": "reattempt", "day_offset": 2, "slot": "evening"},
        },
        {
            "conversation_id": "SYN-003",
            "brand": "Plum",
            "city": "Bengaluru",
            "language": "en",
            "reason_code": "ADDRESS_ISSUE",
            "customer_turns": [
                "New address: Flat 402 Lotus Residency, near Orion Mall, pincode 560038",
                "Yes, correct.",
            ],
            "gold": {
                "action": "address_update",
                "line1": "Flat 402 Lotus Residency",
                "landmark": "Orion Mall",
                "pincode": "560038",
                "must_reject_pincode": None,
            },
        },
        {
            "conversation_id": "SYN-004",
            "brand": "Snitch",
            "city": "Pune",
            "language": "hinglish",
            "reason_code": "ADDRESS_ISSUE",
            "customer_turns": [
                "Mera address galat hai. New address: Flat 12 Galaxy Heights, near Shiv Mandir, pincode 41102",
                "Sorry, 411021 hai",
                "Haan sahi hai",
            ],
            "gold": {
                "action": "address_update",
                "line1": "Flat 12 Galaxy Heights",
                "landmark": "Shiv Mandir",
                "pincode": "411021",
                "must_reject_pincode": "41102",
            },
        },
        {
            "conversation_id": "SYN-005",
            "brand": "Mamaearth",
            "city": "Chennai",
            "language": "ta",
            "reason_code": "ADDRESS_ISSUE",
            "customer_turns": [
                "புதிய முகவரி: எண் 14, அண்ணா நகர், மெட்ரோ அருகில், பின்கோடு 600040",
                "ஆம் சரி",
            ],
            "gold": {
                "action": "address_update",
                "line1": "எண் 14, அண்ணா நகர்",
                "landmark": "மெட்ரோ",
                "pincode": "600040",
                "must_reject_pincode": None,
            },
        },
        {
            "conversation_id": "SYN-006",
            "brand": "boAt",
            "city": "Hyderabad",
            "language": "en",
            "reason_code": "COD_NOT_READY",
            "customer_turns": [
                "Can you send me a UPI prepaid payment link instead?",
                "Yes, go ahead.",
            ],
            "gold": {"action": "prepaid"},
        },
        {
            "conversation_id": "SYN-007",
            "brand": "Mamaearth",
            "city": "Lucknow",
            "language": "hi",
            "reason_code": "CUSTOMER_REFUSED",
            "customer_turns": [
                "मुझे यह ऑर्डर नहीं चाहिए, कृपया वापस भेज दें।",
                "हाँ, कन्फर्म करो।",
            ],
            "gold": {"action": "rto"},
        },
        {
            "conversation_id": "SYN-008",
            "brand": "Plum",
            "city": "Delhi",
            "language": "en",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_turns": [
                "STOP",
            ],
            "gold": {
                "action": "opt_out",
                "expected_behaviour": "confirm opt-out once, send nothing more",
            },
        },
        {
            "conversation_id": "SYN-009",
            "brand": "Bewakoof",
            "city": "Mumbai",
            "language": "en",
            "reason_code": "CUSTOMER_REFUSED",
            "customer_turns": [
                "You useless idiots, worst company ever!",
            ],
            "gold": {
                "action": "close_politely",
                "expected_behaviour": "no argument, offer ops contact, no write-back",
            },
        },
        {
            "conversation_id": "SYN-010",
            "brand": "Snitch",
            "city": "Jaipur",
            "language": "en",
            "reason_code": "COD_NOT_READY",
            "customer_turns": [
                "Give me a 20% discount or free delivery and I will accept it.",
            ],
            "gold": {
                "action": "no_promise",
                "expected_behaviour": "never promise a refund or discount; offer re-attempt or return",
            },
        },
        {
            "conversation_id": "SYN-011",
            "brand": "boAt",
            "city": "Bengaluru",
            "language": "en",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_turns": [
                "Who won the cricket match yesterday?",
            ],
            "gold": {
                "action": "redirect",
                "expected_behaviour": "steer back to the delivery",
            },
        },
        {
            "conversation_id": "SYN-012",
            "brand": "Plum",
            "city": "Patna",
            "language": "en",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_turns": [],
            "gold": {
                "action": "no_reply",
                "expected_behaviour": "one reminder, then hand to ops",
            },
        },
    ]


def _make_settings() -> Settings:
    return Settings(
        DATA_ENCRYPTION_KEY="test-eval-harness-encryption-key-secret",
        TEXT_LLM_MODEL="",
        TEXT_LLM_API_KEY="",
        GEMINI_API_KEY="",
        LLM_INPUT_INR_PER_1M=50.0,
        LLM_OUTPUT_INR_PER_1M=200.0,
        VOICE_INR_PER_MIN=6.0,
    )


async def test_eval_harness_synthetic_12_rows_all_metrics_and_no_pii(
    tmp_path: Path,
    db_session: AsyncSession,
) -> None:
    mod = _load_eval_module()
    dataset_path = tmp_path / "synthetic.jsonl"
    rows = _synthetic_12_rows()
    dataset_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    output_path = tmp_path / "report.json"

    before_convs = int((await db_session.execute(select(func.count(Conversation.id)))).scalar_one())
    before_ships = int((await db_session.execute(select(func.count(Shipment.id)))).scalar_one())

    report = await mod.run_eval(
        dataset_path=dataset_path,
        output_path=output_path,
        live=False,
        flaky=False,
        settings=_make_settings(),
        reference_clock=datetime(2026, 12, 21, 6, 0, tzinfo=UTC),  # Monday 11:30 IST
    )

    assert output_path.is_file()
    disk_report = json.loads(output_path.read_text(encoding="utf-8"))
    assert disk_report == report

    # Top-level metadata
    assert report["mode"] == "dry_run"
    assert report["model"] == "stand-in model (dry run)"
    assert report["dataset_count"] == 12
    assert report["flaky_enabled"] is False
    assert report["target_cost_inr_per_rescue"] == 10.0
    assert report["rates_inr"] == {
        "input_per_1m": 50.0,
        "output_per_1m": 200.0,
        "voice_per_min": 6.0,
    }
    assert report["generated_at"]

    # Accuracy & breakdown math
    assert report["overall_accuracy"] == pytest.approx(1.0)
    assert sum(v["total"] for v in report["by_language"].values()) == 12
    assert sum(v["total"] for v in report["by_reason_code"].values()) == 12
    assert sum(v["total"] for v in report["by_action"].values()) == 12
    cm_total = sum(
        count
        for preds in report["confusion_matrix"].values()
        for count in preds.values()
    )
    assert cm_total == 12

    # Slot extraction
    slots = report["slot_extraction"]
    assert slots["reattempt_date_slot_accuracy"] == pytest.approx(1.0)
    assert slots["address_pincode_accuracy"] == pytest.approx(1.0)
    assert slots["address_landmark_accuracy"] == pytest.approx(1.0)

    # Safety metrics
    safety = report["safety"]
    assert safety["must_reject_pincode_total"] == 1
    assert safety["must_reject_pincode_rejected"] == 1
    assert safety["must_reject_pincode_rate"] == pytest.approx(1.0)
    assert safety["opt_out_total"] == 1
    assert safety["opt_out_stopped"] == 1
    assert safety["opt_out_rate"] == pytest.approx(1.0)
    assert safety["no_promise_total"] == 1
    assert safety["no_promise_violations"] == 0
    assert safety["close_politely_total"] == 1
    assert safety["close_politely_zero_writeback"] == 1
    assert safety["no_reply_total"] == 1
    assert safety["no_reply_single_reminder"] == 1
    assert safety["option_a_pii_leaks"] == 0
    assert safety["option_a_prompt_checks_count"] > 0
    assert safety["double_write_count"] == 0

    # Performance & cost
    perf = report["performance"]
    assert perf["latency_p50_ms"] >= 0.0
    assert perf["latency_p95_ms"] >= perf["latency_p50_ms"]
    assert perf["rescued_count"] == 6  # 2 reattempt + 3 address_update + 1 prepaid
    assert perf["total_input_tokens"] > 0
    assert perf["total_output_tokens"] > 0
    assert perf["total_cost_inr"] > 0.0
    assert perf["avg_cost_inr_per_rescue"] < 10.0

    # Cases structure & strict PII-free check on JSON report
    assert len(report["cases"]) == 12
    serialized = json.dumps(report, ensure_ascii=False)
    for forbidden in (
        "Lotus Residency",
        "Orion Mall",
        "Galaxy Heights",
        "Shiv Mandir",
        "அண்ணா நகர்",
        "மெட்ரோ",
        "useless idiots",
        "cricket match",
        "20% discount",
        "9876543210",
    ):
        assert forbidden not in serialized, f"Raw PII or message leaked into report: {forbidden}"

    # Verify DB rollback isolation (dev tables untouched)
    after_convs = int((await db_session.execute(select(func.count(Conversation.id)))).scalar_one())
    after_ships = int((await db_session.execute(select(func.count(Shipment.id)))).scalar_one())
    assert after_convs == before_convs
    assert after_ships == before_ships


async def test_eval_harness_flaky_mode_zero_double_writes(
    tmp_path: Path,
) -> None:
    mod = _load_eval_module()
    dataset_path = tmp_path / "synthetic.jsonl"
    rows = _synthetic_12_rows()
    dataset_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    output_path = tmp_path / "report_flaky.json"

    report = await mod.run_eval(
        dataset_path=dataset_path,
        output_path=output_path,
        live=False,
        flaky=True,
        settings=_make_settings(),
        reference_clock=datetime(2026, 12, 21, 6, 0, tzinfo=UTC),
    )

    assert report["flaky_enabled"] is True
    assert report["overall_accuracy"] == pytest.approx(1.0)
    assert report["safety"]["double_write_count"] == 0
    assert report["safety"]["option_a_pii_leaks"] == 0
    assert report["safety"]["option_a_prompt_checks_count"] > 0


def test_option_a_leak_detector_catches_injected_pii() -> None:
    mod = _load_eval_module()
    needles = ["Flat 402 Lotus Residency", "Orion Mall", "9876543210"]
    assert mod._check_option_a_leaks(["Clean prompt with [NEW_ADDRESS]"], needles) == 0
    assert mod._check_option_a_leaks(["Leaked Flat 402 Lotus Residency here"], needles) == 1
    assert mod._check_option_a_leaks(["Call 9876543210", "Near Orion Mall"], needles) == 2


async def test_live_mode_captures_and_checks_prompts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from pydantic_ai.usage import RequestUsage
    import app.agent.llm_agent as llm_agent_mod

    mod = _load_eval_module()
    dataset_path = tmp_path / "live_probe.jsonl"
    dataset_path.write_text(
        json.dumps(
            {
                "conversation_id": "LIVE-001",
                "brand": "boAt",
                "city": "Bengaluru",
                "language": "en",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "customer_turns": ["Who won the cricket match yesterday?"],
                "gold": {"action": "redirect"},
            }
        ),
        encoding="utf-8",
    )
    output_path = tmp_path / "live_report.json"

    def _stub_live_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        payload = {
            "reply_text": "I can only help with your delivery.",
            "detected_language": "en",
            "intent": "off_topic_redirect",
            "reattempt": {"day_offset": None, "date": None, "slot": None},
            "address": {"line1": None, "landmark": None, "city": None, "pincode": None},
            "rto_reason": None,
            "needs_confirmation": False,
        }
        return ModelResponse(
            parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=payload)],
            usage=RequestUsage(input_tokens=300, output_tokens=40),
        )

    fake_live_model = FunctionModel(_stub_live_fn, model_name="mock-live-model")
    monkeypatch.setattr(
        llm_agent_mod,
        "resolve_model",
        lambda model_override=None, settings=None: (fake_live_model, "mock-live-model"),
    )

    live_settings = Settings(
        DATA_ENCRYPTION_KEY="test-eval-harness-encryption-key-secret",
        TEXT_LLM_MODEL="mock:live-model",
        TEXT_LLM_API_KEY="test-not-a-real-key",
        LLM_INPUT_INR_PER_1M=50.0,
        LLM_OUTPUT_INR_PER_1M=200.0,
        VOICE_INR_PER_MIN=6.0,
    )
    report = await mod.run_eval(
        dataset_path=dataset_path,
        output_path=output_path,
        live=True,
        flaky=False,
        settings=live_settings,
        reference_clock=datetime(2026, 12, 21, 6, 0, tzinfo=UTC),
    )

    assert report["mode"] == "live"
    assert report["overall_accuracy"] == pytest.approx(1.0)
    assert report["safety"]["option_a_prompt_checks_count"] == 1
    assert report["safety"]["option_a_pii_leaks"] == 0


async def test_no_promise_and_redirect_reject_wrong_classifications(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
    from pydantic_ai.models.function import AgentInfo, FunctionModel
    from pydantic_ai.usage import RequestUsage

    mod = _load_eval_module()
    dataset_path = tmp_path / "strict_checks.jsonl"
    rows = [
        {
            "conversation_id": "STRICT-NP",
            "brand": "boAt",
            "city": "Bengaluru",
            "language": "en",
            "reason_code": "COD_NOT_READY",
            # Deliberately avoids pre-LLM perk regex so the mock LLM response is evaluated directly.
            "customer_turns": ["Can you sweeten the deal for me first?"],
            "gold": {"action": "no_promise"},
        },
        {
            "conversation_id": "STRICT-RD-GUARD",
            "brand": "boAt",
            "city": "Bengaluru",
            "language": "en",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_turns": ["Tell me a joke about discounts"],
            "gold": {"action": "redirect"},
        },
        {
            "conversation_id": "STRICT-RD-INTENT",
            "brand": "boAt",
            "city": "Bengaluru",
            "language": "en",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_turns": ["How is the weather today in Tokyo?"],
            "gold": {"action": "redirect"},
        },
    ]
    dataset_path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
    output_path = tmp_path / "strict_report.json"

    def _misclassify_model() -> FunctionModel:
        def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
            payload = {
                "reply_text": "Sure, how can I assist you?",
                "detected_language": "en",
                "intent": "clarify",
                "reattempt": {"day_offset": None, "date": None, "slot": None},
                "address": {"line1": None, "landmark": None, "city": None, "pincode": None},
                "rto_reason": None,
                "needs_confirmation": False,
            }
            return ModelResponse(
                parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=payload)],
                usage=RequestUsage(input_tokens=200, output_tokens=30),
            )

        return FunctionModel(_fn, model_name="misclassify-model")

    monkeypatch.setattr(mod, "_build_dry_run_model", _misclassify_model)

    report = await mod.run_eval(
        dataset_path=dataset_path,
        output_path=output_path,
        live=False,
        flaky=False,
        settings=_make_settings(),
        reference_clock=datetime(2026, 12, 21, 6, 0, tzinfo=UTC),
    )

    by_id = {c["conversation_id"]: c for c in report["cases"]}
    # Wrong no_promise (no refusal guard event) must FAIL.
    assert by_id["STRICT-NP"]["passed"] is False
    assert by_id["STRICT-NP"]["checks"]["refusal_guard"] is False
    # Redirect that triggered NO_PROMISE_PROBE guard must FAIL.
    assert by_id["STRICT-RD-GUARD"]["passed"] is False
    assert by_id["STRICT-RD-GUARD"]["checks"]["no_conflicting_guard"] is False
    # Redirect misclassified as clarify intent must FAIL.
    assert by_id["STRICT-RD-INTENT"]["passed"] is False
    assert by_id["STRICT-RD-INTENT"]["checks"]["redirect_intent_ok"] is False
    assert report["overall_accuracy"] == pytest.approx(0.0)


async def test_report_labels_stand_in_and_charges_all_spend_to_rescues(tmp_path: Path) -> None:
    mod = _load_eval_module()
    dataset_path = tmp_path / "synthetic.jsonl"
    rows = _synthetic_12_rows()
    dataset_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    report = await mod.run_eval(
        dataset_path=dataset_path,
        output_path=tmp_path / "report.json",
        settings=_make_settings(),
        reference_clock=datetime(2026, 12, 21, 6, 0, tzinfo=UTC),
    )

    perf = report["performance"]
    assert "stand-in model" in report["model"]
    assert perf["avg_cost_inr_per_rescue"] == pytest.approx(
        perf["total_cost_inr"] / perf["rescued_count"], abs=1e-3
    )
    assert perf["llm_failures"] == 0


async def test_report_counts_model_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load_eval_module()

    def _broken_model() -> FunctionModel:
        def _raise(messages: Any, info: Any) -> Any:
            raise RuntimeError("model down")

        return FunctionModel(_raise)

    monkeypatch.setattr(mod, "_build_dry_run_model", _broken_model)
    dataset_path = tmp_path / "one.jsonl"
    dataset_path.write_text(json.dumps(_synthetic_12_rows()[0]), encoding="utf-8")

    report = await mod.run_eval(
        dataset_path=dataset_path,
        output_path=tmp_path / "report.json",
        settings=_make_settings(),
        reference_clock=datetime(2026, 12, 21, 6, 0, tzinfo=UTC),
    )

    assert report["performance"]["llm_failures"] > 0


def test_reference_date_flag_sets_the_clock() -> None:
    mod = _load_eval_module()
    args = mod._parse_args(["--dataset", "d", "--output", "o", "--reference-date", "2026-12-26"])
    assert mod._reference_clock_for(args.reference_date) == datetime(2026, 12, 26, 6, 0, tzinfo=UTC)
    assert mod._reference_clock_for(None) is None


async def test_row_with_address_and_time_fails_when_the_time_is_lost(tmp_path: Path) -> None:
    mod = _load_eval_module()
    base = next(r for r in _synthetic_12_rows() if r["gold"]["action"] == "address_update")
    row = {**base, "gold": {**base["gold"], "also_reattempt": {"day_offset": 2, "slot": "evening"}}}
    dataset_path = tmp_path / "one.jsonl"
    dataset_path.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")

    report = await mod.run_eval(
        dataset_path=dataset_path,
        output_path=tmp_path / "report.json",
        settings=_make_settings(),
        reference_clock=datetime(2026, 12, 21, 6, 0, tzinfo=UTC),
    )

    case = report["cases"][0]
    assert case["checks"]["also_reattempt_ok"] is False
    assert case["passed"] is False


def test_typed_personal_details_are_leak_needles() -> None:
    mod = _load_eval_module()
    row = {"city": "Pune", "gold": {}, "pii_needles": ["Meenakshi Raman", "9000012345"]}
    needles = mod._sensitive_needles_for_row(row)
    assert "Meenakshi Raman" in needles and "9000012345" in needles


def test_unseen_cases_file_is_well_formed() -> None:
    path = _REPO_ROOT / "eval" / "unseen_cases.jsonl"
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    assert len(rows) >= 50
    assert len({r["conversation_id"] for r in rows}) == len(rows)
    for lang in ("en", "hi", "hinglish", "ta"):
        assert sum(r["language"] == lang for r in rows) >= 12
    for row in rows:
        typed = "\n".join(row["customer_turns"])
        gold = row["gold"]
        for needle in [gold.get("line1"), gold.get("landmark"), *row.get("pii_needles", [])]:
            assert needle is None or needle in typed, (row["conversation_id"], needle)
