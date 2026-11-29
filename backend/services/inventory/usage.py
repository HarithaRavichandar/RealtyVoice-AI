# -*- coding: utf-8 -*-
"""Per-provider usage tracking (in memory).

Records what each live provider was asked and what it cost, tied to the
conversation and request, so usage can be inspected and a provider's daily
budget enforced. A request id is counted once, so a repeated record (for
example after a retry in our own code) never double-counts. The persistent
per-conversation credit ledger is separate and unchanged; this does not touch
it. Counts reset when the process restarts.

Nothing here stores keys, request bodies or listing content.
"""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone
from typing import Deque, Dict, List, Optional, Set, Tuple


def _utc_day(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d")


class ProviderUsageTracker:
    def __init__(self, *, max_events: int = 500) -> None:
        self._lock = threading.Lock()
        self._seen: Set[Tuple[str, str]] = set()
        self._events: Deque[dict] = deque(maxlen=max_events)
        self._requests: Dict[str, int] = {}
        self._credits_by_day: Dict[Tuple[str, str], int] = {}
        self._outcomes: Dict[str, Dict[str, int]] = {}

    def record(
        self,
        provider_key: str,
        *,
        conversation_key: str,
        request_id: Optional[str],
        status: str,
        credits: int = 0,
        failure_kind: Optional[str] = None,
        at: Optional[datetime] = None,
    ) -> bool:
        """Record one outcome. Returns False when this request was already counted."""
        moment = at or datetime.now(timezone.utc)
        with self._lock:
            if request_id is not None:
                marker = (provider_key, request_id)
                if marker in self._seen:
                    return False
                self._seen.add(marker)
            self._requests[provider_key] = self._requests.get(provider_key, 0) + 1
            day_key = (provider_key, _utc_day(moment))
            self._credits_by_day[day_key] = self._credits_by_day.get(day_key, 0) + max(credits, 0)
            per = self._outcomes.setdefault(provider_key, {})
            per[status] = per.get(status, 0) + 1
            self._events.append({
                "at": moment.isoformat(),
                "provider": provider_key,
                "conversation": conversation_key,
                "request_id": request_id,
                "status": status,
                "credits": max(credits, 0),
                "failure_kind": failure_kind,
            })
            return True

    def credits_today(self, provider_key: str, *, now: Optional[datetime] = None) -> int:
        day = _utc_day(now or datetime.now(timezone.utc))
        with self._lock:
            return self._credits_by_day.get((provider_key, day), 0)

    def snapshot(self, *, recent: int = 50) -> dict:
        with self._lock:
            providers = {
                key: {
                    "requests": count,
                    "outcomes": dict(self._outcomes.get(key, {})),
                    "credits_by_day": {
                        day: c for (k, day), c in sorted(self._credits_by_day.items()) if k == key
                    },
                }
                for key, count in self._requests.items()
            }
            events: List[dict] = list(self._events)[-recent:]
        return {"providers": providers, "recent_events": events}

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()
            self._events.clear()
            self._requests.clear()
            self._credits_by_day.clear()
            self._outcomes.clear()


USAGE = ProviderUsageTracker()
