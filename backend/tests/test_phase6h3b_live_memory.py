# -*- coding: utf-8 -*-
"""Phase 6H.3B offline acceptance tests: live listing memory, deterministic details & comparisons."""

from __future__ import annotations

from typing import Any, Dict, List

import httpx
import pytest

from backend.models import CallbackRequest, Conversation, Lead, Message as MessageModel
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.live_property_memory import (
    LiveMemoryState,
    parse_live_reference_request,
    render_live_property_comparison,
    resolve_displayed_live_listings,
)
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_unified_five_providers_phase6g1 import _five_provider_handler


def _setup_five_displayed(monkeypatch, chat):
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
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
        say("Shown."),
    )
    assert len(r["live_listings"]) == 5
    return sid, r, seen


def test_scenarios_a_b_c_e_ordinal_details_attributes_and_multi_compare(monkeypatch, chat):  # noqa: F811
    sid, r, seen = _setup_five_displayed(monkeypatch, chat)
    base_calls = len(chat.llm.calls)
    assert len(seen) == 7

    # B: Ordinal details 1..5 with 0 Groq calls and 0 provider calls
    for idx, word in enumerate(("first", "second", "third", "fourth", "fifth")):
        det = chat.turn(sid, f"Tell me more about the {word} property.")
        expected_id = r["live_listings"][idx]["listing_id"]
        assert expected_id in det["reply"]
        assert len(chat.llm.calls) == base_calls
        assert len(seen) == 7

    # C: Focused attribute questions (price, area, carpet-area non-fabrication, furnishing, parking, possession, availability, link)
    assert "₹85 lakh" in chat.turn(sid, "What is the price of the first property?")["reply"]
    assert "1150" in chat.turn(sid, "What is the area of the second property?")["reply"]
    assert "Not provided (carpet area not recorded)" in chat.turn(sid, "What is its carpet area?")["reply"]  # "its" resolves to #2; covered_area never fabricated as carpet_sqft
    assert "Not provided" in chat.turn(sid, "Is the second property furnished?")["reply"]
    assert "not provided" in chat.turn(sid, "Does the first property have parking?")["reply"].lower()
    assert "Not provided" in chat.turn(sid, "Is the second property ready to move?")["reply"]
    assert "does **not** establish current availability" in chat.turn(sid, "Is the first property still available?")["reply"]
    assert "https://www.99acres.com/99-1" in chat.turn(sid, "Send me the listing link for the first property.")["reply"]

    # E: Compare 2, 3, and 5 displayed properties (0 Groq calls, 0 provider calls)
    c2 = chat.turn(sid, "Compare the first and third properties.")
    assert "Cheapest:" in c2["reply"] and "99-1" in c2["reply"] and "HC-1" in c2["reply"]
    c3 = chat.turn(sid, "Compare properties 1, 2 and 3.")
    assert "99-1" in c3["reply"] and "MB-1" in c3["reply"] and "HC-1" in c3["reply"]
    c5 = chat.turn(sid, "Compare all these properties.")
    assert all(card["listing_id"] in c5["reply"] for card in r["live_listings"])
    assert len(chat.llm.calls) == base_calls
    assert len(seen) == 7

    # K: Saved requirements unchanged, 0 leads, 0 callbacks
    assert c5["requirements"]["configuration"] == "2 BHK"
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(CallbackRequest).count() == 0


def test_scenario_d_exact_monetary_comparisons_ranges_rent_and_currencies():
    items = [
        {"_position": 1, "listing_id": "A", "title": "Prop A", "source": "P1", "price": "9612345", "currency": "INR", "purpose": "sale"},
        {"_position": 2, "listing_id": "B", "title": "Prop B", "source": "P2", "price": "12345678", "currency": "INR", "purpose": "sale"},
    ]
    disp, _ = render_live_property_comparison(items)
    assert "₹96.12 lakh" in disp and "₹1.23 crore" in disp
    assert "₹27.33 lakh" in disp  # 12345678 - 9612345 = 2733333 -> 27.33 lakh
    assert "28.4%" in disp

    # Overlapping ranges -> cannot establish definitive cheapest
    disp_ov, _ = render_live_property_comparison([
        {"_position": 1, "listing_id": "R1", "title": "Range 1", "source": "P1", "price": "5000000", "price_max": "9000000", "currency": "INR"},
        {"_position": 2, "listing_id": "R2", "title": "Range 2", "source": "P2", "price": "7000000", "price_max": "11000000", "currency": "INR"},
    ])
    assert "overlapping price ranges" in disp_ov.lower()

    # Different currencies -> refuse arithmetic
    disp_curr, _ = render_live_property_comparison([
        {"_position": 1, "listing_id": "C1", "title": "INR", "source": "P1", "price": "5000000", "currency": "INR"},
        {"_position": 2, "listing_id": "C2", "title": "USD", "source": "P2", "price": "100000", "currency": "USD"},
    ])
    assert "cannot be completed" in disp_curr.lower()

    # Sale vs rent -> refuse arithmetic
    disp_rent, _ = render_live_property_comparison([
        {"_position": 1, "listing_id": "S1", "title": "Sale", "source": "P1", "price": "5000000", "currency": "INR", "purpose": "sale"},
        {"_position": 2, "listing_id": "RN1", "title": "Rent", "source": "P2", "price": "45000", "currency": "INR", "purpose": "rent"},
    ])
    assert "cannot be completed" in disp_rent.lower()


def test_scenario_f_identity_collision_and_provider_qualified_lookup(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    overrides = {
        "api.99.test": lambda req: httpx.Response(200, json={
            "success": True, "credits_used": 1,
            "results": [{"id": "SHARED-123", "kind": "property", "title": "99acres Shared Unit", "url": "https://www.99acres.com/s", "city": "Bangalore", "locality": "Whitefield", "bedrooms": 2, "price": 8500000}],
            "total": 1, "page": 1,
        }),
        "api.mb.test": lambda req: httpx.Response(200, json={
            "success": True, "credits_used": 1,
            "results": [{"id": "SHARED-123", "title": "Magicbricks Shared Unit", "url": "https://www.magicbricks.com/s", "city": "Bangalore", "locality": "Whitefield", "bedrooms": 2, "price": 9000000}],
            "total": 1, "page": 1,
        }),
    }
    _enable_all_five(monkeypatch, _five_provider_handler(seen, overrides=overrides), credits_limit=10)
    sid = chat.new_session()
    chat.turn(sid, "2 BHK in Whitefield, Bangalore", tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}), say("Shown."))

    # Unqualified ID -> asks which provider
    amb = chat.turn(sid, "Tell me about listing ID SHARED-123")
    assert "multiple providers" in amb["reply"].lower()

    # Provider-qualified ID -> resolves cleanly
    qual = chat.turn(sid, "Tell me about the 99acres listing with ID SHARED-123")
    assert "99acres Shared Unit" in qual["reply"]


def test_scenarios_g_h_i_j_isolation_restart_invalid_latest_and_legacy(monkeypatch, chat):  # noqa: F811
    sid1, r1, seen = _setup_five_displayed(monkeypatch, chat)

    # G: Second isolated conversation with no search does not see sid1's results
    sid2 = chat.new_session()
    no_res = chat.turn(sid2, "Tell me more about the first property.")
    assert "No live listings have been displayed" in no_res["reply"]

    # H: Out-of-range #6, mixed historical+live, unknown ID, ambiguous "it" before single ref
    assert "Only 5 live listing(s)" in chat.turn(sid1, "Tell me about property number 6")["reply"]
    assert "cannot mix historical" in chat.turn(sid1, "Compare property ID 100 and the first property")["reply"].lower()
    assert "couldn't find" in chat.turn(sid1, "Tell me about listing ID UNKNOWN-999")["reply"].lower()
    assert "Which of the 5" in chat.turn(sid1, "Is it furnished?")["reply"]

    # G (restart): Resolve directly from fresh DB session without in-memory state
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid1).first()
        mem = resolve_displayed_live_listings(db, conv.conversation_id)
        assert len(mem.displayed) == 5
        assert mem.displayed[0]["listing_id"] == r1["live_listings"][0]["listing_id"]

    # J: Legacy tool result without _evidence refuses exact arithmetic safely
    legacy_mem = LiveMemoryState(
        displayed=(
            {"_position": 1, "listing_id": "LEG-1", "title": "Legacy 1", "source": "P1", "price_display": "₹80 lakh", "_has_evidence": False},
            {"_position": 2, "listing_id": "LEG-2", "title": "Legacy 2", "source": "P2", "price_display": "₹90 lakh", "_has_evidence": False},
        ),
        latest_was_empty_or_failed=False,
        latest_error_message=None,
        last_referenced_indices=(),
    )
    parsed = parse_live_reference_request("Compare the first and second properties", legacy_mem)
    assert parsed.status == "compare"
    leg_disp, _ = render_live_property_comparison(list(legacy_mem.displayed))
    assert "cannot be completed" in leg_disp.lower()

    # I: Newer empty/failed search blocks silent fallback to older displayed set
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid1).first()
        db.add(MessageModel(
            conversation_id=conv.conversation_id,
            turn_id=99,
            role="tool",
            content="{}",
            tool_name="search_live_properties",
            tool_call_id="empty-99",
            tool_result={"tool": "search_live_properties", "inventory": "live", "items": []},
            tool_status="ok",
        ))
        db.commit()
    clar = chat.turn(sid1, "Tell me more about the first property.")
    assert "returned no matching listings" in clar["reply"].lower()
