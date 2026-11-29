# -*- coding: utf-8 -*-
"""Multi-provider live search.

Runs one search per enabled provider, at the same time, and returns what each
one did. It supports partial success: one provider failing, being disabled, not
configured, over its daily budget or finding nothing never hides the others.
It never falls back to demo data and never retries a paid call. Each provider
is called through the existing ``InventorySearchService`` so the per-
conversation credit limit, ledger, validation and result cache apply to every
provider exactly as they do to a single one.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional

from .base import PropertyProvider
from .credits import CreditLedger, CreditPolicy
from .dedup import DuplicateGroup, group_across_sources
from .models import Inventory, NormalizedProperty, SearchCriteria
from .provider_registry import PROVIDER_SPECS
from .result_cache import LiveResultCache
from .service import FAILED, InventoryOutcome, InventorySearchService
from .usage import USAGE, ProviderUsageTracker

logger = logging.getLogger(__name__)

DAILY_LIMIT_REACHED = "daily_limit_reached"


@dataclass(frozen=True)
class ProviderOutcome:
    """What one provider did for one search."""

    key: str
    portal: str
    outcome: Optional[InventoryOutcome]
    # Set when the provider was not queried at all (budget used up).
    skipped_reason: Optional[str] = None

    @property
    def status(self) -> str:
        return self.skipped_reason or (self.outcome.status if self.outcome else FAILED)


@dataclass(frozen=True)
class MultiOutcome:
    outcomes: Mapping[str, ProviderOutcome]
    listings: List[NormalizedProperty] = field(default_factory=list)
    duplicates: List[DuplicateGroup] = field(default_factory=list)

    @property
    def any_listings(self) -> bool:
        return bool(self.listings)


class MultiProviderSearch:
    def __init__(
        self,
        providers: Mapping[str, PropertyProvider],
        *,
        ledger: CreditLedger,
        policy: CreditPolicy,
        cache: Optional[LiveResultCache] = None,
        usage: ProviderUsageTracker = USAGE,
        max_concurrency: int = 3,
        daily_credit_limit: int = 0,
        timeout_seconds: Optional[float] = None,
    ) -> None:
        self._providers = dict(providers)
        self._ledger = ledger
        self._policy = policy
        self._cache = cache
        self._usage = usage
        self._semaphore_size = max(1, max_concurrency)
        self._daily_limit = daily_credit_limit
        self._timeout = timeout_seconds

    async def search(
        self,
        conversation_key: str,
        criteria: SearchCriteria,
        *,
        request_id: str,
    ) -> MultiOutcome:
        semaphore = asyncio.Semaphore(self._semaphore_size)
        tasks = [
            self._one(key, provider, conversation_key, criteria, request_id, semaphore)
            for key, provider in self._providers.items()
        ]
        results = await asyncio.gather(*tasks)
        outcomes = {r.key: r for r in results}

        merged: List[NormalizedProperty] = []
        for r in results:
            if r.outcome and r.outcome.result:
                merged.extend(r.outcome.result.listings)
        kept, groups = group_across_sources(merged)
        return MultiOutcome(outcomes=outcomes, listings=kept, duplicates=groups)

    async def _one(
        self,
        key: str,
        provider: PropertyProvider,
        conversation_key: str,
        criteria: SearchCriteria,
        request_id: str,
        semaphore: asyncio.Semaphore,
    ) -> ProviderOutcome:
        spec = PROVIDER_SPECS.get(key)
        portal = spec.portal if spec else key

        if self._daily_limit and self._usage.credits_today(key) >= self._daily_limit:
            self._usage.record(
                key, conversation_key=conversation_key, request_id=f"{request_id}:{key}",
                status=DAILY_LIMIT_REACHED,
            )
            return ProviderOutcome(key, portal, None, skipped_reason=DAILY_LIMIT_REACHED)

        service = InventorySearchService(
            {Inventory.LIVE: provider},
            ledger=self._ledger,
            policy=self._policy,
            cache=self._cache,
        )
        async with semaphore:
            try:
                call = service.search(
                    Inventory.LIVE, conversation_key, criteria,
                    request_id=f"{request_id}:{key}",
                )
                outcome = await (
                    asyncio.wait_for(call, self._timeout) if self._timeout else call
                )
            except Exception as exc:  # noqa: BLE001 - one provider must not sink the rest
                logger.error("provider %s failed unexpectedly (%s)", key, type(exc).__name__)
                self._usage.record(
                    key, conversation_key=conversation_key, request_id=f"{request_id}:{key}",
                    status=FAILED, failure_kind=type(exc).__name__,
                )
                return ProviderOutcome(key, portal, None)
        self._usage.record(
            key,
            conversation_key=conversation_key,
            request_id=f"{request_id}:{key}",
            status=outcome.status,
            credits=outcome.credits_charged,
            failure_kind=outcome.failure_kind.value if outcome.failure_kind else None,
        )
        return ProviderOutcome(key, portal, outcome)
