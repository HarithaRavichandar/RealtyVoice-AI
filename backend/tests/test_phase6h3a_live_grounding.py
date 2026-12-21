# -*- coding: utf-8 -*-
"""Phase 6H.3A offline tests: grounded live rendering, requirement sync, exploratory & no-search guards."""

from __future__ import annotations

from typing import Any, Dict, List

import httpx
import pytest

from backend import config
from backend.models import CallbackRequest, Lead, Message as MessageModel
from backend.orchestrator.providers.groq_provider import GroqProviderError
from backend.orchestrator.services import agent_service, tool_executor
from backend.services.inventory.portal_adapters import LocalityCache
from backend.services.inventory.result_cache import LiveResultCache
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_unified_five_providers_phase6g1 import _five_provider_handler


def test_scenario_a_grounded_live_response_overrides_llm_hallucination(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7)

    sid = chat.new_session()
    r = chat.turn(
        sid,
        "I'm looking for a 2 BHK apartment in Whitefield, Bangalore, between 50 lakh and 1.5 crore.",
        tool(
            "search_live_properties",
            {
                "location": "Whitefield, Bangalore",
                "property_type": "apartment",
                "configuration": "2 BHK",
                "min_budget": 5000000,
                "max_budget": 15000000,
            },
        ),
        # Deliberately wrong LLM prose (hallucinated price & furnishing)
        say("Great news! All properties cost ₹99 Cr and are Fully Furnished with free parking!"),
    )
    assert len(seen) == 7
    assert "₹99 Cr" not in r["reply"]
    assert "Fully Furnished" not in r["reply"]
    assert "HC-1" in r["reply"] and "99-1" in r["reply"]
    assert "₹96 lakh" in r["reply"]
    assert "availability is unverified" in r["reply"].lower()
    assert len(r["live_listings"]) == 5


def test_scenario_b_c_currency_ranges_rent_and_missing_attributes():
    items = [
        {"listing_id": "L1", "title": "Exact 50L", "locality": "Whitefield", "source": "P1", "price": 5000000, "bedrooms": 2, "builtup_sqft": 1100},
        {"listing_id": "L2", "title": "Exact 87L", "locality": "Whitefield", "source": "P2", "price": 8700000, "bedrooms": 2, "carpet_sqft": 950},
        {"listing_id": "L3", "title": "Exact 1.2Cr", "locality": "Whitefield", "source": "P3", "price": 12000000, "bedrooms_min": 4},
        {"listing_id": "L4", "title": "Range 1.5Cr", "locality": "Whitefield", "source": "P4", "price": 12000000, "price_max": 15000000, "bedrooms": 3},
        {"listing_id": "L5", "title": "Rent Unit", "locality": "Whitefield", "source": "P5", "price": 45000, "purpose": "rent", "bedrooms": 2},
    ]
    res = agent_service._render_grounded_live_response([
        {"tool_name": "search_live_properties", "result": {"total": 5, "items": items}}
    ])
    assert res is not None
    display, spoken = res
    assert "₹50 lakh" in display
    assert "₹87 lakh" in display
    assert "₹1.2 crore" in display
    assert "₹1.5 crore" in display
    assert "₹45,000/month" in display
    assert "1100 sq ft (built-up)" in display and "(carpet)" not in display.splitlines()[2]
    assert "4+ BHK" in display and "4 BHK" not in display
    assert "Furnishing: Not provided" in display
    assert "Possession: Not provided" in display
    assert "50 lakh rupees" in spoken

    # Missing price
    res_np = agent_service._render_grounded_live_response([
        {"tool_name": "search_live_properties", "result": {"total": 1, "items": [{"listing_id": "NP1", "title": "No Price", "locality": "Whitefield", "source": "P1"}]}}
    ])
    assert res_np is not None and "Price not recorded" in res_np[0]


def test_scenario_d_provider_coverage_and_no_results(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=3)
    sid = chat.new_session()
    r = chat.turn(
        sid,
        "Find 2 BHK in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Ignored LLM text"),
    )
    assert "Skipped (credit budget): housing, squareyards" in r["reply"]
    assert "Results from: 99acres, magicbricks, nobroker" in r["reply"]


def test_scenario_e_f_requirement_persistence_and_exploratory(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7)
    sid = chat.new_session()

    # E: Normal search persists explicit requirements without separate update_customer_requirements
    r1 = chat.turn(
        sid,
        "I'm looking for a 2 BHK apartment in Whitefield, Bangalore, between 50 lakh and 1.5 crore.",
        tool(
            "search_live_properties",
            {
                "location": "Whitefield, Bangalore",
                "property_type": "apartment",
                "configuration": "2 BHK",
                "min_budget": 5000000,
                "max_budget": 15000000,
            },
        ),
        say("Found listings."),
    )
    assert r1["requirements"]["location"] == "Whitefield, Bangalore"
    assert r1["requirements"]["configuration"] == "2 BHK"
    assert r1["requirements"]["budget_min"] == "5000000"
    assert r1["requirements"]["budget_max"] == "15000000"

    # F: Exploratory 3 BHK search preserves saved 2 BHK requirements
    r2 = chat.turn(
        sid,
        "Just for comparison, temporarily show me 3 BHK apartments without changing my preferences.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "3 BHK", "property_type": "apartment"}),
        say("Temporary 3 BHK options."),
    )
    assert r2["requirements"]["configuration"] == "2 BHK"
    assert r2["requirements"]["location"] == "Whitefield, Bangalore"
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(CallbackRequest).count() == 0


def test_scenario_g_unnecessary_search_prevention_allows_implicit_discovery(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7)
    sid = chat.new_session()

    # Over-eager LLM emits search_live_properties on greeting, requirement-only, and explicit no-search
    chat.turn(
        sid,
        "Hello!",
        tool("search_live_properties", {"location": "Bangalore"}),
        say("Hello! How can I help?"),
    )
    chat.turn(
        sid,
        "My budget is up to 1.5 crore",
        tool("search_live_properties", {"location": "Bangalore", "max_budget": 15000000}),
        say("Saved your budget."),
    )
    chat.turn(
        sid,
        "Do not search yet, just remember Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore"}),
        say("Okay, I will not search yet."),
    )
    assert seen == []

    # Legitimate implicit discovery ("I'm looking for a 2 BHK apartment in Whitefield.") IS allowed
    r = chat.turn(
        sid,
        "I'm looking for a 2 BHK apartment in Whitefield.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "property_type": "apartment"}),
        say("Found."),
    )
    assert len(seen) == 7
    assert len(r["live_listings"]) == 5


def test_scenario_h_i_fallback_and_sanitization(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    overrides = {
        "api.99.test": lambda req: httpx.Response(200, json={
            "success": True, "credits_used": 1,
            "results": [{"id": "XSS-1", "kind": "property", "title": "<script>alert(1)</script>2 BHK Safe Title", "url": "https://www.99acres.com/xss-1", "city": "Bangalore", "locality": "Whitefield", "bedrooms": 2, "price": 8500000}],
            "total": 1, "page": 1,
        })
    }
    _enable_all_five(monkeypatch, _five_provider_handler(seen, overrides=overrides), credits_limit=7)
    sid = chat.new_session()

    # Simulate final Groq failure after successful live search
    orig_cc = chat.llm.chat_completion
    calls = 0

    async def _fail_on_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise GroqProviderError("simulated rate limit")
        return await orig_cc(*args, **kwargs)

    monkeypatch.setattr(chat.llm, "chat_completion", _fail_on_second)
    r = chat.turn(
        sid,
        "2 BHK in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
    )
    assert len(seen) == 7  # no search re-execution
    assert "<script>" not in r["reply"]
    assert "Safe Title" in r["reply"]
    assert "₹85 lakh" in r["reply"]


def test_scenario_j_locality_cache_only_uses_five_dispatches(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    sy_cache, hc_cache = _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7)
    sy_cache.put(LocalityCache.make_key("Bangalore", "Whitefield", "buy"), 777)
    hc_cache.put(LocalityCache.make_key("Bengaluru", "Whitefield", "buy", provider="housing"), "/in/buy/bengaluru/whitefield-gid/")

    sid = chat.new_session()
    chat.turn(
        sid,
        "2 BHK apartment in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "property_type": "apartment"}),
        say("Found."),
    )
    assert len(seen) == 5  # 5 search dispatches, 0 autocomplete dispatches
    assert all(not s["path"].endswith("/autocomplete") for s in seen)
