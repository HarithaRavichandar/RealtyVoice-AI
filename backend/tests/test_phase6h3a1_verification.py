# -*- coding: utf-8 -*-
"""Phase 6H.3A.1 targeted verification tests: _evidence, identity, req-sync safety, multi-tool consistency."""

from __future__ import annotations

from typing import Any, Dict, List

import httpx
import pytest

from backend.models import Lead, Message as MessageModel
from backend.orchestrator.services import agent_service
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_unified_five_providers_phase6g1 import _five_provider_handler


def test_objective_1_numeric_price_evidence_and_non_inr_rent_preservation(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    overrides = {
        "api.99.test": lambda req: httpx.Response(200, json={
            "success": True, "credits_used": 1,
            "results": [
                {"id": "99-EXACT", "kind": "property", "title": "Non-rounded 96.12L", "url": "https://www.99acres.com/1", "city": "Bangalore", "locality": "Whitefield", "bedrooms": 2, "price": 9612345},
            ],
            "total": 1, "page": 1,
        }),
        "api.mb.test": lambda req: httpx.Response(200, json={
            "success": True, "credits_used": 1,
            "results": [
                {"id": "MB-POR", "title": "Price On Request Unit", "url": "https://www.magicbricks.com/2", "city": "Bangalore", "locality": "Whitefield", "bedrooms": 2, "price_text": "Price on Request"},
            ],
            "total": 1, "page": 1,
        }),
        "api.hc.test": lambda req: (
            httpx.Response(200, json={"success": True, "data": {"city": "Bengaluru", "results": [{"id": "wf", "name": "Whitefield, Bengaluru", "type": "locality", "canonical": "/in/buy/bengaluru/whitefield-gid/", "usable_in_search": True}]}, "meta": {"credits_used": 1}})
            if req.url.path.endswith("/autocomplete")
            else httpx.Response(200, json={
                "success": True, "data": {"city": "Bengaluru", "page": 1, "total_count": 1, "listings": [{
                    "listing_id": "HC-USD", "type": "resale", "title": "USD Listing", "url": "https://housing.com/usd",
                    "bedrooms": 2, "price": {"amount": 250000, "currency": "USD"},
                    "location": {"city": {"name": "Bengaluru"}, "locality": {"name": "Whitefield"}},
                }]}, "meta": {"credits_used": 1},
            })
        ),
    }
    _enable_all_five(monkeypatch, _five_provider_handler(seen, overrides=overrides), credits_limit=7)
    sid = chat.new_session()
    r = chat.turn(
        sid,
        "2 BHK in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Shown."),
    )
    with chat.session_factory() as db:
        row = db.query(MessageModel).filter(MessageModel.tool_name == "search_live_properties").first()
        assert row is not None and isinstance(row.tool_result, dict)
        ev = row.tool_result.get("_evidence")
        assert isinstance(ev, list) and len(ev) == len(r["live_listings"])
        by_id = {e["external_id"]: e for e in ev}
        assert by_id["99-EXACT"]["price"] == "9612345"
        assert by_id["HC-USD"]["currency"] == "USD"
        assert by_id["HC-USD"]["price"] == "250000"
        # _evidence must NEVER be sent to Groq in compact payload
        compact = agent_service._compact_search_tool_result("search_live_properties", row.tool_result)
        assert "_evidence" not in compact
    assert "USD 250,000" in r["reply"]
    assert "Price on Request" in r["reply"]


def test_objective_2_same_external_id_across_two_providers_not_overwritten(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    overrides = {
        "api.99.test": lambda req: httpx.Response(200, json={
            "success": True, "credits_used": 1,
            "results": [{"id": "SHARED-123", "kind": "property", "title": "99acres Unit", "url": "https://www.99acres.com/shared", "city": "Bangalore", "locality": "Whitefield", "bedrooms": 2, "price": 8500000}],
            "total": 1, "page": 1,
        }),
        "api.mb.test": lambda req: httpx.Response(200, json={
            "success": True, "credits_used": 1,
            "results": [{"id": "SHARED-123", "title": "Magicbricks Unit", "url": "https://www.magicbricks.com/shared", "city": "Bangalore", "locality": "Whitefield", "bedrooms": 2, "price": 9000000}],
            "total": 1, "page": 1,
        }),
    }
    _enable_all_five(monkeypatch, _five_provider_handler(seen, overrides=overrides), credits_limit=7)
    sid = chat.new_session()
    r = chat.turn(
        sid,
        "2 BHK in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Done."),
    )
    shared = [c for c in r["live_listings"] if c["listing_id"] == "SHARED-123"]
    assert len(shared) == 2
    assert {c["source"] for c in shared} == {
        "99acres listing (via the API.SH data service)",
        "Magicbricks listing (via the API.SH data service)",
    }


def test_objective_3_requirement_sync_safety_a_through_i(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=20)
    sid = chat.new_session()

    # H: Initial explicit search persists without update_customer_requirements
    r_h = chat.turn(
        sid,
        "Find 2 BHK apartment in Whitefield, Bangalore under 80 lakh",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "property_type": "apartment", "max_budget": 8000000}),
        say("Initial."),
    )
    assert r_h["requirements"]["budget_max"] == "8000000"
    assert r_h["requirements"]["configuration"] == "2 BHK"

    # A & B: Customer requests apartments without changing budget or BHK; mocked LLM supplies wrong 1.5Cr and 3 BHK
    r_ab = chat.turn(
        sid,
        "Show me apartments in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "property_type": "apartment", "configuration": "3 BHK", "max_budget": 15000000}),
        say("Preserved."),
    )
    assert r_ab["requirements"]["budget_max"] == "8000000"
    assert r_ab["requirements"]["configuration"] == "2 BHK"

    # F: Explicit "do not change my saved preferences" blocks update_customer_requirements too
    r_f = chat.turn(
        sid,
        "Do not change my saved preferences, just show 3 BHK in Whitefield, Bangalore",
        tool("update_customer_requirements", {"configuration": "3 BHK"}),
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "3 BHK"}),
        say("Kept 2 BHK."),
    )
    assert r_f["requirements"]["configuration"] == "2 BHK"

    # C & D: Explicit change to 1.5 crore, then explicit removal of budget_max
    r_c = chat.turn(
        sid,
        "Change my budget to 1.5 crore and find 2 BHK in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "max_budget": 15000000}),
        say("Updated."),
    )
    assert r_c["requirements"]["budget_max"] == "15000000"

    r_d = chat.turn(
        sid,
        "Please withdraw my maximum price limit",
        tool("update_customer_requirements", {"budget_max": None}),
        say("Cleared max budget."),
    )
    assert r_d["requirements"]["budget_max"] is None


def test_objective_4_multiple_searches_align_cards_and_side_effects_not_suppressed(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=20)
    sid = chat.new_session()

    # Two live searches in one turn -> live_listings and reply both reflect ONLY the latest search
    r_two = chat.turn(
        sid,
        "Find 2 BHK in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        tool("search_live_properties", {"location": "Indiranagar, Bangalore", "configuration": "2 BHK"}),
        say("Ignored."),
    )
    assert len(r_two["live_listings"]) == 1
    assert r_two["live_listings"][0]["listing_id"] in r_two["reply"]

    # Search + register_lead in one turn -> side-effect workflow message NOT suppressed
    r_lead = chat.turn(
        sid,
        "Find 2 BHK in Whitefield, Bangalore and my name is Asha, phone 9876543210, you may save my contact details",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        tool("register_lead", {"customer_name": "Asha", "phone": "9876543210", "contact_storage_consent": True}),
        say("I've registered your contact details, Asha, and found matching live listings."),
    )
    assert "registered your contact details" in r_lead["reply"]
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 1
