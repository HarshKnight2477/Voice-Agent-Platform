"""Counts what a business spends outside calls: agent tests, trying out answers, voice samples.

Without this the monthly budget would only see calls, and everything else would be free for
the business and paid by whoever runs the platform.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from voice_platform.connections.online import OnlineService
from voice_platform.connections.service import LiveServices, Services
from voice_platform.infrastructure.database import tenant_transaction
from voice_platform.runtime.llm import Usage
from voice_platform.shared.config import Settings
from voice_platform.shared.logging import get_logger
from voice_platform.usage.costing import PriceBook, UsageKind, UsageLine
from voice_platform.usage.models import OtherCost, UsageCheck

log = get_logger(__name__)

LLMLine = tuple[str, str, int, int, int, int]
_LLM_KINDS: tuple[UsageKind, ...] = (
    "llm_input_tokens",
    "llm_cached_tokens",
    "llm_cache_write_tokens",
    "llm_output_tokens",
)


def book_for(settings: Settings, services: Services) -> PriceBook:
    """The price book, with the prices the operator typed in for the connected services."""
    return PriceBook.load(settings.price_book_path).with_prices(
        (x.vendor, x.model, x.options.get("prices") or {})
        for x in (services.listen, services.speak, services.think)
        if x is not None
    )


def llm_lines(
    settings: Settings, think: OnlineService | None, usage_by_tier: Mapping[str, Usage]
) -> list[LLMLine]:
    """(provider, model, input, cached, cache write, output tokens) per model used."""
    tier_model = {
        "fast": settings.llm_model_fast,
        "balanced": settings.llm_model_balanced,
        "deep": settings.llm_model_deep,
    }
    return [
        (
            think.vendor if think else settings.llm_provider,
            think.model if think else tier_model.get(tier) or tier,
            u.input_tokens,
            u.cache_read_tokens,
            u.cache_write_tokens,
            u.output_tokens,
        )
        for tier, u in usage_by_tier.items()
    ]


class Spending:
    def __init__(
        self, sm: async_sessionmaker[AsyncSession], services: LiveServices, settings: Settings
    ) -> None:
        self._sm = sm
        self._services = services
        self._settings = settings

    async def add(
        self,
        org_id: uuid.UUID,
        what: str,
        *,
        thought: Mapping[str, Usage] | None = None,
        spoken_characters: int = 0,
    ) -> None:
        """Never raises: the work is done and paid for, so the result should still arrive."""
        try:
            services = await self._services.current()
            lines = [
                UsageLine(kind, provider, model, Decimal(count))
                for provider, model, *counts in llm_lines(
                    self._settings, services.think, thought or {}
                )
                for kind, count in zip(_LLM_KINDS, counts, strict=True)
                if count > 0
            ]
            if spoken_characters and services.speak is not None:
                speak = services.speak
                lines.append(
                    UsageLine(
                        "tts_characters", speak.vendor, speak.model, Decimal(spoken_characters)
                    )
                )
            cost = book_for(self._settings, services).price(lines, datetime.now(UTC)).total_usd
            if cost <= 0:
                return
            async with tenant_transaction(self._sm, org_id=org_id, user_id=None) as s:
                s.add(OtherCost(organization_id=org_id, what=what, cost_usd=cost))
                # Looked at by usage/alerts.py, which warns at 80% and 100%.
                await s.execute(
                    insert(UsageCheck).values(organization_id=org_id).on_conflict_do_nothing()
                )
        except Exception as exc:
            log.error("usage.not_counted", what=what, error=type(exc).__name__)
