"""Idempotent seed data for the 10 dataset brands plus __default__ fallback."""

from typing import Any

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.schema import BrandConfig

_ALL_ACTIONS = ["reattempt", "address_update", "prepaid", "rto"]
_ALL_LANGUAGES = ["en", "hi", "hinglish", "ta"]

DEFAULT_BRANDS: list[dict[str, Any]] = [
    {
        "brand_name": "The Souled Store",
        "tone": "friendly_casual",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-souledstore@dellivery.example",
    },
    {
        "brand_name": "Bombay Shaving Co",
        "tone": "crisp_polite",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-bsc@dellivery.example",
    },
    {
        "brand_name": "boAt",
        "tone": "upbeat_concise",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-boat@dellivery.example",
    },
    {
        "brand_name": "Lenskart Lite",
        "tone": "helpful_clear",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-lenskart@dellivery.example",
    },
    {
        "brand_name": "Sugar Cosmetics",
        "tone": "warm_concise",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-sugar@dellivery.example",
    },
    {
        "brand_name": "Snitch",
        "tone": "modern_concise",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-snitch@dellivery.example",
    },
    {
        "brand_name": "Wakefit",
        "tone": "calm_reassuring",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-wakefit@dellivery.example",
    },
    {
        "brand_name": "Bewakoof",
        "tone": "friendly_casual",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-bewakoof@dellivery.example",
    },
    {
        "brand_name": "Plum",
        "tone": "warm_polite",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-plum@dellivery.example",
    },
    {
        "brand_name": "Mamaearth",
        "tone": "warm_reassuring",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-mamaearth@dellivery.example",
    },
    {
        "brand_name": "__default__",
        "tone": "warm_concise",
        "allowed_actions": list(_ALL_ACTIONS),
        "languages": list(_ALL_LANGUAGES),
        "escalation_contact": "ndr-ops@dellivery.example",
    },
]


async def seed_default_brands(session: AsyncSession) -> None:
    """Insert default brand configs idempotently without overwriting edits."""
    stmt = (
        pg_insert(BrandConfig)
        .values(DEFAULT_BRANDS)
        .on_conflict_do_nothing(index_elements=["brand_name"])
    )
    await session.execute(stmt)
