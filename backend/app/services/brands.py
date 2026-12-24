"""Brand configuration lookup with __default__ and unseeded in-memory fallbacks."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.schema import BrandConfig

_DEFAULT_ACTIONS = ["reattempt", "address_update", "prepaid", "rto"]
_DEFAULT_LANGUAGES = ["en", "hi", "hinglish", "ta"]


async def get_brand_config(session: AsyncSession, brand_name: str) -> BrandConfig:
    """Fetch brand config by name, falling back to __default__ or a safe in-memory default."""
    cleaned = (brand_name or "").strip()
    if cleaned:
        brand = (
            await session.execute(
                select(BrandConfig).where(BrandConfig.brand_name == cleaned)
            )
        ).scalar_one_or_none()
        if brand is not None:
            return brand

    fallback = (
        await session.execute(
            select(BrandConfig).where(BrandConfig.brand_name == "__default__")
        )
    ).scalar_one_or_none()
    if fallback is not None:
        return fallback

    return BrandConfig(
        brand_name="__default__",
        tone="warm_concise",
        allowed_actions=list(_DEFAULT_ACTIONS),
        languages=list(_DEFAULT_LANGUAGES),
        escalation_contact=None,
    )
