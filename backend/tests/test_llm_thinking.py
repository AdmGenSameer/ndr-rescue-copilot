"""How long the model may reason comes from settings, and is limited unless set otherwise."""

import pytest
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from app.agent.llm_agent import run_masked_turn
from app.agent.schemas import MaskedTurnContext
from app.core.config import Settings


@pytest.mark.parametrize(
    ("settings", "sent"),
    [
        (Settings(_env_file=None), "low"),
        (Settings(_env_file=None, LLM_THINKING="minimal"), "minimal"),
        (Settings(_env_file=None, LLM_THINKING="default"), None),
    ],
)
async def test_thinking_level_is_passed_to_the_agent(monkeypatch, settings: Settings, sent) -> None:
    seen = []
    original_run = Agent.run

    async def run(self, *args, model_settings=None, **kwargs):
        seen.append((model_settings or {}).get("thinking"))
        return await original_run(self, *args, model_settings=model_settings, **kwargs)

    monkeypatch.setattr(Agent, "run", run)

    def reply(messages, info) -> ModelResponse:
        args = {"reply_text": "ok", "detected_language": "en", "intent": "clarify"}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, args)])

    ctx = MaskedTurnContext(
        awb="T1", brand_name="Plum", brand_tone="warm", allowed_actions=["reattempt"],
        reason_code="CUSTOMER_NOT_REACHABLE", attempt_no=1, payment_mode="COD",
        current_state="AWAITING_REPLY", active_language="en", today_ist="2026-12-26",
        today_weekday_ist="Saturday", latest_customer_message_masked="hello",
    )
    await run_masked_turn(ctx, model_override=FunctionModel(reply), settings=settings)
    assert seen == [sent]
