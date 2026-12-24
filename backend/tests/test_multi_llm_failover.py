# -*- coding: utf-8 -*-
"""Focused tests for Gemini provider, multi-LLM failover, and source URL safety."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.orchestrator.providers.base import (
    BaseLLMProvider,
    Message,
    MessageRole,
    ProviderResponse,
    ToolCall,
    ToolDefinition,
)
from backend.orchestrator.providers.factory import create_llm_provider
from backend.orchestrator.providers.failover_provider import FailoverLLMProvider
from backend.orchestrator.providers.gemini_provider import (
    GeminiProvider,
    GeminiProviderError,
)
from backend.orchestrator.services.discovery_filters import resolve_source_navigation_request


def test_gemini_provider_inference_and_tool_call_normalization(monkeypatch):
    class _FakeModels:
        def generate_content(self, model, contents, config):
            fc = SimpleNamespace(name="search_properties", args={"location": "Whitefield", "max_budget": 10000000})
            part_tc = SimpleNamespace(function_call=fc, text=None)
            part_txt = SimpleNamespace(function_call=None, text="Checking listings.")
            cand = SimpleNamespace(
                finish_reason="STOP",
                content=SimpleNamespace(parts=[part_tc, part_txt]),
            )
            usage = SimpleNamespace(prompt_token_count=10, candidates_token_count=5, total_token_count=15)
            return SimpleNamespace(candidates=[cand], usage_metadata=usage)

    monkeypatch.setattr("backend.orchestrator.providers.gemini_provider.genai.Client", lambda api_key: SimpleNamespace(models=_FakeModels()))
    prov = GeminiProvider(api_key="test-gemini-key", model="gemini-2.5-flash")
    resp = asyncio.run(
        prov.chat_completion(
            [
                Message(role=MessageRole.SYSTEM, content="You are helpful."),
                Message(role=MessageRole.USER, content="Find 2 BHK in Whitefield."),
            ],
            tools=[
                ToolDefinition(
                    name="search_properties",
                    description="Search properties",
                    parameters={"type": "object", "properties": {"location": {"type": "string"}}, "additionalProperties": False},
                )
            ],
        )
    )
    assert resp.content == "Checking listings."
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].function_name == "search_properties"
    assert resp.tool_calls[0].arguments["location"] == "Whitefield"
    assert prov.last_usage == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def test_failover_gemini_429_and_timeout_to_groq_and_both_unavailable():
    class _Fail429Provider(BaseLLMProvider):
        model = "gemini-2.5-flash"
        async def chat_completion(self, messages, tools=None, **kwargs):
            raise GeminiProviderError("Quota exceeded", status_code=429, category="rate_limit")

    class _TimeoutProvider(BaseLLMProvider):
        model = "gemini-2.5-flash"
        async def chat_completion(self, messages, tools=None, **kwargs):
            raise GeminiProviderError("Timed out", status_code=504, category="timeout")

    class _OkGroq(BaseLLMProvider):
        model = "openai/gpt-oss-20b"
        last_usage = {"total_tokens": 20}
        async def chat_completion(self, messages, tools=None, **kwargs):
            return ProviderResponse(content="Groq fallback ok", tool_calls=[])

    # 1. 429 -> Groq fallback
    f1 = FailoverLLMProvider(primary=_Fail429Provider(), fallback=_OkGroq())
    r1 = asyncio.run(f1.chat_completion([Message(role=MessageRole.USER, content="hi")]))
    assert r1.content == "Groq fallback ok"
    assert f1.telemetry[0]["fallback_used"] is True
    assert f1.telemetry[0]["fallback_reason"] == "rate_limit"

    # 2. Timeout -> Groq fallback
    f2 = FailoverLLMProvider(primary=_TimeoutProvider(), fallback=_OkGroq())
    r2 = asyncio.run(f2.chat_completion([Message(role=MessageRole.USER, content="hi")]))
    assert r2.content == "Groq fallback ok"
    assert f2.telemetry[0]["fallback_reason"] == "timeout"

    # 3. Both unavailable
    f3 = FailoverLLMProvider(primary=_Fail429Provider(), fallback=_TimeoutProvider())
    with pytest.raises(GeminiProviderError):
        asyncio.run(f3.chat_completion([Message(role=MessageRole.USER, content="hi")]))


def test_missing_gemini_credentials_retains_groq_only(monkeypatch):
    monkeypatch.setattr("backend.config.LLM_PRIMARY_PROVIDER", "gemini")
    monkeypatch.setattr("backend.config.GEMINI_API_KEY", "")
    monkeypatch.setattr("backend.config.GROQ_API_KEY", "test-groq-key")
    prov = create_llm_provider()
    assert prov.__class__.__name__ == "GroqProvider"


def test_source_navigation_url_preserves_ampersand_and_rejects_unsafe():
    valid_url = "https://www.magicbricks.com/propertyDetails/2-BHK&id=4d423837373530383337"
    nav = resolve_source_navigation_request(
        "Open the original listing for the first property",
        [{"inventory": "live", "listing_id": "87750837", "title": "Sowparnika", "source": "Magicbricks", "url": valid_url}],
    )
    assert nav is not None
    assert valid_url in nav["message"]
    assert "[View Original Listing](" in nav["message"]

    unsafe = resolve_source_navigation_request(
        "Open the original listing for the first property",
        [{"inventory": "live", "listing_id": "1", "title": "Bad", "source": "X", "url": "javascript:alert(1)"}],
    )
    assert unsafe is not None
    assert unsafe["url"] is None
    assert "javascript:" not in unsafe["message"]
