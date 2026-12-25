"""Typed Pydantic schemas for the model-agnostic NDR agent and masked turn context."""

from typing import Literal

from pydantic import BaseModel, Field

LanguageCode = Literal["en", "hi", "hinglish", "ta"]
SlotName = Literal["morning", "afternoon", "evening"]
AgentTurnIntent = Literal[
    "propose_reattempt",
    "propose_address_update",
    "propose_prepaid",
    "propose_rto",
    "confirm_pending",
    "reject_pending",
    "off_topic_redirect",
    "no_promise_refusal",
    "abuse_close",
    "opt_out",
    "clarify",
]


class ReattemptProposal(BaseModel):
    """Structured re-attempt date/slot proposal returned by the LLM."""

    day_offset: int | None = Field(
        default=None,
        description=(
            "Relative day offset from today_ist (0=today, 1=tomorrow, 2=day after, 3=+3 days). "
            "Null unless the customer names a day: never assume tomorrow."
        ),
    )
    date: str | None = Field(
        default=None,
        description=(
            "Calendar date in YYYY-MM-DD (IST) of the day the customer asked for, even if it is a "
            "Sunday or out of range. Null if they named no day."
        ),
    )
    slot: SlotName | None = Field(
        default=None,
        description="Preferred delivery slot: morning, afternoon, or evening. Null if not specified.",
    )


class AddressProposal(BaseModel):
    """Structured address metadata (street lines remain strictly local under Option A)."""

    line1: str | None = Field(
        default=None,
        description="Always leave null. Raw street addresses are parsed and stored strictly locally.",
    )
    landmark: str | None = Field(
        default=None,
        description="Always leave null. Landmarks are parsed and stored strictly locally.",
    )
    city: str | None = Field(
        default=None,
        description="Optional non-street city hint if mentioned, else null.",
    )
    pincode: str | None = Field(
        default=None,
        description="6-digit Indian pincode routing metadata only, or null.",
    )


class AgentTurnResult(BaseModel):
    """Structured output contract returned by the PydanticAI NDR agent (spec §8.5)."""

    reply_text: str = Field(
        description=(
            "Short, warm, concise customer-facing reply in detected_language. "
            "Never promise discounts, refunds, cashback, waivers, or free delivery. "
            "Never invent dates, pincodes, or street addresses."
        )
    )
    detected_language: LanguageCode = Field(
        description=(
            "Customer's active language code: 'en' (English), 'hi' (Hindi Devanagari), "
            "'hinglish' (Roman Hindi), or 'ta' (Tamil script)."
        )
    )
    intent: AgentTurnIntent = Field(
        description="Single best intent classifying the customer's message."
    )
    reattempt: ReattemptProposal = Field(
        default_factory=ReattemptProposal,
        description="Proposed re-attempt date/slot details when intent is propose_reattempt.",
    )
    address: AddressProposal = Field(
        default_factory=AddressProposal,
        description="Routing metadata when intent is propose_address_update; street lines are local-only.",
    )
    also_change_address: bool = Field(
        default=False,
        description=(
            "True only when intent is propose_reattempt and the same message also says the delivery "
            "address must change."
        ),
    )
    rto_reason: str | None = Field(
        default=None,
        description="Short reason summary when intent is propose_rto, else null.",
    )
    needs_confirmation: bool = Field(
        default=False,
        description="True when proposing a mutation that requires customer confirmation before write-back.",
    )


class MaskedTurnContext(BaseModel):
    """Strictly PII-free context assembled before invoking the text LLM."""

    awb: str
    brand_name: str
    brand_tone: str
    allowed_actions: list[str]
    reason_code: str
    attempt_no: int
    payment_mode: str
    cod_amount: str | None = None
    city: str | None = None
    current_state: str
    active_language: LanguageCode
    today_ist: str
    today_weekday_ist: str
    pending_action_summary: str | None = None
    # A date or slot already given for a re-attempt that isn't complete enough to confirm.
    held_delivery_request: str | None = None
    # Already written to the TMS, so a request about it is a change and not a first proposal.
    completed_action: str | None = None
    recent_history: list[dict[str, str]] = Field(default_factory=list)
    latest_customer_message_masked: str
