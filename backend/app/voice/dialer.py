"""Outbound voice dialer abstraction separating WebSocket Live voice from PSTN SIP."""

from abc import ABC, abstractmethod
from typing import Any
from uuid import UUID

from app.core.config import Settings, get_settings

INPUT_SAMPLE_RATE = 16000
OUTPUT_SAMPLE_RATE = 24000


class VoiceDialer(ABC):
    """Abstract interface for initiating outbound voice recovery calls."""

    @abstractmethod
    async def start_call(self, conversation_id: UUID) -> dict[str, Any]:
        """Initiate or return session metadata for an outbound voice call."""


class GeminiLiveWebDialer(VoiceDialer):
    """Option 1 pilot dialer returning WebSocket bridge metadata for Gemini Live."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    async def start_call(self, conversation_id: UUID) -> dict[str, Any]:
        """Return WebSocket connection metadata without exposing server credentials."""
        configured = bool(
            self.settings.GEMINI_API_KEY.strip() and self.settings.VOICE_LIVE_MODEL.strip()
        )
        return {
            "mode": "gemini_live_web",
            "conversation_id": str(conversation_id),
            "ws_path": f"/ws/voice/{conversation_id}",
            "sample_rate_in": INPUT_SAMPLE_RATE,
            "sample_rate_out": OUTPUT_SAMPLE_RATE,
            "configured": configured,
        }


class PstnSipDialer(VoiceDialer):
    """Documented PSTN/SIP adapter boundary for post-pilot Exotel/Twilio integration."""

    async def start_call(self, conversation_id: UUID) -> dict[str, Any]:
        """Raise NotImplementedError until a PSTN media-stream provider is wired."""
        raise NotImplementedError(
            "PSTN adapter out of pilot scope; configure Exotel/Twilio media stream"
        )
