"""IST re-attempt date window, Sunday rollover, pincode, and delivery slot validators."""

import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
PINCODE_RE = re.compile(r"^[0-9]{6}$")
ISO_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
VALID_SLOTS = frozenset({"morning", "afternoon", "evening"})
MAX_REATTEMPT_DAYS = 3


def is_valid_pincode_format(pincode: str | None) -> bool:
    """Return True iff pincode matches exactly 6 ASCII digits (^\\d{6}$)."""
    if not isinstance(pincode, str):
        return False
    # Reject trailing/embedded whitespace newlines strictly via exact match after space strip only.
    if "\n" in pincode or "\r" in pincode:
        return False
    return bool(PINCODE_RE.fullmatch(pincode.strip()))


def validate_slot(slot: str | None) -> str | None:
    """Normalize and validate delivery slot (morning, afternoon, or evening)."""
    if not isinstance(slot, str):
        return None
    normalized = slot.strip().lower()
    return normalized if normalized in VALID_SLOTS else None


def suggest_valid_reattempt_date(target_date: date, today_ist: date) -> date | None:
    """Return nearest valid non-Sunday date within [today_ist, today_ist + 3 days]."""
    max_date = today_ist + timedelta(days=MAX_REATTEMPT_DAYS)

    if target_date.weekday() == 6:
        next_day = target_date + timedelta(days=1)
        if today_ist <= next_day <= max_date:
            return next_day
        prev_day = target_date - timedelta(days=1)
        if today_ist <= prev_day <= max_date:
            return prev_day

    if target_date < today_ist:
        candidate = today_ist
        while candidate <= max_date:
            if candidate.weekday() != 6:
                return candidate
            candidate += timedelta(days=1)
        return None

    if target_date > max_date:
        candidate = max_date
        while candidate >= today_ist:
            if candidate.weekday() != 6:
                return candidate
            candidate -= timedelta(days=1)
        return None

    return target_date if target_date.weekday() != 6 else None


def resolve_reattempt_date(
    day_offset: int | None,
    explicit_date: str | None,
    now_utc: datetime | None = None,
) -> tuple[date | None, str | None]:
    """Validate re-attempt date in IST (today..+3 days, never Sunday).

    Returns ``(date, None)`` when valid, or ``(None, reason_with_suggestion)`` when rejected.
    """
    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    today_ist = now.astimezone(IST).date()
    max_date = today_ist + timedelta(days=MAX_REATTEMPT_DAYS)

    target: date | None = None
    if explicit_date is not None and str(explicit_date).strip():
        raw_date = str(explicit_date).strip()
        if not ISO_DATE_RE.fullmatch(raw_date):
            return None, "invalid_date:expected YYYY-MM-DD"
        try:
            target = date.fromisoformat(raw_date)
        except ValueError:
            return None, "invalid_date:expected valid calendar date"
    elif day_offset is not None:
        if isinstance(day_offset, bool) or not isinstance(day_offset, int):
            return None, "invalid_date:day_offset must be an integer"
        target = today_ist + timedelta(days=day_offset)
    else:
        return None, "missing_date"

    if target < today_ist or target > max_date:
        suggested = suggest_valid_reattempt_date(target, today_ist)
        suggested_str = suggested.isoformat() if suggested else ""
        return (
            None,
            f"date_out_of_range:{target.isoformat()}:suggested={suggested_str}",
        )

    if target.weekday() == 6:
        suggested = suggest_valid_reattempt_date(target, today_ist)
        suggested_str = suggested.isoformat() if suggested else ""
        return (
            None,
            f"sunday_not_allowed:{target.isoformat()}:suggested={suggested_str}",
        )

    return target, None
