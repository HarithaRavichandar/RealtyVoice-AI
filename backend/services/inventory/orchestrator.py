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
import threading
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

from .base import PropertyProvider
from .credits import CreditLedger, CreditPolicy
from .dedup import DuplicateGroup, group_across_sources
from .models import Inventory, NormalizedProperty, SearchCriteria
from .provider_registry import PROVIDER_SPECS
from .result_cache import LiveResultCache, cache_key
from .service import CREDIT_LIMIT_REACHED, FAILED, InventoryOutcome, InventorySearchService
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
    credits_used_total: Optional[int] = None
    credits_limit: Optional[int] = None

    @property
    def any_listings(self) -> bool:
        return bool(self.listings)


class _SynchronizedLedger:
    """Serialize synchronous ledger/Session calls across concurrent providers."""

    def __init__(self, inner: CreditLedger) -> None:
        self._inner = inner
        self._lock = threading.Lock()

    def used(self, conversation_id: str) -> int:
        with self._lock:
            return self._inner.used(conversation_id)

    def add(self, conversation_id: str, credits: int) -> None:
        with self._lock:
            self._inner.add(conversation_id, credits)

    def reserve(
        self,
        conversation_key: str,
        provider: str,
        request_id: str,
        *,
        hold: int = 1,
    ) -> str:
        with self._lock:
            return str(
                self._inner.reserve(
                    conversation_key, provider, request_id, hold=hold
                )
            )

    def settle(
        self,
        conversation_key: str,
        provider: str,
        request_id: str,
        *,
        consumed: int,
        unconfirmed: int,
        outcome: str,
        failure_kind: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._inner.settle(
                conversation_key,
                provider,
                request_id,
                consumed=consumed,
                unconfirmed=unconfirmed,
                outcome=outcome,
                failure_kind=failure_kind,
            )


class _ReservingLedgerAdapter:
    """Add atomic reserve/settle semantics around ledgers without reserve()."""

    def __init__(self, inner: CreditLedger) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self._holds: Dict[Tuple[str, str, str], int] = {}
        self._settled: set[Tuple[str, str, str]] = set()

    def _used_unlocked(self, conversation_id: str) -> int:
        held = sum(v for (cid, _, _), v in self._holds.items() if cid == conversation_id)
        return self._inner.used(conversation_id) + held

    def used(self, conversation_id: str) -> int:
        with self._lock:
            return self._used_unlocked(conversation_id)

    def add(self, conversation_id: str, credits: int) -> None:
        with self._lock:
            self._inner.add(conversation_id, credits)

    def reserve(
        self,
        conversation_key: str,
        provider: str,
        request_id: str,
        *,
        hold: int = 1,
    ) -> str:
        key = (conversation_key, provider, str(request_id))
        with self._lock:
            if key in self._holds or key in self._settled:
                return "duplicate"
            self._holds[key] = hold
            return "reserved"

    def settle(
        self,
        conversation_key: str,
        provider: str,
        request_id: str,
        *,
        consumed: int,
        unconfirmed: int,
        outcome: str,
        failure_kind: Optional[str] = None,
    ) -> None:
        key = (conversation_key, provider, str(request_id))
        with self._lock:
            if key not in self._holds:
                if key in self._settled:
                    return
                raise KeyError("no reservation exists for this request")
            self._holds.pop(key)
            self._settled.add(key)
            total = consumed + unconfirmed
            if total > 0:
                self._inner.add(conversation_key, total)


def _wrap_ledger(ledger: CreditLedger) -> CreditLedger:
    if hasattr(ledger, "reserve") and hasattr(ledger, "settle"):
        return _SynchronizedLedger(ledger)
    return _ReservingLedgerAdapter(ledger)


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
        self._ledger = _wrap_ledger(ledger)
        self._policy = policy
        self._cache = cache
        self._usage = usage
        self._semaphore_size = max(1, max_concurrency)
        self._daily_limit = daily_credit_limit
        self._timeout = timeout_seconds

    def _estimate_provider_cost(self, key: str, provider: PropertyProvider, criteria: SearchCriteria) -> int:
        """Estimate worst-case live credits needed for one provider call."""
        if not getattr(provider, "is_live", True):
            return 0
        if self._cache is not None and self._cache.enabled:
            if self._cache.get(cache_key(provider.source_name, criteria)) is not None:
                return 0
        loc_cache = getattr(provider, "_locality_cache", None)
        if loc_cache is not None:
            from .apish_provider import split_location
            from .portal_adapters import LocalityCache

            city, locality = split_location(criteria.location)
            if city and locality:
                portal = getattr(provider, "portal", "")
                if portal == "housing":
                    out_city = provider._outgoing_city(city)
                    hit, val = loc_cache.get(
                        LocalityCache.make_key(out_city, locality, "buy", provider="housing")
                    )
                    if hit:
                        return 1 if val else 0
                    return 2
                hit, _val = loc_cache.get(LocalityCache.make_key(city, locality, "buy"))
                return 1 if hit else 2
        return 1

    def _plan_skipped_providers(
        self,
        conversation_key: str,
        criteria: SearchCriteria,
        skipped: Mapping[str, str],
    ) -> Dict[str, str]:
        """Deterministically assign insufficient-budget skips before concurrent dispatch."""
        planned_skipped: Dict[str, str] = dict(skipped)
        limit = self._policy.limit_per_conversation
        used = self._ledger.used(conversation_key)
        remaining = max(0, limit - used)

        for key, provider in self._providers.items():
            if key in planned_skipped:
                continue
            if self._daily_limit and self._usage.credits_today(key) >= self._daily_limit:
                continue
            cost = self._estimate_provider_cost(key, provider, criteria)
            if cost <= 0:
                continue
            if cost > remaining:
                planned_skipped[key] = CREDIT_LIMIT_REACHED
            else:
                remaining -= cost
        return planned_skipped

    async def search(
        self,
        conversation_key: str,
        criteria: SearchCriteria,
        *,
        request_id: str,
        skipped_providers: Optional[Mapping[str, str]] = None,
    ) -> MultiOutcome:
        semaphore = asyncio.Semaphore(self._semaphore_size)
        skipped = self._plan_skipped_providers(
            conversation_key, criteria, skipped_providers or {}
        )
        tasks = [
            asyncio.create_task(
                self._one(
                    key,
                    provider,
                    conversation_key,
                    criteria,
                    request_id,
                    semaphore,
                    skipped_reason=skipped.get(key),
                )
            )
            for key, provider in self._providers.items()
        ]
        try:
            results = await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise
        outcomes = {r.key: r for r in results}

        merged: List[NormalizedProperty] = []
        for r in results:
            if r.outcome and r.outcome.result:
                merged.extend(r.outcome.result.listings)
        kept, groups = group_across_sources(merged)
        return MultiOutcome(
            outcomes=outcomes,
            listings=kept,
            duplicates=groups,
            credits_used_total=self._ledger.used(conversation_key),
            credits_limit=self._policy.limit_per_conversation,
        )

    async def _one(
        self,
        key: str,
        provider: PropertyProvider,
        conversation_key: str,
        criteria: SearchCriteria,
        request_id: str,
        semaphore: asyncio.Semaphore,
        *,
        skipped_reason: Optional[str] = None,
    ) -> ProviderOutcome:
        spec = PROVIDER_SPECS.get(key)
        portal = spec.portal if spec else key

        if skipped_reason:
            return ProviderOutcome(key, portal, None, skipped_reason=skipped_reason)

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
            except asyncio.CancelledError:
                raise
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
