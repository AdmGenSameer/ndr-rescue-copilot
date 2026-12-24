"""Unit economics cost computation using env-configured INR rates."""

from decimal import Decimal, ROUND_HALF_UP

from app.core.config import Settings

_MILLION = Decimal("1000000")
_SECONDS_PER_MINUTE = Decimal("60")
_QUANT = Decimal("0.0001")


def compute_cost_inr(
    input_tokens: int,
    output_tokens: int,
    voice_seconds: float,
    settings: Settings,
) -> Decimal:
    """Compute estimated conversation cost in INR quantized to 4 decimal places."""
    in_tok = Decimal(max(0, int(input_tokens)))
    out_tok = Decimal(max(0, int(output_tokens)))
    voice_s = Decimal(str(max(0.0, float(voice_seconds))))

    in_rate = Decimal(str(settings.LLM_INPUT_INR_PER_1M))
    out_rate = Decimal(str(settings.LLM_OUTPUT_INR_PER_1M))
    voice_rate = Decimal(str(settings.VOICE_INR_PER_MIN))

    input_cost = (in_tok / _MILLION) * in_rate
    output_cost = (out_tok / _MILLION) * out_rate
    voice_cost = (voice_s / _SECONDS_PER_MINUTE) * voice_rate

    total = input_cost + output_cost + voice_cost
    return total.quantize(_QUANT, rounding=ROUND_HALF_UP)
