# -*- coding: utf-8 -*-
"""Lightweight structured execution telemetry for unified property discovery."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class TelemetryEvent:
    """Observable execution stage metric (no PII, secrets, or model reasoning)."""

    stage: str
    outcome: str
    duration_ms: float
    verified_requests: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "outcome": self.outcome,
            "duration_ms": round(self.duration_ms, 2),
            "verified_requests": self.verified_requests,
            "metadata": dict(self.metadata),
        }


class ExecutionTelemetryRecorder:
    """Collects per-turn stage telemetry for observability and future dashboards."""

    def __init__(self) -> None:
        self._events: List[TelemetryEvent] = []

    def record(
        self,
        stage: str,
        outcome: str,
        *,
        started_at: Optional[float] = None,
        duration_ms: Optional[float] = None,
        verified_requests: int = 0,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> TelemetryEvent:
        elapsed = (
            duration_ms
            if duration_ms is not None
            else ((time.perf_counter() - started_at) * 1000.0 if started_at is not None else 0.0)
        )
        ev = TelemetryEvent(
            stage=stage,
            outcome=outcome,
            duration_ms=elapsed,
            verified_requests=verified_requests,
            metadata=dict(metadata or {}),
        )
        self._events.append(ev)
        return ev

    @property
    def events(self) -> List[TelemetryEvent]:
        return list(self._events)

    def to_list(self) -> List[Dict[str, Any]]:
        return [e.to_dict() for e in self._events]
