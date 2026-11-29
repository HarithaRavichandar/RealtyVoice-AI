# -*- coding: utf-8 -*-
"""Short-lived, in-memory cache of live search results (roadmap task 5.5).

Why it exists: every live call spends API.SH credits, and a repeated question
should not. This is our own cache and assumes nothing about API.SH caching.

Deliberate limits:

* memory only, per process, never written to disk or the database (the
  storage terms of the source data are not known);
* entries expire after a short TTL (``LIVE_CACHE_TTL_SECONDS``, default 10
  minutes; 0 turns the cache off);
* only successful searches with listings are kept: failures and empty results
  are never cached, so a transient problem is not repeated;
* the key is the provider plus the normalised search criteria, so a different
  location, budget, type or bedroom count is always a fresh call.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Callable, Hashable, Optional, Tuple

from .models import ProviderResult, SearchCriteria


def cache_key(source: str, criteria: SearchCriteria) -> Hashable:
    def norm(value):
        return value.strip().casefold() if isinstance(value, str) else value

    return (
        source,
        norm(criteria.location),
        norm(criteria.property_type),
        norm(criteria.configuration),
        criteria.min_budget,
        criteria.max_budget,
        criteria.possession_before,
        criteria.page,
    )


class LiveResultCache:
    def __init__(
        self,
        ttl_seconds: float,
        *,
        max_entries: int = 100,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = max(0.0, float(ttl_seconds))
        self._max = max(1, int(max_entries))
        self._clock = clock
        self._items: "OrderedDict[Hashable, Tuple[float, ProviderResult]]" = OrderedDict()
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self._ttl > 0

    def get(self, key: Hashable) -> Optional[Tuple[ProviderResult, float]]:
        """The cached result and its age in seconds, or None."""
        if not self.enabled:
            return None
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return None
            stored_at, result = entry
            age = self._clock() - stored_at
            if age >= self._ttl:
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return result, age

    def put(self, key: Hashable, result: ProviderResult) -> None:
        if not self.enabled or not result.listings:
            return
        with self._lock:
            self._items[key] = (self._clock(), result)
            self._items.move_to_end(key)
            while len(self._items) > self._max:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
