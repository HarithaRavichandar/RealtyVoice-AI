# -*- coding: utf-8 -*-
"""Bounded multi-LLM failover provider with cooldowns and sanitized telemetry."""

from __future__ import annotations

import logging
import time
from typing import Any, Optional, Sequence

from .base import BaseLLMProvider, Message, ProviderResponse, ToolDefinition

logger = logging.getLogger(__name__)


def _classify_recoverable_error(exc: Exception) -> tuple[bool, str, Optional[float]]:
    """Return (is_recoverable, category, retry_after_seconds)."""
    status_code = getattr(exc, "status_code", None)
    category = getattr(exc, "category", None)
    retry_after = getattr(exc, "retry_after", None)
    msg = str(exc).lower()

    if status_code == 429 or category == "rate_limit" or "429" in msg or "rate limit" in msg or "quota" in msg or "resource_exhausted" in msg:
        return True, "rate_limit", float(retry_after) if retry_after is not None else 60.0
    if category == "timeout" or "timeout" in msg or "timed out" in msg or status_code == 504:
        return True, "timeout", 15.0
    if (isinstance(status_code, int) and 500 <= status_code < 600) or category == "upstream_5xx" or any(
        k in msg for k in ("500", "502", "503", "service unavailable", "bad gateway")
    ):
        return True, "upstream_5xx", 15.0
    if category == "network_error" or any(k in msg for k in ("connection", "network", "dns", "reset")):
        return True, "network_error", 10.0
    if status_code == 400 and "thought_signature" in msg:
        return True, "gemini_signature_error", 5.0
    return False, str(category or "non_recoverable"), None


class FailoverLLMProvider(BaseLLMProvider):
    """Wraps a primary and fallback LLM provider with bounded cooldowns and telemetry."""

    def __init__(
        self,
        *,
        primary: BaseLLMProvider,
        fallback: Optional[BaseLLMProvider],
        primary_name: str = "gemini",
        fallback_name: str = "groq",
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.primary_name = primary_name
        self.fallback_name = fallback_name
        self._primary_cooldown_until: float = 0.0
        self.telemetry: list[dict[str, Any]] = []

    async def chat_completion(
        self,
        messages: Sequence[Message],
        tools: Optional[Sequence[ToolDefinition]] = None,
        **kwargs: Any,
    ) -> ProviderResponse:
        now = time.monotonic()
        if now >= self._primary_cooldown_until:
            t0 = time.perf_counter()
            try:
                resp = await self.primary.chat_completion(messages, tools=tools, **kwargs)
                self.telemetry.append({
                    "provider": self.primary_name,
                    "model": getattr(self.primary, "model", None),
                    "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                    "fallback_used": False,
                    "token_usage": getattr(self.primary, "last_usage", None),
                })
                return resp
            except Exception as exc:
                recoverable, category, cooldown_s = _classify_recoverable_error(exc)
                if not recoverable or self.fallback is None:
                    self.telemetry.append({
                        "provider": self.primary_name,
                        "model": getattr(self.primary, "model", None),
                        "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
                        "fallback_used": False,
                        "error_category": category,
                    })
                    raise
                self._primary_cooldown_until = time.monotonic() + (cooldown_s or 30.0)
                logger.warning(
                    "Primary LLM %s failed (%s); failing over to %s",
                    self.primary_name,
                    category,
                    self.fallback_name,
                )
                t1 = time.perf_counter()
                fb_resp = await self.fallback.chat_completion(messages, tools=tools, **kwargs)
                self.telemetry.append({
                    "provider": self.fallback_name,
                    "model": getattr(self.fallback, "model", None),
                    "latency_ms": round((time.perf_counter() - t1) * 1000, 1),
                    "fallback_used": True,
                    "fallback_reason": category,
                    "error_category": category,
                    "token_usage": getattr(self.fallback, "last_usage", None),
                })
                return fb_resp

        if self.fallback is None:
            raise RuntimeError(f"Primary LLM {self.primary_name} is in cooldown and no fallback is configured.")

        t1 = time.perf_counter()
        fb_resp = await self.fallback.chat_completion(messages, tools=tools, **kwargs)
        self.telemetry.append({
            "provider": self.fallback_name,
            "model": getattr(self.fallback, "model", None),
            "latency_ms": round((time.perf_counter() - t1) * 1000, 1),
            "fallback_used": True,
            "fallback_reason": "primary_cooldown",
            "token_usage": getattr(self.fallback, "last_usage", None),
        })
        return fb_resp
