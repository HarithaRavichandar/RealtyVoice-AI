# -*- coding: utf-8 -*-
"""Search orchestration for inventory providers.

Rules enforced here (roadmap decisions 3, 4 and 6):

* One search calls exactly one provider, once. Demo and live results are never
  merged, and a failed live search never falls back to demo data.
* Live searches are credit-controlled per conversation. When the limit is
  reached no call is made.
* Live listings are re-checked against the request here (budget, bedrooms,
  possession, type). Clear mismatches are dropped; unknown is kept apart from
  mismatch; listings whose price cannot be checked against a requested budget
  are held out and counted, not recommended.
* Results are de-duplicated by source + record kind + external id.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import logging
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Tuple

from backend.orchestrator.providers.failures import CUSTOMER_MESSAGES, FailureKind
from .telemetry import ExecutionTelemetryRecorder

from .base import PropertyProvider
from .credits import CreditLedger, CreditPolicy, InMemoryCreditLedger
from .dedup import dedupe
from .result_cache import LiveResultCache, cache_key
from .errors import (
    InventoryBudgetError,
    InventoryConfigError,
    InventoryError,
    InventoryRequestError,
)
from .models import (
    EXCLUDED_BEDROOMS_MISMATCH,
    EXCLUDED_BUDGET_MISMATCH,
    EXCLUDED_BUDGET_UNKNOWN,
    EXCLUDED_DUPLICATES,
    EXCLUDED_POSSESSION_MISMATCH,
    Inventory,
    NormalizedProperty,
    ProviderResult,
    SearchCriteria,
)
from .validation import (
    MISMATCH,
    UNKNOWN,
    check_bedrooms,
    check_budget,
    check_possession,
    check_property_type,
)

logger = logging.getLogger(__name__)

# Outcome statuses.
OK = "ok"
NO_RESULTS = "no_results"
CREDIT_LIMIT_REACHED = "credit_limit_reached"
INVALID_REQUEST = "invalid_request"
NOT_CONFIGURED = "not_configured"
FAILED = "failed"
DUPLICATE_REQUEST = "duplicate_request"

# Failures after which API.SH did not do the work (refused calls). Everything
# else that was sent is counted as one credit: the documentation does not say
# otherwise, and zero is not assumed.
_FREE_FAILURES = {
    FailureKind.AUTH_FAILURE,
    FailureKind.QUOTA_EXCEEDED,
    FailureKind.RATE_LIMITED,
}

_MESSAGES = {
    CREDIT_LIMIT_REACHED: (
        "The limit of live listing searches for this conversation has been reached."
    ),
    INVALID_REQUEST: "A location is needed to search live listings.",
    NOT_CONFIGURED: "Live listings are not available right now.",
    NO_RESULTS: "No live listings matched this search.",
    DUPLICATE_REQUEST: (
        "This live search was already made, so it was not sent again."
    ),
}


@dataclass(frozen=True)
class InventoryOutcome:
    """The result of one search, with its source and credit position."""

    status: str
    inventory: Inventory
    source: str
    result: Optional[ProviderResult] = None
    failure_kind: Optional[FailureKind] = None
    message: Optional[str] = None
    credits_charged: int = 0
    credits_used_total: Optional[int] = None
    credits_limit: Optional[int] = None
    # Split of ``credits_charged``: what the provider reported, and what was
    # counted toward the limit without confirmation. Only filled when the
    # ledger supports reservations.
    credits_confirmed: int = 0
    credits_unconfirmed: int = 0
    request_id: Optional[str] = None
    # True when the result came from our own short-lived cache: no call was
    # made and no credit was used. ``fetched_at`` then shows the original time.
    served_from_cache: bool = False
    cache_age_seconds: Optional[int] = None
    # Always false: nothing here substitutes another inventory for a failure.
    fallback_used: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return _jsonable(dataclasses.asdict(self))


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _norm_furnishing_val(value: Optional[str]) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    return re.sub(r"[-\s]+", "_", value.strip().lower())


def _apply_checks(
    listing: NormalizedProperty, criteria: SearchCriteria
) -> Tuple[Optional[NormalizedProperty], Optional[str]]:
    budget = check_budget(listing, criteria.min_budget, criteria.max_budget)
    bedrooms = check_bedrooms(listing, criteria.configuration)
    possession = check_possession(listing, criteria.possession_before)
    if budget == MISMATCH:
        return None, EXCLUDED_BUDGET_MISMATCH
    if bedrooms == MISMATCH:
        return None, EXCLUDED_BEDROOMS_MISMATCH
    if possession == MISMATCH:
        return None, EXCLUDED_POSSESSION_MISMATCH
    if budget == UNKNOWN:
        return None, EXCLUDED_BUDGET_UNKNOWN
    checks = {
        "budget": budget,
        "bedrooms": bedrooms,
        "property_type": check_property_type(listing, criteria.property_type),
        "possession": possession,
    }
    if criteria.furnishing:
        req_f = _norm_furnishing_val(criteria.furnishing)
        actual_f = _norm_furnishing_val(listing.furnishing)
        if not actual_f:
            return None, "furnishing_unknown"
        if req_f == "furnished_or_semi":
            ok = actual_f in {"fully_furnished", "furnished", "semi_furnished"}
        elif req_f == "furnished":
            ok = actual_f in {"fully_furnished", "furnished"}
        else:
            ok = actual_f == req_f
        if not ok:
            return None, "furnishing_mismatch"
        checks["furnishing"] = "match"

    if criteria.min_bathrooms is not None:
        if listing.bathrooms is None:
            return None, "bathrooms_unknown"
        if listing.bathrooms < criteria.min_bathrooms:
            return None, "bathrooms_mismatch"
        checks["bathrooms"] = "match"

    if criteria.min_carpet_area_sqft is not None:
        if listing.carpet_sqft is None:
            return None, "carpet_area_unknown"
        if listing.carpet_sqft < criteria.min_carpet_area_sqft:
            return None, "carpet_area_mismatch"
        checks["carpet_area"] = "match"

    if criteria.transaction_type:
        req_tx = _norm_furnishing_val(criteria.transaction_type)
        actual_tx = _norm_furnishing_val(listing.transaction)
        if not actual_tx:
            return None, "transaction_unknown"
        if req_tx != actual_tx:
            return None, "transaction_mismatch"
        checks["transaction_type"] = "match"

    return dataclasses.replace(listing, checks=checks), None


class _SubcallReservation:
    """One pre-reserved auxiliary provider call (e.g. locality autocomplete)."""

    def __init__(
        self,
        scope: "_SubcallCreditScope",
        sub_request_id: str,
        *,
        reserving: bool,
    ) -> None:
        self._scope = scope
        self._sub_request_id = sub_request_id
        self._reserving = reserving
        self._settled = False

    def settle(
        self,
        confirmed: int,
        unconfirmed: int,
        outcome: str,
        failure_kind: Optional[str] = None,
    ) -> None:
        if self._settled:
            return
        self._settled = True
        if self._reserving:
            self._scope._ledger.settle(
                self._scope._conversation_key,
                self._scope._source_name,
                self._sub_request_id,
                consumed=confirmed,
                unconfirmed=unconfirmed,
                outcome=outcome,
                failure_kind=failure_kind,
            )
        elif confirmed + unconfirmed:
            self._scope._ledger.add(
                self._scope._conversation_key,
                confirmed + unconfirmed,
            )
        self._scope.confirmed += confirmed
        self._scope.unconfirmed += unconfirmed


class _SubcallCreditScope:
    """Allows a provider to reserve/settle an auxiliary call within the same conversation cap."""

    def __init__(
        self,
        *,
        ledger: CreditLedger,
        policy: CreditPolicy,
        conversation_key: str,
        source_name: str,
        request_id: Optional[str],
        reserving: bool,
    ) -> None:
        self._ledger = ledger
        self._policy = policy
        self._conversation_key = conversation_key
        self._source_name = source_name
        self._request_id = request_id
        self._reserving = reserving
        # Non-reserving ledgers do not hold the main /search credit ahead of time,
        # so account for it when checking whether an auxiliary call fits the cap.
        self._pending_main = 0 if reserving else 1
        self.confirmed = 0
        self.unconfirmed = 0
        self.dispatch_tracked = False
        self.search_dispatched = False

    def mark_dispatch_tracked(self) -> None:
        self.dispatch_tracked = True

    def mark_search_dispatched(self) -> None:
        self.dispatch_tracked = True
        self.search_dispatched = True

    def can_reserve(self) -> bool:
        return (
            self._ledger.used(self._conversation_key) + self._pending_main
            < self._policy.limit_per_conversation
        )

    def try_reserve(self, sub_key: str) -> Optional[_SubcallReservation]:
        if not self.can_reserve():
            return None
        sub_request_id = f"{self._request_id}:{sub_key}" if self._request_id else sub_key
        if self._reserving:
            if (
                self._ledger.reserve(
                    self._conversation_key,
                    self._source_name,
                    sub_request_id,
                )
                == "duplicate"
            ):
                return None
        return _SubcallReservation(
            self, sub_request_id, reserving=self._reserving
        )


_CURRENT_CREDIT_SCOPE: contextvars.ContextVar[Optional[_SubcallCreditScope]] = (
    contextvars.ContextVar("_CURRENT_CREDIT_SCOPE", default=None)
)


class InventorySearchService:
    """Runs one search against one named inventory."""

    def __init__(
        self,
        providers: Mapping[Inventory, PropertyProvider],
        *,
        ledger: Optional[CreditLedger] = None,
        policy: Optional[CreditPolicy] = None,
        cache: Optional[LiveResultCache] = None,
    ) -> None:
        self._cache = cache
        self._providers = dict(providers)
        self._ledger: CreditLedger = ledger or InMemoryCreditLedger()
        self._policy = policy or CreditPolicy()

    async def search(
        self,
        inventory: Inventory,
        conversation_key: str,
        criteria: SearchCriteria,
        *,
        request_id: Optional[str] = None,
    ) -> InventoryOutcome:
        provider = self._providers.get(inventory)
        if provider is None:
            raise ValueError(f"no provider is configured for {inventory.value!r} inventory")
        live = provider.is_live
        limit = self._policy.limit_per_conversation if live else None
        # A ledger that can reserve records the request before it is sent and
        # refuses a repeated request id. Others keep the simple add() flow.
        reserving = live and request_id is not None and hasattr(self._ledger, "reserve")

        # A repeat of a recent live search is answered from our own cache: no
        # call, no credit, and the original fetch time stays on the result.
        key = None
        if live and self._cache is not None and self._cache.enabled:
            key = cache_key(provider.source_name, criteria)
            hit = self._cache.get(key)
            if hit is not None:
                cached_result, age = hit
                processed = self._postprocess(cached_result, criteria, live)
                return InventoryOutcome(
                    status=OK if processed.listings else NO_RESULTS,
                    inventory=inventory,
                    source=provider.source_name,
                    result=processed,
                    message=None if processed.listings else _MESSAGES[NO_RESULTS],
                    credits_used_total=self._ledger.used(conversation_key),
                    credits_limit=limit,
                    request_id=request_id,
                    served_from_cache=True,
                    cache_age_seconds=int(age),
                )

        if live and self._ledger.used(conversation_key) >= self._policy.limit_per_conversation:
            return InventoryOutcome(
                status=CREDIT_LIMIT_REACHED,
                inventory=inventory,
                source=provider.source_name,
                message=_MESSAGES[CREDIT_LIMIT_REACHED],
                credits_used_total=self._ledger.used(conversation_key),
                credits_limit=limit,
                request_id=request_id,
            )

        if reserving and self._ledger.reserve(
            conversation_key, provider.source_name, request_id
        ) == "duplicate":
            return InventoryOutcome(
                status=DUPLICATE_REQUEST,
                inventory=inventory,
                source=provider.source_name,
                message=_MESSAGES[DUPLICATE_REQUEST],
                credits_used_total=self._ledger.used(conversation_key),
                credits_limit=limit,
                request_id=request_id,
            )

        def settle(confirmed: int, unconfirmed: int, outcome: str,
                   kind: Optional[FailureKind] = None,
                   *,
                   kind_text: Optional[str] = None) -> None:
            """Record the final credit position of this request."""
            if reserving:
                self._ledger.settle(
                    conversation_key, provider.source_name, request_id,
                    consumed=confirmed, unconfirmed=unconfirmed, outcome=outcome,
                    failure_kind=kind.value if kind else kind_text,
                )
            elif confirmed + unconfirmed:
                self._ledger.add(conversation_key, confirmed + unconfirmed)

        scope = (
            _SubcallCreditScope(
                ledger=self._ledger,
                policy=self._policy,
                conversation_key=conversation_key,
                source_name=provider.source_name,
                request_id=request_id,
                reserving=reserving,
            )
            if live
            else None
        )
        token = _CURRENT_CREDIT_SCOPE.set(scope)
        try:
            result = await provider.search(criteria)
        except InventoryBudgetError:
            settle(0, 0, CREDIT_LIMIT_REACHED)
            return self._failure(
                provider, CREDIT_LIMIT_REACHED, None,
                (scope.confirmed + scope.unconfirmed) if scope else 0,
                conversation_key, limit, request_id=request_id,
                confirmed=scope.confirmed if scope else 0,
                unconfirmed=scope.unconfirmed if scope else 0,
            )
        except InventoryRequestError:
            settle(0, 0, INVALID_REQUEST)
            return self._failure(
                provider, INVALID_REQUEST, None,
                (scope.confirmed + scope.unconfirmed) if scope else 0,
                conversation_key, limit, request_id=request_id,
                confirmed=scope.confirmed if scope else 0,
                unconfirmed=scope.unconfirmed if scope else 0,
            )
        except InventoryConfigError:
            settle(0, 0, NOT_CONFIGURED, FailureKind.AUTH_FAILURE)
            return self._failure(
                provider, NOT_CONFIGURED, FailureKind.AUTH_FAILURE,
                (scope.confirmed + scope.unconfirmed) if scope else 0,
                conversation_key, limit, request_id=request_id,
                confirmed=scope.confirmed if scope else 0,
                unconfirmed=scope.unconfirmed if scope else 0,
            )
        except InventoryError as exc:
            # Refused calls and explicitly non-billable responses are free.
            # Any other failure after the request was sent is counted conservatively,
            # but as unconfirmed: its real cost is not known.
            charge = 0
            if (
                live
                and exc.request_sent
                and exc.failure_kind not in _FREE_FAILURES
                and getattr(exc, "billable", None) is not False
            ):
                charge = 1
            settle(0, charge, FAILED, exc.failure_kind)
            total_confirmed = scope.confirmed if scope else 0
            total_unconfirmed = charge + (scope.unconfirmed if scope else 0)
            total_charge = charge + total_confirmed + (scope.unconfirmed if scope else 0)
            return self._failure(
                provider, FAILED, exc.failure_kind, total_charge, conversation_key,
                limit, request_id=request_id, confirmed=total_confirmed,
                unconfirmed=total_unconfirmed,
            )
        except asyncio.CancelledError:
            if live:
                unconfirmed_main = (
                    0
                    if (scope is not None and scope.dispatch_tracked and not scope.search_dispatched)
                    else 1
                )
                settle(0, unconfirmed_main, FAILED, kind_text="CancelledError")
            raise
        except Exception as exc:
            # A call may have been made: keep the conservative hold when dispatched
            # (or when dispatch state is unknown for providers without tracking).
            if live:
                unconfirmed_main = (
                    0
                    if (scope is not None and scope.dispatch_tracked and not scope.search_dispatched)
                    else 1
                )
                settle(0, unconfirmed_main, FAILED, kind_text=type(exc).__name__)
            raise
        finally:
            _CURRENT_CREDIT_SCOPE.reset(token)

        confirmed = unconfirmed = 0
        if live:
            if result.credits_used is not None:
                confirmed = result.credits_used
            else:
                unconfirmed = 1  # call succeeded but its cost was not reported
            settle(confirmed, unconfirmed, OK if result.listings else NO_RESULTS)
        total_confirmed = confirmed + (scope.confirmed if scope else 0)
        total_unconfirmed = unconfirmed + (scope.unconfirmed if scope else 0)
        charged = total_confirmed + total_unconfirmed
        if key is not None:
            self._cache.put(key, result)

        result = self._postprocess(result, criteria, live)
        status = OK if result.listings else NO_RESULTS
        return InventoryOutcome(
            status=status,
            inventory=inventory,
            source=provider.source_name,
            result=result,
            message=None if result.listings else _MESSAGES[NO_RESULTS],
            credits_charged=charged,
            credits_used_total=self._ledger.used(conversation_key) if live else None,
            credits_limit=limit,
            credits_confirmed=total_confirmed,
            credits_unconfirmed=total_unconfirmed,
            request_id=request_id,
        )

    # ------------------------------------------------------------------
    def _failure(
        self,
        provider: PropertyProvider,
        status: str,
        kind: Optional[FailureKind],
        charge: int,
        conversation_key: str,
        limit: Optional[int],
        *,
        request_id: Optional[str] = None,
        confirmed: int = 0,
        unconfirmed: int = 0,
    ) -> InventoryOutcome:
        live = provider.is_live
        message = _MESSAGES.get(status) if status != FAILED else CUSTOMER_MESSAGES.get(kind)
        return InventoryOutcome(
            status=status,
            inventory=provider.inventory,
            source=provider.source_name,
            failure_kind=kind,
            message=message,
            credits_charged=charge,
            credits_used_total=self._ledger.used(conversation_key) if live else None,
            credits_limit=limit,
            credits_confirmed=confirmed,
            credits_unconfirmed=unconfirmed,
            request_id=request_id,
        )

    @staticmethod
    def _postprocess(
        result: ProviderResult, criteria: SearchCriteria, live: bool
    ) -> ProviderResult:
        excluded: Dict[str, int] = dict(result.excluded)
        listings, removed = dedupe(result.listings)
        if removed:
            excluded[EXCLUDED_DUPLICATES] = excluded.get(EXCLUDED_DUPLICATES, 0) + removed
        if live:
            kept: List[NormalizedProperty] = []
            for listing in listings:
                checked, reason = _apply_checks(listing, criteria)
                if reason:
                    excluded[reason] = excluded.get(reason, 0) + 1
                else:
                    kept.append(checked)
            listings = kept
        return dataclasses.replace(result, listings=tuple(listings), excluded=excluded)
