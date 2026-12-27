"""Application settings loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for Dellivery NDR Rescue."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: str = "postgresql+asyncpg://dellivery:dellivery@localhost:5432/dellivery"
    DATA_ENCRYPTION_KEY: str = ""

    TMS_BASE_URL: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    TMS_API_KEY: str = ""
    TMS_RATE_LIMIT_RPM: int = 28
    TMS_WEBHOOK_SECRET: str = ""
    TMS_WEBHOOK_PUBLIC_URL: str = ""

    # Real messaging channels. Each stays off until all of its settings are filled in.
    PUBLIC_BASE_URL: str = ""
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_BOT_USERNAME: str = ""
    WHATSAPP_PHONE_NUMBER_ID: str = ""
    WHATSAPP_DISPLAY_NUMBER: str = ""
    WHATSAPP_ACCESS_TOKEN: str = ""
    WHATSAPP_APP_SECRET: str = ""
    WHATSAPP_VERIFY_TOKEN: str = ""
    WHATSAPP_API_VERSION: str = "v26.0"
    WHATSAPP_TEMPLATE_PREFIX: str = "ndr"
    # Who we may message first: empty is nobody, a comma-separated list is only those, "*" is all.
    WHATSAPP_RECIPIENTS: str = ""

    TEXT_LLM_MODEL: str = ""
    TEXT_LLM_API_KEY: str = ""
    GEMINI_API_KEY: str = ""
    LLM_TIMEOUT_SECONDS: float = 12.0
    # How long the model may reason. At its own default, a request for a Sunday often outlasted the
    # timeout. "default" leaves it to the provider.
    LLM_THINKING: Literal["default", "minimal", "low", "medium", "high"] = "low"
    VOICE_LIVE_MODEL: str = ""
    VOICE_LIVE_API_VERSION: str = "v1beta"
    # Longest call, which also caps its cost.
    VOICE_MAX_CALL_SECONDS: int = 140

    LLM_INPUT_INR_PER_1M: float = 0.0
    LLM_OUTPUT_INR_PER_1M: float = 0.0
    VOICE_INR_PER_MIN: float = 0.0

    ENABLE_EVAL_HOOKS: bool = False
    REMINDER_AFTER_SECONDS: int = 1800
    VOICE_AFTER_SECONDS: int = 3600
    POLL_INTERVAL_SECONDS: int = 30
    POLL_FULL_SWEEP_SECONDS: int = 1800
    MAX_NEW_CONVERSATIONS_PER_CYCLE: int = 10
    MAX_OPEN_CONVERSATIONS: int = 200

    OPS_API_TOKEN: str = ""
    # False opens the Ops Console and its APIs to anyone who has the address.
    OPS_LOGIN_REQUIRED: bool = True
    LOG_LEVEL: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()


def effective_text_llm_api_key(settings: Settings) -> str:
    """Return TEXT_LLM_API_KEY when set, falling back to GEMINI_API_KEY."""
    return settings.TEXT_LLM_API_KEY.strip() or settings.GEMINI_API_KEY.strip()
