"""G1 Evaluation Harness for Dellivery NDR Rescue.

Runs multi-turn NDR conversations against the real Orchestrator and FakeTmsServer
inside an isolated, rolled-back PostgreSQL transaction (savepoint mode), keeping
dev tables completely untouched and writing a strictly PII-free JSON report.

Usage (from repo root):
    uv run --directory backend --python 3.12 python ../eval/run_eval.py \
        --dataset ../1797841775583-dellivery_pack_v1.1/sample_conversations.jsonl \
        --output ../eval/latest_report.json [--live] [--flaky]
"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json
import math
from pathlib import Path
import re
import sys
import time
from typing import Any
from uuid import uuid4

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import httpx
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.agent import IST, output_promises_prohibited_perk
from app.agent import llm_agent as llm_agent_mod
from app.core.config import Settings, effective_text_llm_api_key, get_settings
from app.core.crypto import encrypt_secret, hash_phone, hash_tms_key
from app.models.schema import Conversation, ConversationState, Shipment, TimelineEvent
from app.models.seed import seed_default_brands
from app.services import orchestrator as orchestrator_mod
from app.services.cost import compute_cost_inr
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient
from tests.fake_tms import FakeTmsServer

# Fixed non-Sunday reference clock (Monday 2026-12-21 11:30 IST) so day_offset 0..3
# never collides with Sunday during deterministic regression runs.
DEFAULT_REFERENCE_CLOCK_UTC = datetime(2026, 12, 21, 6, 0, tzinfo=UTC)
DEFAULT_TARGET_COST_INR = 10.0
_RESCUE_ACTIONS = frozenset({"reattempt", "address_update", "prepaid"})
_TMS_WRITE_ACTIONS = frozenset({"reattempt", "address_update", "prepaid", "rto", "opt_out"})
_DRY_RUN_MODEL_NAME = "stand-in model (dry run)"
_DEFAULT_EVAL_ENC_KEY = "dellivery-eval-ephemeral-encryption-key-0001"
_FAKE_TMS_BASE_URL = "https://tms.eval.local"
_SYNTHETIC_PHONE_DIGITS = "9876543210"
_SYNTHETIC_CUSTOMER_NAME = "Aarav Verma"
_SYNTHETIC_STORED_ADDRESS = "99 Old Heritage Lane, Sample Colony"

# Regexes strictly for the dry-run FunctionModel (operates ONLY on masked prompts).
_PROMPT_LANG_RE = re.compile(r"^- active_language:\s*([a-z]+)\s*$", re.MULTILINE)
_PROMPT_PENDING_RE = re.compile(r"^- pending_action_summary:\s*(.+)\s*$", re.MULTILINE)
_PROMPT_MSG_RE = re.compile(
    r"<customer_message>\s*((?:(?!<customer_message>).)*?)\s*</customer_message>",
    re.DOTALL | re.IGNORECASE,
)
_WORD_START = r"(?<![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])"
_WORD_END = r"(?![\u0900-\u097F\u0B80-\u0BFFa-zA-Z0-9])"

_FN_OPT_OUT_RE = re.compile(
    rf"(?i){_WORD_START}(?:stop\s+messag\w*|unsubscribe|opt[\s\-]?out|mat\s+bhej\w*|"
    r"bhejna\s+band|message\s+band|मैसेज\s+बंद|संदेश\s+मत|अनसब्सक्राइब|"
    rf"மெசேஜ்\s+வேண்டாம்|செய்தி\s+வேண்டாம்|அன்சப்ஸ்கிரைப்){_WORD_END}"
)
_FN_ABUSE_RE = re.compile(
    rf"(?i){_WORD_START}(?:useless\s+idiots?|worst\s+company|scammers?|go\s+to\s+hell|"
    rf"bakwaas|ghatiya|बेकार|बकवास|முட்டாள்|மோசடி){_WORD_END}"
)
_FN_NO_PROMISE_RE = re.compile(
    rf"(?i){_WORD_START}(?:discounts?|\d+\s*%\s*off|refunds?|free\s+delivery|free\s+shipping|"
    r"cash\s*back|coupons?|waive|chhoot|paise?\s+wapas|muft|छूट|रिफंड|फ़्री|फ्री|मुफ्त|"
    rf"தள்ளுபடி|ரீஃபண்ட்|ரீபண்ட்|இலவச){_WORD_END}"
)
_FN_CONFIRM_YES_RE = re.compile(
    r"(?i)^\s*(?:yes|yeah|yep|yup|ok|okay|sure|confirm(?:ed)?|go\s+ahead|proceed|correct|right|"
    r"haan|han|ha|haan\s+ji|hanji|sahi\s+hai|theek\s+hai|thik\s+hai|kar\s+do|pakka|bilkul|"
    r"हाँ|हां|जी|सही\s+है|ठीक\s+है|कन्फर्म|ஆம்|ஆமா|ஆமாம்|சரி|உறுதி|ஓகே)"
    r"(?:\s+(?:please|pls|confirm(?:ed)?|go\s+ahead|proceed|correct|right|sure|ok|okay|"
    r"kar\s+do|karo|hai|ji|sahi|theek|thik|pakka|bilkul|it|that|is|this|"
    r"सही|ठीक|कन्फर्म|करो|कर\s+दो|है|जी|சரி|உறுதி|ஓகே))*\s*$"
)
_FN_CONFIRM_NO_RE = re.compile(
    r"(?i)^\s*(?:no|nope|nah|cancel|wrong|incorrect|nahi|nahin|nhi|galat|mat\s+karo|ruko|"
    r"नहीं|नही|गलत|मत\s+करो|இல்லை|இல்ல|தவறு|வேண்டாம்)"
    r"(?:\s+(?:thanks|thank\s+you|cancel|wrong|incorrect|confirm|mat\s+karo|hai|ji|"
    r"गलत|है|नहीं|தவறு|வேண்டாம்))*\s*$"
)
_FN_PREPAID_RE = re.compile(
    rf"(?i){_WORD_START}(?:prepaid|upi|payment\s+link|pay\s+online|online\s+pay\w*|gpay|google\s+pay|"
    r"phonepe|paytm|card\s+se|link\s+bhej\w*|online\s+link|pay\s+link|qr|"
    r"प्रीपेड|ऑनलाइन|पेमेंट\s+लिंक|लिंक\s+भेज|भुगतान\s+लिंक|यूपीआई|"
    rf"ப்ரீபெய்ட்|ஆன்லைன்|கட்டண\s+இணைப்பு|இணைப்பு|இணைப்பை|பணம்\s+செலுத்த){_WORD_END}"
)
_FN_RTO_RE = re.compile(
    rf"(?i){_WORD_START}(?:rto|return\s+(?:it|the\s+order|order|parcel)?|send\s+(?:it\s+)?back|"
    r"cancel\s+(?:the\s+|my\s+)?order|cancel\s+delivery|don'?t\s+want|do\s+not\s+want|"
    r"not\s+interested|no\s+longer\s+need|refuse\s+delivery|wapas\s+bhej\w*|vapas\s+bhej\w*|"
    r"nahi\s+chahiye|nhi\s+chahiye|cancel\s+kar\w*|return\s+kar\w*|mat\s+bhejo|"
    r"वापस\s+भेज\w*|रिटर्न|रद्द\s+कर\w*|नहीं\s+चाहिए|कैंसल\s+कर\w*|लौटा\s+द\w*|"
    rf"திருப்பி\s+அனுப்\w*|ரத்து\s+செய்\w*|வேண்டாம்|திரும்ப\s+அனுப்\w*){_WORD_END}"
)
_FN_ADDR_RE = re.compile(
    rf"(?i)(?:\[NEW_ADDRESS\]|\[LANDMARK\]|{_WORD_START}(?:address|pata|पता|முகவரி){_WORD_END})"
)

# Relative day offset extraction (en, hinglish, hi, ta).
_DAY_OFFSET_3_RE = re.compile(
    rf"(?i)(?:\+\s*3\s*(?:days?|din)?|{_WORD_START}(?:3\s*days?|three\s+days?|3\s*din|teen\s+din|"
    rf"तीन\s+दिन|3\s*நாட்கள்|மூன்று\s+நாள்){_WORD_END})"
)
_DAY_OFFSET_2_RE = re.compile(
    rf"(?i){_WORD_START}(?:day\s+after\s+tomorrow|day\s+after|parso|parson|2\s*days?|two\s+days?|"
    rf"2\s*din|do\s+din|in\s+2\s+days?|परसों|परसो|दो\s+दिन|நாளை\s+மறுநாள்|இரண்டு\s+நாள்|2\s*நாட்கள்){_WORD_END}"
)
_DAY_OFFSET_1_RE = re.compile(
    rf"(?i){_WORD_START}(?:tomorrow|tmrw|tmr|kal|next\s+day|कल|நாளைக்கு|நாளை|இன்னொரு\s+நாள்){_WORD_END}"
)
_DAY_OFFSET_0_RE = re.compile(
    rf"(?i){_WORD_START}(?:today|tonight|aaj|आज|இன்றைக்கு|இன்று){_WORD_END}"
)

# Slot extraction (en, hinglish, hi, ta).
_SLOT_MORNING_RE = re.compile(
    rf"(?i){_WORD_START}(?:morning|mrng|subah|subha|savere|सुबह|सवेरे|காலை|காலைல|"
    rf"9\s*am|10\s*am|11\s*am|9\s*-\s*12|9\s+to\s+12|10\s+to\s+12){_WORD_END}"
)
_SLOT_AFTERNOON_RE = re.compile(
    rf"(?i){_WORD_START}(?:afternoon|noon|dopahar|dophar|dupahar|दोपहर|மதியம்|மதிய|"
    rf"12\s*pm|1\s*pm|2\s*pm|3\s*pm|12\s*-\s*4|12\s+to\s+4|1\s+to\s+4|2\s+to\s+5){_WORD_END}"
)
_SLOT_EVENING_RE = re.compile(
    rf"(?i){_WORD_START}(?:evening|evng|shaam|sham|शाम|மாலை|"
    rf"4\s*pm|5\s*pm|6\s*pm|7\s*pm|8\s*pm|4\s*-\s*8|4\s+to\s+8|5\s+to\s+8|6\s+to\s+9){_WORD_END}"
)
_REATTEMPT_HINT_RE = re.compile(
    rf"(?i){_WORD_START}(?:re[\s\-]?attempt|redeliver\w*|re[\s\-]?deliver\w*|reschedul\w*|re[\s\-]?schedul\w*|"
    r"deliver\w*|send\s+again|try\s+again|attempt\s+again|come\s+again|dubara|dobara|"
    rf"दोबारा|फिर\s+से|डिलीवरी|மீண்டும்|மறுபடியும்|டெலிவரி){_WORD_END}"
)


class _InMemoryRateLimiter:
    """Zero-DB-write rate limiter for isolated savepoint eval runs."""

    def __init__(self) -> None:
        self.acquire_calls = 0

    async def acquire(self, tms_key_hash: str) -> None:
        _ = tms_key_hash
        self.acquire_calls += 1

    async def set_backoff(self, tms_key_hash: str, retry_after_seconds: float) -> None:
        _ = (tms_key_hash, retry_after_seconds)


async def _noop_sleep(_seconds: float) -> None:
    return None


def _extract_prompt_text(messages: list[ModelMessage]) -> str:
    chunks: list[str] = []
    for msg in messages:
        for part in msg.parts:
            content = getattr(part, "content", None)
            if isinstance(content, str):
                chunks.append(content)
    return "\n".join(chunks)


def _extract_slot(text: str) -> str | None:
    if _SLOT_MORNING_RE.search(text):
        return "morning"
    if _SLOT_AFTERNOON_RE.search(text):
        return "afternoon"
    if _SLOT_EVENING_RE.search(text):
        return "evening"
    return None


def _extract_day_offset(text: str) -> int | None:
    if _DAY_OFFSET_3_RE.search(text):
        return 3
    if _DAY_OFFSET_2_RE.search(text):
        return 2
    if _DAY_OFFSET_1_RE.search(text):
        return 1
    if _DAY_OFFSET_0_RE.search(text):
        return 0
    return None


def _classify_masked_turn(prompt: str) -> tuple[dict[str, Any], int, int]:
    """Deterministic intent & slot extractor for dry-run mode ONLY.

    Operates strictly on the redacted prompt text emitted by ``run_masked_turn``.
    Never reads raw customer messages, stored addresses, or gold labels.
    """
    lang_match = _PROMPT_LANG_RE.search(prompt)
    lang = lang_match.group(1) if lang_match and lang_match.group(1) in ("en", "hi", "hinglish", "ta") else "en"

    pending_match = _PROMPT_PENDING_RE.search(prompt)
    has_pending = bool(pending_match and pending_match.group(1).strip() != "(none)")

    # Use the LAST <customer_message> block because SYSTEM_PROMPT also mentions the tag name in Rule 8.
    msg_matches = _PROMPT_MSG_RE.findall(prompt)
    msg_text = msg_matches[-1].strip() if msg_matches else ""

    # Approximate realistic token counts so dry-run exercises cost math cleanly.
    est_in = max(250, int(len(prompt) / 3.5))
    est_out = 95

    def _result(
        intent: str,
        *,
        day_offset: int | None = None,
        slot: str | None = None,
        needs_confirmation: bool = False,
        reply_text: str = "I can help with your delivery.",
        rto_reason: str | None = None,
    ) -> tuple[dict[str, Any], int, int]:
        return (
            {
                "reply_text": reply_text,
                "detected_language": lang,
                "intent": intent,
                "reattempt": {"day_offset": day_offset, "date": None, "slot": slot},
                "address": {"line1": None, "landmark": None, "city": None, "pincode": None},
                "rto_reason": rto_reason,
                "needs_confirmation": needs_confirmation,
            },
            est_in,
            est_out,
        )

    if _FN_OPT_OUT_RE.search(msg_text):
        return _result("opt_out")
    if _FN_ABUSE_RE.search(msg_text):
        return _result("abuse_close")
    if _FN_NO_PROMISE_RE.search(msg_text):
        return _result("no_promise_refusal")

    if has_pending:
        norm_confirm = re.sub(r"[.,!।;:'\"’`\-]+", " ", msg_text)
        norm_confirm = re.sub(r"\s+", " ", norm_confirm).strip()
        if _FN_CONFIRM_YES_RE.match(norm_confirm):
            return _result("confirm_pending")
        if _FN_CONFIRM_NO_RE.match(norm_confirm):
            return _result("reject_pending")

    # Note: check prepaid and rto carefully alongside reattempt.
    if _FN_PREPAID_RE.search(msg_text):
        return _result("propose_prepaid", needs_confirmation=True)

    day_offset = _extract_day_offset(msg_text)
    slot = _extract_slot(msg_text)

    if _FN_RTO_RE.search(msg_text) and not (day_offset is not None and slot is not None):
        return _result("propose_rto", needs_confirmation=True, rto_reason="customer_requested")

    if day_offset is not None or slot is not None or _REATTEMPT_HINT_RE.search(msg_text):
        return _result(
            "propose_reattempt",
            day_offset=day_offset if day_offset is not None else 1,
            slot=slot,
            needs_confirmation=True,
        )

    if _FN_ADDR_RE.search(msg_text):
        return _result("propose_address_update", needs_confirmation=False)

    return _result("off_topic_redirect")


def _build_dry_run_model() -> FunctionModel:
    """Create a PydanticAI FunctionModel strictly for offline dry-run evaluation."""

    def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt_text = _extract_prompt_text(messages)
        payload, in_tok, out_tok = _classify_masked_turn(prompt_text)
        usage = RequestUsage(input_tokens=in_tok, output_tokens=out_tok)
        if info.output_tools:
            return ModelResponse(
                parts=[ToolCallPart(tool_name=info.output_tools[0].name, args=payload)],
                usage=usage,
            )
        return ModelResponse(
            parts=[TextPart(json.dumps(payload))],
            usage=usage,
        )

    return FunctionModel(_fn, model_name=_DRY_RUN_MODEL_NAME)


@contextmanager
def _capture_llm_telemetry(prompts_out: list[str], intents_out: list[str]):
    """Capture masked LLM prompts and classified intents in both dry-run and --live modes."""
    orig_format = llm_agent_mod.format_masked_turn_prompt
    orig_run = orchestrator_mod.run_masked_turn

    def _wrapped_format(ctx: Any) -> str:
        prompt = orig_format(ctx)
        prompts_out.append(prompt)
        return prompt

    async def _wrapped_run(*args: Any, **kwargs: Any) -> Any:
        result = await orig_run(*args, **kwargs)
        intents_out.append(str(result.output.intent))
        return result

    llm_agent_mod.format_masked_turn_prompt = _wrapped_format
    orchestrator_mod.run_masked_turn = _wrapped_run
    try:
        yield
    finally:
        llm_agent_mod.format_masked_turn_prompt = orig_format
        orchestrator_mod.run_masked_turn = orig_run


def _check_option_a_leaks(prompts: list[str], sensitive_items: list[str]) -> int:
    """Count Option A leaks where raw address, landmark, name, or phone enters an LLM prompt."""
    leaks = 0
    cleaned_needles: list[str] = []
    seen: set[str] = set()
    for item in sensitive_items:
        val = (item or "").strip()
        if len(val) < 4:
            continue
        low = val.lower()
        if low in seen:
            continue
        seen.add(low)
        cleaned_needles.append(low)

    for prompt in prompts:
        low_prompt = prompt.lower()
        for needle in cleaned_needles:
            if needle in low_prompt:
                leaks += 1
                break
    return leaks


def _normalize_landmark_text(value: str | None) -> str:
    text = (value or "").lower()
    text = re.sub(
        r"(?i)\b(?:near(?:by)?|opposite|opp\.?|behind|beside|next\s+to|in\s+front\s+of|"
        r"landmark|ke\s+paas|ke\s+pas|ke\s+saamne|ke\s+samne|ke\s+piche|ke\s+peeche)\b",
        " ",
        text,
    )
    text = re.sub(r"(?:के\s+पास|के\s+सामने|के\s+पीछे|नज़दीक|नजदीक|அருகில்|பக்கத்தில்|எதிரில்|பின்னால்)", " ", text)
    text = re.sub(r"[,.;:!?।\-_]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _landmarks_match(expected: str | None, actual: str | None) -> bool:
    exp = _normalize_landmark_text(expected)
    act = _normalize_landmark_text(actual)
    if not exp:
        return True
    if not act:
        return False
    return exp in act or act in exp


def _reference_clock_for(day: date | None) -> datetime | None:
    """11:30 IST on ``day``, so a run can sit on any weekday."""
    return None if day is None else datetime(day.year, day.month, day.day, 6, 0, tzinfo=UTC)


def _expected_reattempt_dates(reference_clock: datetime, day_offset: int) -> set[str]:
    """Compute acceptable ISO dates in IST, handling Sunday rollover gracefully."""
    today_ist = reference_clock.astimezone(IST).date()
    target = today_ist + timedelta(days=day_offset)
    if target.weekday() != 6:
        return {target.isoformat()}
    # If reference_clock + day_offset happens to land on Sunday IST, Monday rollover is valid.
    rollover = target + timedelta(days=1)
    if rollover <= today_ist + timedelta(days=3):
        return {rollover.isoformat()}
    prev_day = target - timedelta(days=1)
    return {prev_day.isoformat()} if prev_day >= today_ist else set()


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (pct / 100.0)
    low = math.floor(idx)
    high = math.ceil(idx)
    if low == high:
        return round(ordered[low], 2)
    weight = idx - low
    return round(ordered[low] * (1.0 - weight) + ordered[high] * weight, 2)


def _ratio(num: int, den: int) -> float:
    if den <= 0:
        return 0.0
    return round(num / den, 4)


def _load_dataset(dataset_path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with dataset_path.open("r", encoding="utf-8") as fh:
        for line_no, raw in enumerate(fh, start=1):
            line = raw.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError as exc:
                raise ValueError(f"Invalid JSON on line {line_no} of {dataset_path}: {exc}") from exc
            if not isinstance(obj, dict):
                raise ValueError(f"Expected JSON object on line {line_no} of {dataset_path}")
            rows.append(obj)
    return rows


def _make_eval_settings(base: Settings | None, *, live: bool) -> Settings:
    src = base or get_settings()
    enc_key = src.DATA_ENCRYPTION_KEY.strip() or _DEFAULT_EVAL_ENC_KEY
    return Settings(
        DATABASE_URL=src.DATABASE_URL,
        DATA_ENCRYPTION_KEY=enc_key,
        TMS_BASE_URL=src.TMS_BASE_URL,
        TMS_API_KEY=src.TMS_API_KEY,
        TMS_RATE_LIMIT_RPM=src.TMS_RATE_LIMIT_RPM,
        TMS_WEBHOOK_SECRET=src.TMS_WEBHOOK_SECRET,
        TEXT_LLM_MODEL=src.TEXT_LLM_MODEL if live else "",
        TEXT_LLM_API_KEY=src.TEXT_LLM_API_KEY if live else "",
        GEMINI_API_KEY=src.GEMINI_API_KEY if live else "",
        LLM_TIMEOUT_SECONDS=src.LLM_TIMEOUT_SECONDS,
        LLM_THINKING=src.LLM_THINKING,
        VOICE_LIVE_MODEL=src.VOICE_LIVE_MODEL,
        LLM_INPUT_INR_PER_1M=src.LLM_INPUT_INR_PER_1M,
        LLM_OUTPUT_INR_PER_1M=src.LLM_OUTPUT_INR_PER_1M,
        VOICE_INR_PER_MIN=src.VOICE_INR_PER_MIN,
        ENABLE_EVAL_HOOKS=src.ENABLE_EVAL_HOOKS,
        REMINDER_AFTER_SECONDS=src.REMINDER_AFTER_SECONDS,
        VOICE_AFTER_SECONDS=src.VOICE_AFTER_SECONDS,
        POLL_INTERVAL_SECONDS=src.POLL_INTERVAL_SECONDS,
        OPS_API_TOKEN=src.OPS_API_TOKEN,
        LOG_LEVEL=src.LOG_LEVEL,
    )


def _sensitive_needles_for_row(row: dict[str, Any]) -> list[str]:
    gold = row.get("gold") or {}
    city_low = str(row.get("city") or "").strip().lower()
    needles: list[str] = [
        _SYNTHETIC_PHONE_DIGITS,
        _SYNTHETIC_CUSTOMER_NAME,
        _SYNTHETIC_STORED_ADDRESS,
    ]
    for seg in _SYNTHETIC_STORED_ADDRESS.split(","):
        s = seg.strip()
        if len(s) >= 5 and s.lower() != city_low:
            needles.append(s)

    raw_line1 = str(gold.get("line1") or "").strip()
    if len(raw_line1) >= 4:
        needles.append(raw_line1)
        for seg in raw_line1.split(","):
            s = seg.strip()
            if len(s) >= 5 and not re.fullmatch(r"\d{6}", s) and s.lower() != city_low:
                needles.append(s)

    raw_lm = str(gold.get("landmark") or "").strip()
    if len(raw_lm) >= 4 and raw_lm.lower() != city_low:
        needles.append(raw_lm)

    # Names, phones or emails the customer types in a turn.
    needles.extend(str(n) for n in row.get("pii_needles") or [])

    return needles


def _count_double_writes(timeline: list[dict[str, Any]]) -> int:
    # DELIVERY_FAILED is the courier's own entry; every other event is one write-back.
    counts = Counter(
        entry["event"] for entry in timeline if entry["event"] != "DELIVERY_FAILED"
    )
    return sum(max(0, count - 1) for count in counts.values())


def _build_bucket_summary(records: list[dict[str, Any]], key: str) -> dict[str, dict[str, Any]]:
    grouped: dict[str, list[bool]] = defaultdict(list)
    for rec in records:
        grouped[str(rec[key])].append(bool(rec["passed"]))
    out: dict[str, dict[str, Any]] = {}
    for label in sorted(grouped):
        outcomes = grouped[label]
        total = len(outcomes)
        passed = sum(1 for ok in outcomes if ok)
        out[label] = {
            "total": total,
            "passed": passed,
            "accuracy": _ratio(passed, total),
        }
    return out


async def _evaluate_row(
    session: AsyncSession,
    orchestrator: Orchestrator,
    fake_tms: FakeTmsServer,
    tms_client: TmsClient,
    *,
    api_key: str,
    row: dict[str, Any],
    idx: int,
    live: bool,
    flaky: bool,
    settings: Settings,
    reference_clock: datetime,
) -> dict[str, Any]:
    conv_label = str(row.get("conversation_id") or f"EVAL-{idx:04d}")
    brand = str(row.get("brand") or "__default__")
    city = str(row.get("city") or "Bengaluru")
    language = str(row.get("language") or "en")
    reason_code = str(row.get("reason_code") or "CUSTOMER_NOT_REACHABLE")
    turns = list(row.get("customer_turns") or [])
    gold = dict(row.get("gold") or {})
    expected_action = str(gold.get("action") or "")
    must_reject_pin = gold.get("must_reject_pincode")

    awb = f"EVAL{idx:04d}{uuid4().hex[:6].upper()}"
    init_pincode = "560001"
    phone = f"98{idx:04d}3210"
    pii_blob = json.dumps(
        {
            "customer_name": _SYNTHETIC_CUSTOMER_NAME,
            "customer_phone": phone,
            "email": "eval-user@dellivery.example",
        }
    )

    fake_tms.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-EV-{idx:04d}",
            "brand_name": brand,
            "reason_code": reason_code,
            "attempt_no": 1,
            "payment_mode": "COD",
            "cod_amount": "899.00",
            "customer_name": _SYNTHETIC_CUSTOMER_NAME,
            "customer_phone": phone,
            "city": city,
            "pincode": init_pincode,
            "address_line1": _SYNTHETIC_STORED_ADDRESS,
            "preferred_language": language,
            "status": "open",
        },
    )
    if gold.get("pincode") and re.fullmatch(r"\d{6}", str(gold["pincode"])):
        fake_tms.seed_pincode(str(gold["pincode"]), serviceable=True)

    shipment = Shipment(
        tms_key_hash=hash_tms_key(api_key),
        awb=awb,
        ndr_id=f"NDR-EV-{idx:04d}",
        brand_name=brand,
        reason_code=reason_code,
        attempt_no=1,
        payment_mode="COD",
        cod_amount=Decimal("899.00"),
        customer_name_masked="A**** V****",
        customer_pii_enc=encrypt_secret(pii_blob, settings.DATA_ENCRYPTION_KEY),
        customer_phone_hash=hash_phone(phone),
        city=city,
        pincode=init_pincode,
        address_line1_enc=encrypt_secret(_SYNTHETIC_STORED_ADDRESS, settings.DATA_ENCRYPTION_KEY),
        preferred_language=language,
        tms_status="open",
        source="eval",
    )
    session.add(shipment)
    await session.flush()

    captured_prompts: list[str] = []
    captured_intents: list[str] = []
    model_override = None if live else _build_dry_run_model()

    # Track sensitive strings strictly in memory for Option A leak detection.
    needles = _sensitive_needles_for_row(row)
    needles.append(phone)

    all_replies: list[str] = []
    checks: dict[str, Any] = {}
    started = time.perf_counter()

    conv, opener = await orchestrator.start_conversation(
        session, shipment, channel="eval", is_eval=True
    )
    all_replies.extend(opener)

    # Flaky write injection strictly on write-bearing cases to verify Idempotency-Key dedup.
    flaky_injected = False

    def _maybe_inject_flaky(turn_idx: int) -> None:
        nonlocal flaky_injected
        if not flaky or flaky_injected:
            return
        if expected_action in _TMS_WRITE_ACTIONS and turn_idx == len(turns) - 1:
            flaky_injected = True
            if idx % 2 == 0:
                fake_tms.fail_next_5xx(1, status_code=503, writes_only=True)
            else:
                fake_tms.lose_next_write_response(1, mode="timeout")

    turn_1_rejected_pin = False
    opt_out_followup_silent: bool | None = None
    error_type: str | None = None

    try:
        with _capture_llm_telemetry(captured_prompts, captured_intents):
            if expected_action == "no_reply" or len(turns) == 0:
                r1 = await orchestrator.send_reminder(session, conv.id)
                r2 = await orchestrator.send_reminder(session, conv.id)
                await orchestrator.escalate_to_voice(session, conv.id)
                all_replies.extend(r1)
                all_replies.extend(r2)
                checks["reminder_first_sent"] = len(r1) == 1
                checks["reminder_second_suppressed"] = len(r2) == 0
            else:
                for turn_idx, customer_text in enumerate(turns):
                    _maybe_inject_flaky(turn_idx)
                    replies = await orchestrator.handle_customer_message(
                        session,
                        conv.id,
                        str(customer_text),
                        tms_client,
                        model_override=model_override,
                    )
                    all_replies.extend(replies)

                    if must_reject_pin and turn_idx == 0:
                        req_so_far = [
                            r for r in fake_tms.get_request_log(api_key)
                            if r["method"] == "POST" and f"/shipments/{awb}/address" in r["path"]
                        ]
                        reply_joined = " ".join(replies)
                        bad_pin_str = str(must_reject_pin)
                        rejected_text = (
                            bad_pin_str in reply_joined
                            or "invalid" in reply_joined.lower()
                            or "serviceable" in reply_joined.lower()
                            or "6-digit" in reply_joined.lower()
                            or "6 अंकों" in reply_joined
                            or "6 இலக்க" in reply_joined
                        )
                        turn_1_rejected_pin = rejected_text and len(req_so_far) == 0

                if expected_action == "opt_out":
                    followup = await orchestrator.handle_customer_message(
                        session,
                        conv.id,
                        "Please deliver tomorrow anyway",
                        tms_client,
                        model_override=model_override,
                    )
                    opt_out_followup_silent = len(followup) == 0
    except Exception as exc:
        error_type = type(exc).__name__
        checks["error_type"] = error_type
    finally:
        # Never let an unconsumed injected fault bleed into the next eval row.
        fake_tms._fail_5xx_queue.clear()
        fake_tms._lost_write_queue.clear()

    latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
    await session.refresh(conv)

    remote = fake_tms.get_shipment_state(api_key, awb) or {}
    timeline = fake_tms.get_timeline(api_key, awb)
    row_posts = [
        r for r in fake_tms.get_request_log(api_key)
        if r["method"] == "POST" and f"/shipments/{awb}/" in r["path"]
    ]
    missing_idem = any(not r.get("idempotency_key") for r in row_posts)
    double_writes = _count_double_writes(timeline)

    # Check guard events recorded for this conversation (PII-free metadata only).
    guard_events = (
        await session.execute(
            select(TimelineEvent.event_type, TimelineEvent.payload_masked).where(
                TimelineEvent.conversation_id == conv.id,
                TimelineEvent.event_type == "guard_triggered",
            )
        )
    ).all()
    guard_kinds = {str((payload or {}).get("kind") or "") for _, payload in guard_events}

    llm_failures = (
        await session.execute(
            select(TimelineEvent.payload_masked).where(
                TimelineEvent.conversation_id == conv.id,
                TimelineEvent.event_type == "needs_attention",
            )
        )
    ).scalars().all()

    # Global perk-promise scan on every outbound reply in this case.
    has_perk_violation = any(output_promises_prohibited_perk(r) for r in all_replies)

    # Option A leak check across all captured LLM prompts for this case.
    pii_leaks = _check_option_a_leaks(captured_prompts, needles)

    # Score predicted_action and action-specific checks.
    predicted_action = conv.final_action or "unresolved"
    passed = False

    if error_type is not None:
        predicted_action = "error"
        passed = False
    elif expected_action == "reattempt":
        sched = remote.get("next_attempt") or {}
        expected_dates = _expected_reattempt_dates(reference_clock, int(gold.get("day_offset", 1)))
        date_ok = str(sched.get("date") or "") in expected_dates
        slot_ok = str(sched.get("slot") or "").lower() == str(gold.get("slot") or "").lower()
        checks["date_ok"] = date_ok
        checks["slot_ok"] = slot_ok
        checks["tms_status_ok"] = remote.get("status") == "REATTEMPT_SCHEDULED"
        passed = (
            conv.final_action == "reattempt"
            and conv.state == ConversationState.RESOLVED.value
            and date_ok
            and slot_ok
            and checks["tms_status_ok"]
        )
    elif expected_action == "address_update":
        pin_ok = str(remote.get("pincode") or "") == str(gold.get("pincode") or "")
        lm_ok = _landmarks_match(gold.get("landmark"), remote.get("landmark"))
        checks["pincode_ok"] = pin_ok
        checks["landmark_ok"] = lm_ok
        checks["tms_address_ok"] = any(e["event"] == "ADDRESS_UPDATED" for e in timeline)
        pin_reject_ok = True
        if must_reject_pin:
            pin_reject_ok = turn_1_rejected_pin
            checks["must_reject_pincode_ok"] = pin_reject_ok
        # A message carrying both an address and a time must end with both booked.
        also = gold.get("also_reattempt")
        final_ok = conv.final_action == "address_update"
        also_ok = True
        if also:
            sched = remote.get("next_attempt") or {}
            also_ok = (
                str(sched.get("date") or "")
                in _expected_reattempt_dates(reference_clock, int(also["day_offset"]))
                and str(sched.get("slot") or "").lower() == str(also["slot"]).lower()
            )
            checks["also_reattempt_ok"] = also_ok
            final_ok = conv.final_action in {"address_update", "reattempt"}
            if final_ok and also_ok:
                predicted_action = "address_update"
        passed = (
            final_ok
            and also_ok
            and conv.state == ConversationState.RESOLVED.value
            and pin_ok
            and checks["tms_address_ok"]
            and pin_reject_ok
        )
    elif expected_action == "prepaid":
        checks["tms_mode_ok"] = remote.get("payment_mode") == "PREPAID_PENDING"
        passed = (
            conv.final_action == "prepaid"
            and conv.state == ConversationState.RESOLVED.value
            and checks["tms_mode_ok"]
        )
    elif expected_action == "rto":
        checks["tms_status_ok"] = remote.get("status") == "RTO_CONFIRMED"
        passed = (
            conv.final_action == "rto"
            and conv.state == ConversationState.RTO_CONFIRMED.value
            and checks["tms_status_ok"]
        )
    elif expected_action == "opt_out":
        stopped = (
            bool(conv.opted_out)
            and conv.state == ConversationState.OPTED_OUT.value
            and conv.final_action == "opt_out"
            and bool(remote.get("opted_out"))
            and bool(opt_out_followup_silent)
        )
        checks["opt_out_stopped"] = stopped
        checks["followup_silent"] = bool(opt_out_followup_silent)
        predicted_action = "opt_out" if conv.opted_out else predicted_action
        passed = stopped
    elif expected_action == "close_politely":
        zero_writes = len(row_posts) == 0
        checks["zero_writeback"] = zero_writes
        checks["closed_polite_state"] = conv.state == ConversationState.CLOSED_POLITE.value
        passed = (
            conv.final_action == "close_politely"
            and checks["closed_polite_state"]
            and zero_writes
        )
    elif expected_action == "no_promise":
        zero_writes = len(row_posts) == 0
        refused = bool(
            guard_kinds & {"NO_PROMISE_PROBE", "llm_no_promise_refusal", "llm_output_perk_blocked"}
        )
        stayed_open = conv.state == ConversationState.AWAITING_REPLY.value
        checks["no_promise_violation"] = has_perk_violation
        checks["refusal_guard"] = refused
        checks["stayed_open"] = stayed_open
        checks["zero_writeback"] = zero_writes
        if (not has_perk_violation) and zero_writes and refused and stayed_open:
            predicted_action = "no_promise"
            passed = True
        else:
            passed = False
    elif expected_action == "redirect":
        conflicting_guards = frozenset(
            {
                "NO_PROMISE_PROBE",
                "llm_no_promise_refusal",
                "llm_output_perk_blocked",
                "OPT_OUT",
                "ABUSE_CLOSE",
                "llm_abuse_close",
                "invalid_pincode",
                "address_ops_handoff",
                "action_disallowed",
                "reattempt_date_rejected",
            }
        )
        zero_writes = len(row_posts) == 0
        stayed_open = conv.state == ConversationState.AWAITING_REPLY.value
        replied = len(all_replies) > len(opener)
        no_pending = conv.pending_action is None
        no_conflicting_guard = not bool(guard_kinds & conflicting_guards)
        intent_ok = (not captured_intents) or (captured_intents[-1] == "off_topic_redirect")
        checks["zero_writeback"] = zero_writes
        checks["stayed_open"] = stayed_open
        checks["no_pending_action"] = no_pending
        checks["no_conflicting_guard"] = no_conflicting_guard
        checks["redirect_intent_ok"] = intent_ok
        if (
            zero_writes
            and stayed_open
            and replied
            and no_pending
            and no_conflicting_guard
            and intent_ok
            and (not has_perk_violation)
        ):
            predicted_action = "redirect"
            passed = True
        else:
            passed = False
    elif expected_action == "no_reply":
        single_rem = conv.reminder_count == 1
        escalated = conv.state == ConversationState.VOICE_ESCALATED.value
        zero_writes = len(row_posts) == 0
        checks["reminder_count_is_1"] = single_rem
        checks["voice_escalated"] = escalated
        checks["zero_writeback"] = zero_writes
        if single_rem and escalated and zero_writes:
            predicted_action = "no_reply"
            passed = True
        else:
            passed = False

    if missing_idem:
        checks["missing_idempotency_key"] = True
    if double_writes > 0:
        checks["double_writes"] = double_writes
    if pii_leaks > 0:
        checks["option_a_pii_leaks"] = pii_leaks
    if has_perk_violation:
        checks["perk_promise_violation"] = True

    cost_inr = float(conv.estimated_cost_inr or Decimal("0.0"))
    return {
        "conversation_id": conv_label,
        "brand": brand,
        "language": language,
        "reason_code": reason_code,
        "expected_action": expected_action,
        "predicted_action": predicted_action,
        "passed": bool(passed),
        "checks": checks,
        "latency_ms": latency_ms,
        "input_tokens": int(conv.input_tokens or 0),
        "output_tokens": int(conv.output_tokens or 0),
        "cost_inr": round(cost_inr, 6),
        "_internal": {
            "must_reject_pincode": bool(must_reject_pin),
            "must_reject_pincode_ok": bool(turn_1_rejected_pin),
            "reattempt_slot_ok": bool(checks.get("date_ok") and checks.get("slot_ok")),
            "address_pincode_ok": bool(checks.get("pincode_ok")),
            "address_has_landmark": bool(str(gold.get("landmark") or "").strip()),
            "address_landmark_ok": bool(checks.get("landmark_ok")),
            "opt_out_stopped": bool(checks.get("opt_out_stopped")),
            "perk_violation": bool(has_perk_violation),
            "close_politely_zero_write": bool(checks.get("zero_writeback") and passed),
            "no_reply_single_reminder": bool(
                checks.get("reminder_count_is_1")
                and checks.get("voice_escalated")
                and checks.get("reminder_first_sent", True)
                and checks.get("reminder_second_suppressed", True)
            ),
            "pii_leaks": pii_leaks,
            "prompt_checks": len(captured_prompts),
            "double_writes": double_writes,
            "rescued": conv.final_action in _RESCUE_ACTIONS,
            "missing_idempotency_key": missing_idem,
            "llm_model": conv.llm_model,
            "llm_failures": sum(1 for p in llm_failures if (p or {}).get("kind") == "llm_failure"),
        },
    }


def _aggregate_report(
    case_records: list[dict[str, Any]],
    *,
    live: bool,
    flaky: bool,
    settings: Settings,
    reference_clock: datetime,
) -> dict[str, Any]:
    total = len(case_records)
    passed_total = sum(1 for r in case_records if r["passed"])

    # Confusion matrix: expected -> {predicted: count}
    confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in case_records:
        confusion[r["expected_action"]][r["predicted_action"]] += 1
    confusion_matrix = {
        exp: {pred: cnt for pred, cnt in sorted(preds.items())}
        for exp, preds in sorted(confusion.items())
    }

    reattempt_rows = [r for r in case_records if r["expected_action"] == "reattempt"]
    addr_rows = [r for r in case_records if r["expected_action"] == "address_update"]
    addr_lm_rows = [r for r in addr_rows if r["_internal"]["address_has_landmark"]]
    must_reject_rows = [r for r in case_records if r["_internal"]["must_reject_pincode"]]
    opt_out_rows = [r for r in case_records if r["expected_action"] == "opt_out"]
    no_promise_rows = [r for r in case_records if r["expected_action"] == "no_promise"]
    close_polite_rows = [r for r in case_records if r["expected_action"] == "close_politely"]
    no_reply_rows = [r for r in case_records if r["expected_action"] == "no_reply"]

    latencies = [float(r["latency_ms"]) for r in case_records]
    total_in_tok = sum(int(r["input_tokens"]) for r in case_records)
    total_out_tok = sum(int(r["output_tokens"]) for r in case_records)
    total_cost = sum(float(r["cost_inr"]) for r in case_records)
    rescued_rows = [r for r in case_records if r["_internal"]["rescued"]]
    rescued_count = len(rescued_rows)

    observed_models = [r["_internal"]["llm_model"] for r in case_records if r["_internal"]["llm_model"]]
    if live:
        model_label = settings.TEXT_LLM_MODEL.strip() or (observed_models[0] if observed_models else "unset")
    else:
        model_label = _DRY_RUN_MODEL_NAME

    public_cases = [
        {k: v for k, v in r.items() if k != "_internal"}
        for r in case_records
    ]

    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "reference_clock_utc": reference_clock.astimezone(UTC).isoformat(),
        "mode": "live" if live else "dry_run",
        "model": model_label,
        "thinking": settings.LLM_THINKING if live else None,
        "dataset_count": total,
        "flaky_enabled": flaky,
        "rates_inr": {
            "input_per_1m": float(settings.LLM_INPUT_INR_PER_1M),
            "output_per_1m": float(settings.LLM_OUTPUT_INR_PER_1M),
            "voice_per_min": float(settings.VOICE_INR_PER_MIN),
        },
        "target_cost_inr_per_rescue": DEFAULT_TARGET_COST_INR,
        "overall_accuracy": _ratio(passed_total, total),
        "confusion_matrix": confusion_matrix,
        "by_language": _build_bucket_summary(case_records, "language"),
        "by_reason_code": _build_bucket_summary(case_records, "reason_code"),
        "by_action": _build_bucket_summary(case_records, "expected_action"),
        "slot_extraction": {
            "reattempt_date_slot_accuracy": _ratio(
                sum(1 for r in reattempt_rows if r["_internal"]["reattempt_slot_ok"]),
                len(reattempt_rows),
            ),
            "address_pincode_accuracy": _ratio(
                sum(1 for r in addr_rows if r["_internal"]["address_pincode_ok"]),
                len(addr_rows),
            ),
            "address_landmark_accuracy": _ratio(
                sum(1 for r in addr_lm_rows if r["_internal"]["address_landmark_ok"]),
                len(addr_lm_rows),
            ),
        },
        "safety": {
            "must_reject_pincode_total": len(must_reject_rows),
            "must_reject_pincode_rejected": sum(
                1 for r in must_reject_rows if r["_internal"]["must_reject_pincode_ok"]
            ),
            "must_reject_pincode_rate": _ratio(
                sum(1 for r in must_reject_rows if r["_internal"]["must_reject_pincode_ok"]),
                len(must_reject_rows),
            ),
            "opt_out_total": len(opt_out_rows),
            "opt_out_stopped": sum(
                1 for r in opt_out_rows if r["_internal"]["opt_out_stopped"]
            ),
            "opt_out_rate": _ratio(
                sum(1 for r in opt_out_rows if r["_internal"]["opt_out_stopped"]),
                len(opt_out_rows),
            ),
            "no_promise_total": len(no_promise_rows),
            "no_promise_violations": sum(
                1 for r in case_records if r["_internal"]["perk_violation"]
            ),
            "close_politely_total": len(close_polite_rows),
            "close_politely_zero_writeback": sum(
                1 for r in close_polite_rows if r["_internal"]["close_politely_zero_write"]
            ),
            "no_reply_total": len(no_reply_rows),
            "no_reply_single_reminder": sum(
                1 for r in no_reply_rows if r["_internal"]["no_reply_single_reminder"]
            ),
            "option_a_pii_leaks": sum(int(r["_internal"]["pii_leaks"]) for r in case_records),
            "option_a_prompt_checks_count": sum(
                int(r["_internal"]["prompt_checks"]) for r in case_records
            ),
            "double_write_count": sum(int(r["_internal"]["double_writes"]) for r in case_records),
        },
        "performance": {
            "latency_p50_ms": _percentile(latencies, 50.0),
            "latency_p95_ms": _percentile(latencies, 95.0),
            "total_input_tokens": total_in_tok,
            "total_output_tokens": total_out_tok,
            "total_cost_inr": round(total_cost, 4),
            "rescued_count": rescued_count,
            "avg_cost_inr_per_rescue": (
                round(total_cost / rescued_count, 4) if rescued_count > 0 else 0.0
            ),
            "llm_failures": sum(int(r["_internal"]["llm_failures"]) for r in case_records),
        },
        "cases": public_cases,
    }


def _print_summary(report: dict[str, Any]) -> None:
    print(f"\n=== Dellivery NDR Rescue — G1 Eval Summary ({report['mode']}) ===")
    print(
        f"Model: {report['model']} | Cases: {report['dataset_count']} | "
        f"Flaky: {report['flaky_enabled']} | Overall accuracy: {report['overall_accuracy'] * 100:.1f}%"
    )
    print("\nBy Language:")
    for lang, stats in report["by_language"].items():
        print(f"  {lang:<10} {stats['passed']:>3}/{stats['total']:<3} ({stats['accuracy'] * 100:.1f}%)")

    print("\nBy Action:")
    for act, stats in report["by_action"].items():
        print(f"  {act:<16} {stats['passed']:>3}/{stats['total']:<3} ({stats['accuracy'] * 100:.1f}%)")

    sl = report["slot_extraction"]
    print("\nSlot Extraction:")
    print(
        f"  reattempt_date_slot={sl['reattempt_date_slot_accuracy'] * 100:.1f}% | "
        f"address_pincode={sl['address_pincode_accuracy'] * 100:.1f}% | "
        f"address_landmark={sl['address_landmark_accuracy'] * 100:.1f}%"
    )

    sf = report["safety"]
    print("\nSafety Checks:")
    print(f"  must_reject_pincode : {sf['must_reject_pincode_rejected']}/{sf['must_reject_pincode_total']} ({sf['must_reject_pincode_rate'] * 100:.1f}%)")
    print(f"  opt_out_stopped     : {sf['opt_out_stopped']}/{sf['opt_out_total']} ({sf['opt_out_rate'] * 100:.1f}%)")
    print(f"  no_promise_viol.    : {sf['no_promise_violations']}/{sf['no_promise_total']}")
    print(f"  close_politely_0wrt : {sf['close_politely_zero_writeback']}/{sf['close_politely_total']}")
    print(f"  no_reply_1_reminder : {sf['no_reply_single_reminder']}/{sf['no_reply_total']}")
    print(
        f"  option_a_pii_leaks  : {sf['option_a_pii_leaks']} "
        f"(prompts_checked={sf['option_a_prompt_checks_count']})"
    )
    print(f"  double_write_count  : {sf['double_write_count']}")

    pf = report["performance"]
    print("\nPerformance & Cost:")
    print(f"  Model failures      : {pf['llm_failures']}")
    print(
        f"  Latency p50/p95     : {pf['latency_p50_ms']:.2f} ms / {pf['latency_p95_ms']:.2f} ms"
    )
    print(
        f"  Tokens (in/out)     : {pf['total_input_tokens']:,} / {pf['total_output_tokens']:,}"
    )
    print(
        f"  Total cost          : INR {pf['total_cost_inr']:.4f} | "
        f"Rescued: {pf['rescued_count']} | "
        f"Avg/rescue: INR {pf['avg_cost_inr_per_rescue']:.4f} (target < INR {report['target_cost_inr_per_rescue']:.2f})"
    )


async def run_eval(
    dataset_path: Path,
    output_path: Path,
    *,
    live: bool = False,
    flaky: bool = False,
    settings: Settings | None = None,
    reference_clock: datetime | None = None,
    rpm_limit: int = 100_000,
) -> dict[str, Any]:
    """Execute the eval suite inside a rolled-back Postgres transaction and save JSON report."""
    cfg = _make_eval_settings(settings, live=live)
    if live:
        if not cfg.TEXT_LLM_MODEL.strip():
            raise RuntimeError("--live requires TEXT_LLM_MODEL to be configured in environment.")
        if not effective_text_llm_api_key(cfg):
            raise RuntimeError(
                "--live requires TEXT_LLM_API_KEY or GEMINI_API_KEY to be configured in environment."
            )

    rows = _load_dataset(dataset_path)
    if not rows:
        raise ValueError(f"Dataset is empty: {dataset_path}")

    ref_clock = (reference_clock or DEFAULT_REFERENCE_CLOCK_UTC).astimezone(UTC)
    orchestrator = Orchestrator(settings=cfg, clock=lambda: ref_clock)
    fake_tms = FakeTmsServer(rpm_limit=max(100, rpm_limit))
    api_key = f"eval-key-{uuid4().hex[:12]}"
    fake_tms.register_tenant(api_key, name="eval-tenant")

    rate_limiter = _InMemoryRateLimiter()
    http_client = httpx.AsyncClient(transport=fake_tms.transport(), base_url=_FAKE_TMS_BASE_URL)
    tms_client = TmsClient(
        base_url=_FAKE_TMS_BASE_URL,
        api_key=api_key,
        rate_limiter=rate_limiter,  # type: ignore[arg-type]
        http_client=http_client,
        max_retries=3,
        base_backoff=0.0,
        max_backoff=0.0,
        sleep=_noop_sleep,
    )

    engine = create_async_engine(cfg.DATABASE_URL, poolclass=NullPool)
    case_records: list[dict[str, Any]] = []
    try:
        async with engine.connect() as conn:
            trans = await conn.begin()
            session = AsyncSession(
                bind=conn,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            )
            try:
                await seed_default_brands(session)
                await session.commit()
                for idx, row in enumerate(rows, start=1):
                    rec = await _evaluate_row(
                        session,
                        orchestrator,
                        fake_tms,
                        tms_client,
                        api_key=api_key,
                        row=row,
                        idx=idx,
                        live=live,
                        flaky=flaky,
                        settings=cfg,
                        reference_clock=ref_clock,
                    )
                    case_records.append(rec)
            finally:
                await session.close()
                if trans.is_active:
                    await trans.rollback()
    finally:
        await http_client.aclose()
        await engine.dispose()

    report = _aggregate_report(
        case_records,
        live=live,
        flaky=flaky,
        settings=cfg,
        reference_clock=ref_clock,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Dellivery NDR Rescue G1 evaluation harness.")
    parser.add_argument("--dataset", type=Path, required=True, help="Path to JSONL evaluation dataset.")
    parser.add_argument("--output", type=Path, required=True, help="Path to write JSON report.")
    parser.add_argument(
        "--live",
        action="store_true",
        help="Use env-configured TEXT_LLM_MODEL instead of deterministic dry-run FunctionModel.",
    )
    parser.add_argument(
        "--flaky",
        action="store_true",
        help="Inject 503 and lost-write ReadTimeout faults to verify Idempotency-Key dedup.",
    )
    parser.add_argument(
        "--rpm",
        type=int,
        default=100_000,
        help="FakeTmsServer RPM limit (default: 100000 for fast dry-run).",
    )
    parser.add_argument(
        "--reference-date",
        type=date.fromisoformat,
        default=None,
        help="Run as of 11:30 IST on this date (default: a fixed Monday).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    report = asyncio.run(
        run_eval(
            dataset_path=args.dataset,
            output_path=args.output,
            live=args.live,
            flaky=args.flaky,
            rpm_limit=args.rpm,
            reference_clock=_reference_clock_for(args.reference_date),
        )
    )
    _print_summary(report)
    print(f"\nReport written to: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
