# -*- coding: utf-8 -*-
"""Phase 6B.2B regression tests: mode-aware routing, prompt compaction, 429 fallbacks,
transaction safety, and flat/apartment alias matching (all offline)."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import config
from backend.database import Base
from backend.main import app
from backend.models.lead import Lead
from backend.models.property import Property
from backend.orchestrator.providers.base import ProviderResponse, ToolCall
from backend.orchestrator.providers.groq_provider import GroqProvider, GroqRateLimitError
from backend.orchestrator.services import agent_service
from backend.services.lead_matching import evaluate
from backend.services.property_search import PropertySearchService
from test_multi_turn_conversations import chat, say, tool  # noqa: F401


def test_demo_mode_hides_live_tool_and_routes_ordinary_search_safely(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()
    chat.turn(
        sid,
        "2 BHK in Whitefield",
        tool("search_live_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
        say("Here are sample properties in Whitefield."),
    )
    sent_tool_names = {t.name for t in chat.last_calls[0]["tools"]}
    assert "search_properties" in sent_tool_names
    assert "search_live_properties" not in sent_tool_names
    # Residual search_live_properties call was translated safely to search_properties
    payloads = chat.tool_payloads(key="search_properties")
    assert payloads[0]["tool"] == "search_properties"


def test_demo_mode_explicit_live_request_does_not_substitute_demo_data(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 0)
    sid = chat.new_session()
    chat.turn(
        sid,
        "Show me live listings from 99acres in Whitefield",
        tool("search_live_properties", {"location": "Whitefield"}),
        say("Live search is unavailable in demo mode."),
    )
    payloads = chat.tool_payloads(key="live_search_disabled")
    assert payloads[0]["error"] == "live_search_disabled"
    assert chat.tool_payloads(key="search_properties") == []


def test_prompt_compaction_achieves_30pct_reduction_and_two_calls_for_demo_search(monkeypatch, chat):
    from backend.orchestrator.providers.groq_provider import compact_schema
    from backend.orchestrator.services.provider_tools import get_provider_tool_definitions

    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    tools = [t for t in get_provider_tool_definitions() if t.name != "search_live_properties"]
    tools_chars = len(
        json.dumps(
            [{"name": t.name, "description": t.description, "parameters": compact_schema(t.parameters)} for t in tools]
        )
    )
    combined_demo = len(agent_service._DEMO_SYSTEM_PROMPT) + tools_chars
    assert combined_demo < 22985 * 0.70  # >30% reduction vs 22,985 baseline

    sid = chat.new_session()
    chat.turn(
        sid,
        "Find 2 BHK in Whitefield",
        tool("search_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
        say("Found sample listings."),
    )
    assert len(chat.last_calls) == 2


def test_groq_429_distinguishes_tpm_vs_rpm_and_respects_retry_after(monkeypatch):
    def _run(coro):
        return asyncio.run(coro)

    async def _check():
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                429,
                headers={"retry-after": "7", "x-ratelimit-remaining-tokens": "0"},
                json={"error": {"message": "Rate limit reached on tokens per minute (TPM)"}},
            )

        p = GroqProvider(
            api_key="gsk_test",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        with pytest.raises(GroqRateLimitError) as exc_info:
            await p.chat_completion([agent_service.Message(role=agent_service.MessageRole.USER, content="hi")])
        assert exc_info.value.retry_after == "7"
        assert exc_info.value.limit_type == "tokens"

    _run(_check())

    # _chat_with_retry respects Retry-After via mocked sleep and stops when > _MAX_RETRY_WAIT
    slept: list[float] = []

    async def fake_sleep(secs: float) -> None:
        slept.append(secs)

    monkeypatch.setattr(agent_service.asyncio, "sleep", fake_sleep)

    class _RateLimitedOnce:
        def __init__(self):
            self.calls = 0

        async def chat_completion(self, messages, tools=None):
            self.calls += 1
            if self.calls == 1:
                raise GroqRateLimitError("rate limited", retry_after="3", limit_type="requests")
            return ProviderResponse(content="ok", tool_calls=[])

    resp = _run(
        agent_service._chat_with_retry(
            _RateLimitedOnce(),
            [agent_service.Message(role=agent_service.MessageRole.USER, content="hi")],
            [],
        )
    )
    assert resp.content == "ok"
    assert slept == [3.5]


def test_grounded_fallbacks_for_search_zero_match_reqs_only_initial_429_and_side_effects(
    monkeypatch, chat
):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    monkeypatch.setattr(config, "LLM_RATE_LIMIT_MAX_RETRIES", 0)
    monkeypatch.setattr(agent_service, "_MAX_TOTAL_RETRY_WAIT", 0.0)

    orig_chat_completion = chat.llm.chat_completion

    async def _raising_chat_completion(*args, **kwargs):
        res = await orig_chat_completion(*args, **kwargs)
        if isinstance(res, BaseException):
            raise res
        return res

    monkeypatch.setattr(chat.llm, "chat_completion", _raising_chat_completion)

    # Case E4: Initial LLM call fails -> HTTP 429, no requirements invented
    sid0 = chat.new_session()
    chat.llm.queue.append(GroqRateLimitError("rate limit", retry_after="5", limit_type="tokens"))
    r0 = chat.client.post("/api/agent/turn", json={"session_id": sid0, "message": "Hi"})
    assert r0.status_code == 429

    # Case E1: update_customer_requirements succeeds -> late 429 -> deterministic ack & persisted reqs
    sid1 = chat.new_session()
    r1 = chat.turn(
        sid1,
        "I want 2 BHK in Whitefield",
        tool("update_customer_requirements", {"location": "Whitefield", "configuration": "2 BHK"}),
        GroqRateLimitError("rate limit", retry_after="5", limit_type="tokens"),
    )
    assert "Whitefield" in r1["reply"] and "2 BHK" in r1["reply"]
    assert "could not be completed" in r1["reply"].lower()
    assert r1["requirements"]["location"] == "Whitefield"

    # Case E2: Search returns matches -> late 429 -> deterministic summary with matched properties
    with chat.session_factory() as db:
        db.add(
            Property(
                project_name="Fallback Heights",
                location="Whitefield",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("9500000"),
                source_name="kaggle_house_price_india",
            )
        )
        db.commit()
    sid_match = chat.new_session()
    r_match = chat.turn(
        sid_match,
        "Show 2 BHK in Whitefield",
        tool("search_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
        GroqRateLimitError("rate limit", retry_after="5", limit_type="tokens"),
    )
    assert "Fallback Heights" in r_match["reply"]
    assert len(r_match["matched_properties"]) == 1
    assert r_match["matched_properties"][0]["project_name"] == "Fallback Heights"

    # Case E3: Search zero results -> late 429 -> accurate zero-match fallback
    sid2 = chat.new_session()
    r2 = chat.turn(
        sid2,
        "Find 5 BHK in Indiranagar",
        tool("search_properties", {"location": "Indiranagar", "configuration": "5 BHK"}),
        GroqRateLimitError("rate limit", retry_after="5", limit_type="tokens"),
    )
    assert "could not find matching" in r2["reply"].lower()
    assert r2["matched_properties"] == []

    # Case E5: Side-effect tool (register_lead) -> late 429 -> rolled back, HTTP 429
    sid3 = chat.new_session()
    chat.llm.queue.extend(
        [
            tool("register_lead", {"name": "Test Buyer", "phone": "9000000001"}),
            GroqRateLimitError("rate limit", retry_after="5", limit_type="tokens"),
        ]
    )
    r3 = chat.client.post("/api/agent/turn", json={"session_id": sid3, "message": "My name is Test Buyer, 9000000001"})
    assert r3.status_code == 429
    with chat.session_factory() as db:
        assert db.query(Lead).filter(Lead.phone == "9000000001").count() == 0


def test_flat_apartment_alias_matching_vs_public_exact_api_contract(dbsession):
    p_flat = Property(
        project_name="Flat One",
        location="Whitefield",
        property_type="flat",
        configuration="2 BHK",
        listing_price=Decimal("9500000"),
        source_name="kaggle_house_price_india",
    )
    p_apt = Property(
        project_name="Apt Two",
        location="Whitefield",
        property_type="apartment",
        configuration="2 BHK",
        listing_price=Decimal("9800000"),
        source_name="kaggle_house_price_india",
    )
    p_villa = Property(
        project_name="Villa Three",
        location="Whitefield",
        property_type="Villa",
        configuration="2 BHK",
        listing_price=Decimal("15000000"),
        source_name="kaggle_house_price_india",
    )
    dbsession.add_all([p_flat, p_apt, p_villa])
    dbsession.flush()

    svc = PropertySearchService(session_factory=lambda: dbsession, close_session=False)
    # Public exact-match default preserves exact contract:
    total_exact, res_exact = svc.search(location="Whitefield", property_type="apartment")
    assert total_exact == 1 and [p.project_name for p in res_exact] == ["Apt Two"]

    # Agent alias-aware matching treats flat <-> apartment as equivalent, keeps Villa distinct:
    total_alias, res_alias = svc.search(
        location="Whitefield", property_type="apartment", alias_property_types=True
    )
    assert total_alias == 2
    assert {p.project_name for p in res_alias} == {"Flat One", "Apt Two"}
    assert evaluate(p_flat, {"property_type": "apartment"}).criteria[0].status == "match"
    assert evaluate(p_villa, {"property_type": "apartment"}).criteria[0].status == "mismatch"
