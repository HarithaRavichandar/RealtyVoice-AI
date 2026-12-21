# -*- coding: utf-8 -*-
"""Phase 7G.3D regression tests for RV-7G-002: Exploratory search metadata consistency (Scenarios A-Z)."""

from __future__ import annotations

from decimal import Decimal

from fastapi.testclient import TestClient
import pytest

from backend import config
from backend.database import get_db
from backend.main import app
from backend.models import Conversation, Message, Property
from backend.orchestrator.router import _build_search_outcome, _extract_exploratory_flag
from backend.orchestrator.schemas import AgentResponse, SearchOutcomeInfo
from backend.tests.test_multi_turn_conversations import chat, say, tool


def _seed_demo_bangalore_properties(session_factory) -> tuple[int, int]:
    with session_factory() as db:
        p1 = Property(
            project_name="Budget 2BHK",
            location="Bangalore",
            property_type="Apartment",
            configuration="2 BHK",
            listing_price=Decimal("5500000"),
            source_name="kaggle_house_price_india",
        )
        p2 = Property(
            project_name="Spacious 3BHK",
            location="Bangalore",
            property_type="Apartment",
            configuration="3 BHK",
            listing_price=Decimal("9000000"),
            source_name="kaggle_house_price_india",
        )
        p3 = Property(
            project_name="Another 3BHK",
            location="Bangalore",
            property_type="Apartment",
            configuration="3 BHK",
            listing_price=Decimal("9500000"),
            source_name="kaggle_house_price_india",
        )
        db.add_all([p1, p2, p3])
        db.commit()
        return p1.property_id, p2.property_id


def _get_state(session_factory, sid: str) -> dict:
    prev = app.dependency_overrides.get(get_db)

    def _override():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as client:
            resp = client.get(f"/api/conversations/{sid}/state")
            assert resp.status_code == 200, resp.text
            return resp.json()
    finally:
        if prev is not None:
            app.dependency_overrides[get_db] = prev
        else:
            app.dependency_overrides.pop(get_db, None)


def test_scenarios_a_to_f_u_v_y_exact_t10_repro_and_saved_pref_protection(monkeypatch, chat):
    """Covers A, B, C, D, E, F, U, V, Y."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_demo_bangalore_properties(chat.session_factory)
    sid = chat.new_session()

    # Normal search establishes saved preferences (2 BHK, 6000000) -> exploratory=False (D)
    r_norm = chat.turn(
        sid,
        "Show me 2 BHK apartments in Bangalore under 60 lakh.",
        tool(
            "search_properties",
            {
                "location": "Bangalore",
                "property_type": "Apartment",
                "configuration": "2 BHK",
                "max_budget": 6000000,
            },
        ),
        say("Here is a 2 BHK apartment in Bangalore."),
    )
    assert r_norm["search_outcome"]["status"] == "ok"
    assert r_norm["search_outcome"]["exploratory"] is False
    assert r_norm["requirements"]["configuration"] == "2 BHK"
    assert Decimal(str(r_norm["requirements"]["budget_max"])) == Decimal("6000000")

    # Exact manual T10 exploratory search (A, B, E, F, V, Y)
    r_exp = chat.turn(
        sid,
        "Just exploring, show me 3 BHK apartments in Bangalore under 1 crore. Do not change my saved preferences.",
        tool(
            "search_properties",
            {
                "location": "Bangalore",
                "property_type": "Apartment",
                "configuration": "3 BHK",
                "max_budget": 10000000,
                "exploratory": True,
                "sort": "price_asc",
            },
        ),
        say("These are temporary 3 BHK results; your saved preferences remain 2 BHK under 60 lakh."),
    )
    assert len(chat.last_calls) == 2  # V: single search, no duplicate dispatch
    assert r_exp["search_outcome"]["status"] == "ok"
    assert r_exp["search_outcome"]["inventory"] == "demo"
    assert r_exp["search_outcome"]["exploratory"] is True  # B
    assert r_exp["requirements"]["configuration"] == "2 BHK"  # E, Y
    assert Decimal(str(r_exp["requirements"]["budget_max"])) == Decimal("6000000")
    assert any(p["configuration"] == "3 BHK" for p in r_exp["matched_properties"])  # F

    # GET state matches POST (C, U)
    state = _get_state(chat.session_factory, sid)
    assert state["search_outcome"] == r_exp["search_outcome"]
    assert state["search_outcome"]["exploratory"] is True
    assert state["requirements"]["configuration"] == "2 BHK"


def test_scenarios_g_h_i_m_pagination_restoration_and_return_to_normal(monkeypatch, chat):
    """Covers G, H, I, M."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    with chat.session_factory() as db:
        for i in range(25):
            db.add(
                Property(
                    project_name=f"Exp 3BHK {i}",
                    location="Bangalore",
                    property_type="Apartment",
                    configuration="3 BHK",
                    listing_price=Decimal(str(7000000 + i * 100000)),
                    source_name="kaggle_house_price_india",
                )
            )
            db.add(
                Property(
                    project_name=f"Norm 2BHK {i}",
                    location="Bangalore",
                    property_type="Apartment",
                    configuration="2 BHK",
                    listing_price=Decimal(str(4000000 + i * 50000)),
                    source_name="kaggle_house_price_india",
                )
            )
        db.commit()

    sid = chat.new_session()
    chat.turn(
        sid,
        "Save 2 BHK apartment in Bangalore under 60 lakh.",
        tool(
            "search_properties",
            {"location": "Bangalore", "property_type": "Apartment", "configuration": "2 BHK", "max_budget": 6000000},
        ),
        say("Saved 2 BHK."),
    )
    # Normal pagination (H) — deterministic pre-Groq path, 0 LLM calls
    r_norm_p2 = chat.turn(sid, "Show me more options.")
    assert r_norm_p2["search_outcome"]["exploratory"] is False
    assert r_norm_p2["search_outcome"]["status"] == "ok"

    # Exploratory search + exploratory pagination (G, I)
    chat.turn(
        sid,
        "Just exploring 3 BHK apartments in Bangalore under 1 crore without changing my saved preferences.",
        tool(
            "search_properties",
            {
                "location": "Bangalore",
                "property_type": "Apartment",
                "configuration": "3 BHK",
                "max_budget": 10000000,
                "exploratory": True,
            },
        ),
        say("Showing temporary 3 BHK."),
    )
    r_exp_p2 = chat.turn(sid, "Show me more options.")
    assert r_exp_p2["search_outcome"]["exploratory"] is True
    assert r_exp_p2["search_outcome"]["status"] == "ok"
    state_after_exp = _get_state(chat.session_factory, sid)
    assert state_after_exp["search_outcome"]["exploratory"] is True

    # Returning to normal saved-preference search clears exploratory (M)
    r_back = chat.turn(
        sid,
        "Show me apartments matching my saved preferences.",
        tool("search_properties", {}),
        say("Here are your saved 2 BHK options."),
    )
    assert r_back["search_outcome"]["exploratory"] is False
    assert _get_state(chat.session_factory, sid)["search_outcome"]["exploratory"] is False


def test_scenarios_j_k_l_details_comparison_and_followup_context(monkeypatch, chat):
    """Covers J, K, L."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    p1_id, p2_id = _seed_demo_bangalore_properties(chat.session_factory)
    sid = chat.new_session()

    chat.turn(
        sid,
        "Just exploring 3 BHK apartments in Bangalore without changing my saved preferences.",
        tool(
            "search_properties",
            {"location": "Bangalore", "property_type": "Apartment", "configuration": "3 BHK", "exploratory": True},
        ),
        say("Temporary 3 BHK results."),
    )

    # J: property details follow-up (deterministic explicit-ID path, 0 LLM calls)
    r_det = chat.turn(sid, f"Tell me about property {p2_id}")
    assert r_det["search_outcome"]["status"] == "no_search"
    assert _get_state(chat.session_factory, sid)["search_outcome"]["exploratory"] is True

    # K: comparison follow-up (deterministic explicit-ID path, 0 LLM calls)
    r_cmp = chat.turn(sid, f"Compare property {p1_id} and {p2_id}")
    assert r_cmp["search_outcome"]["status"] == "no_search"

    # L: non-search follow-up
    r_thanks = chat.turn(sid, "Thanks!", say("You're welcome!"))
    assert r_thanks["search_outcome"]["status"] == "no_search"
    state = _get_state(chat.session_factory, sid)
    assert state["search_outcome"]["status"] == "ok"
    assert state["search_outcome"]["is_previous"] is False
    assert state["search_outcome"]["exploratory"] is True


def test_scenarios_n_o_p_live_exploratory_normal_and_cached(monkeypatch, chat):
    """Covers N, O, P."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "live")
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 3)

    async def _fake_live_search(**kwargs):
        return {
            "tool": "search_live_properties",
            "mode": "live",
            "items": [
                {
                    "source": "99acres",
                    "listing_kind": "resale",
                    "external_id": "exp-1",
                    "title": "3 BHK Exploratory Live",
                    "price_display": "₹90 lakh",
                    "location": "Whitefield, Bangalore",
                    "configuration": "3 BHK",
                }
            ],
            "total": 1,
            "more_pages_available": True,
            "served_from_our_cache": bool(kwargs.get("_cached_test")),
            "credits": {"used_this_search": 1, "remaining": 2},
            "providers": {"requested": ["99acres"], "active": ["99acres"]},
        }

    monkeypatch.setattr(
        "backend.orchestrator.services.agent_service.execute_search_live_properties",
        _fake_live_search,
    )

    sid = chat.new_session()
    # O: normal live search
    r_live_norm = chat.turn(
        sid,
        "Find 2 BHK in Whitefield",
        tool("search_live_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
        say("Found live listing."),
    )
    assert r_live_norm["search_outcome"]["inventory"] == "live"
    assert r_live_norm["search_outcome"]["exploratory"] is False
    assert _get_state(chat.session_factory, sid)["search_outcome"]["exploratory"] is False

    # N: exploratory live search
    r_live_exp = chat.turn(
        sid,
        "Just exploring 3 BHK in Whitefield without changing my saved preferences.",
        tool("search_live_properties", {"location": "Whitefield", "configuration": "3 BHK", "exploratory": True}),
        say("Found exploratory live listing."),
    )
    assert r_live_exp["search_outcome"]["inventory"] == "live"
    assert r_live_exp["search_outcome"]["exploratory"] is True
    assert _get_state(chat.session_factory, sid)["search_outcome"]["exploratory"] is True

    # P: cached exploratory live pagination via _build_search_outcome contract
    cached_outcome = _build_search_outcome(
        [
            {
                "tool_name": "search_live_properties",
                "arguments": {"location": "Whitefield", "exploratory": True},
                "result": {
                    "served_from_our_cache": True,
                    "more_pages_available": False,
                    "pagination": {"exploratory": True, "cache_served_only": True},
                    "items": [],
                },
            }
        ],
        matched_properties=[],
        live_listings=[],
        turn_id=3,
    )
    assert cached_outcome.from_cache is True
    assert cached_outcome.exploratory is True


def test_scenarios_q_r_x_precedence_missing_explicit_false_and_malformed():
    """Covers Q, R, X."""
    # Q: historical record missing exploratory metadata
    assert _extract_exploratory_flag({"items": [], "pagination": {"mode": "demo"}}, None) is False

    # R: explicit False in pagination overrides truthy top-level / argument fallback
    assert (
        _extract_exploratory_flag(
            {"exploratory": True, "pagination": {"exploratory": False}},
            {"exploratory": True},
        )
        is False
    )

    # X: malformed optional metadata handled safely
    assert _extract_exploratory_flag({"exploratory": "yes", "pagination": "bad"}, {"exploratory": 1}) is False
    outcome = _build_search_outcome(
        [
            {
                "tool_name": "search_properties",
                "arguments": {"exploratory": "not-a-bool"},
                "result": {"items": [], "pagination": "invalid", "has_more": "maybe"},
            }
        ],
        matched_properties=[],
        live_listings=[],
        turn_id=1,
    )
    assert outcome.status == "empty"
    assert outcome.exploratory is False


def test_scenarios_s_t_empty_and_failed_exploratory_outcomes(monkeypatch, chat):
    """Covers S, T."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()

    # S: empty exploratory search
    r_empty = chat.turn(
        sid,
        "Just exploring villas in Mysore without changing my saved preferences.",
        tool("search_properties", {"location": "Mysore", "property_type": "Villa", "exploratory": True}),
        say("No villas matched in Mysore."),
    )
    assert r_empty["search_outcome"]["status"] == "empty"
    assert r_empty["search_outcome"]["exploratory"] is True
    assert _get_state(chat.session_factory, sid)["search_outcome"]["exploratory"] is True

    # T: failed search preserves exploratory and sets is_previous=True
    failed_outcome = _build_search_outcome(
        [
            {
                "tool_name": "search_live_properties",
                "arguments": {"location": "Whitefield", "exploratory": True},
                "result": {"error": "live_search_failed", "message": "Provider timeout."},
            }
        ],
        matched_properties=[],
        live_listings=[],
        turn_id=2,
    )
    assert failed_outcome.status == "failed"
    assert failed_outcome.is_previous is True
    assert failed_outcome.exploratory is True


def test_scenario_w_public_api_field_contract_unchanged():
    """Covers W."""
    expected_outcome_fields = {
        "status",
        "inventory",
        "turn_id",
        "is_previous",
        "referenceable",
        "more_available",
        "from_cache",
        "exploratory",
        "message",
    }
    assert set(SearchOutcomeInfo.model_fields.keys()) == expected_outcome_fields
    assert "search_outcome" in AgentResponse.model_fields


def test_scenario_z_transaction_rollback_safety(dbsession, monkeypatch):
    """Covers Z."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    from backend.orchestrator.services.conversation import create_conversation
    from backend.orchestrator.services.tool_executor import execute_tool

    conv = create_conversation(dbsession, channel="browser_text")
    dbsession.commit()

    execute_tool(
        session=dbsession,
        tool_name="search_properties",
        payload={"location": "Bangalore", "exploratory": True},
        conversation_id=conv.conversation_id,
    )
    dbsession.rollback()

    refreshed = dbsession.get(Conversation, conv.conversation_id)
    assert refreshed is not None
    assert refreshed.temp_requirements is None
    assert (
        dbsession.query(Message)
        .filter(Message.conversation_id == conv.conversation_id)
        .count()
        == 0
    )
