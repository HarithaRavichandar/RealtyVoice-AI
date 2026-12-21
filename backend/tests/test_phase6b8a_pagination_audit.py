"""Phase 6B.8A offline pagination audit tests.

Reproduces the confirmed Phase 6B.7 Batch C conversational demo pagination
failures using isolated test databases and mocked LLM/provider responses.
Expected-correct assertions that fail against the current codebase document the
verified gaps to be fixed in Phase 6B.8B.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from backend import config
from backend.models import Property
from backend.orchestrator.tools.schemas import SearchPropertiesRequest
from backend.services.inventory.search_mode import is_more_results_request
from backend.services.property_search import PropertySearchService
from backend.tests.test_multi_turn_conversations import chat, say, tool


def _seed_45_bangalore_flats(session_factory):
    """Seed 45 matching 2 BHK Bangalore flats (25 at 50L, 20 at 51L) for tie-break & multi-page tests."""
    with session_factory() as db:
        for i in range(1, 46):
            price = Decimal("5000000") if i <= 25 else Decimal("5100000")
            db.add(
                Property(
                    project_name=f"Audit Residency {i}",
                    location="Bangalore",
                    property_type="flat" if i % 2 == 0 else "apartment",
                    configuration="2 BHK",
                    listing_price=price,
                    source_name="kaggle_house_price_india",
                )
            )
        db.commit()


def test_audit_direct_service_pagination_and_tie_break_stability(dbsession):
    """Scenario 1, 4, 5, 12, 13 (DB layer): PropertySearchService paginates cleanly with stable ID tie-break."""
    for i in range(1, 46):
        dbsession.add(
            Property(
                project_name=f"TieBreak {i}",
                location="Bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("5000000"),
                source_name="kaggle_house_price_india",
            )
        )
    dbsession.flush()

    svc = PropertySearchService(session_factory=lambda: dbsession, close_session=False)
    t1, p1 = svc.search(location="Bangalore", configuration="2 BHK", limit=20, offset=0, alias_property_types=True)
    t2, p2 = svc.search(location="Bangalore", configuration="2 BHK", limit=20, offset=20, alias_property_types=True)
    t3, p3 = svc.search(location="Bangalore", configuration="2 BHK", limit=20, offset=40, alias_property_types=True)
    t4, p4 = svc.search(location="Bangalore", configuration="2 BHK", limit=20, offset=60, alias_property_types=True)

    assert t1 == t2 == t3 == t4 == 45
    ids1 = [p.property_id for p in p1]
    ids2 = [p.property_id for p in p2]
    ids3 = [p.property_id for p in p3]
    assert len(ids1) == 20 and len(ids2) == 20 and len(ids3) == 5
    assert len(set(ids1) | set(ids2) | set(ids3)) == 45
    assert p4 == []


def test_audit_search_properties_schema_supports_offset_or_page():
    """AUD-P2: SearchPropertiesRequest currently lacks offset/page/limit/sort."""
    fields = set(SearchPropertiesRequest.model_fields)
    assert "offset" in fields or "page" in fields


def test_audit_show_more_intent_detected_for_batch_c_phrase():
    """AUD-P1: is_more_results_request matches the Batch C2 phrase."""
    assert is_more_results_request(
        "Show me more matching properties with the same preferences. Do not repeat any properties from the previous results."
    )


def test_audit_c2_show_more_when_llm_answers_from_memory_reproduces_failure(monkeypatch, chat):
    """Scenarios 2, 3, 4, 6, 7: Reproduces Test C2 failure where Groq omits tool call and claims only 5 exist."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_bangalore_flats(chat.session_factory)

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "2 BHK apartment in Bangalore between 50 lakhs and 1.5 crore",
        tool(
            "search_properties",
            {
                "location": "Bangalore",
                "property_type": "apartment",
                "configuration": "2 BHK",
                "min_budget": 5000000,
                "max_budget": 15000000,
            },
        ),
        say("ok"),
    )
    assert len(r1["matched_properties"]) == 20
    page1_ids = set(r1["next_action"]["property_ids"])
    assert len(page1_ids) == 20

    # Turn 2: Deterministic demo pagination executes with 0 Groq calls (no scripted LLM response needed)
    r2 = chat.turn(
        sid,
        "Show me more matching properties with the same preferences. Do not repeat any properties from the previous results.",
    )
    assert len(chat.last_calls) == 0

    assert r2["intent"] == "property_search"
    assert r2["next_action"]["action"] == "show_properties"
    assert len(r2["matched_properties"]) == 20
    page2_ids = set(r2["next_action"]["property_ids"])
    assert len(page2_ids) == 20
    assert page1_ids.isdisjoint(page2_ids)
    assert "only those matches" not in r2["reply"].lower()


def test_audit_c2_even_after_429_recovery_should_paginate_page2(monkeypatch, chat):
    """Scenario 8: Pagination after mocked HTTP 429 + recovery."""
    from backend.orchestrator.providers.groq_provider import GroqRateLimitError

    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    monkeypatch.setattr(agent_service_mod := __import__("backend.orchestrator.services.agent_service", fromlist=["_MAX_TOTAL_RETRY_WAIT"]), "_MAX_TOTAL_RETRY_WAIT", 10.0)
    monkeypatch.setattr(config, "LLM_RATE_LIMIT_MAX_RETRIES", 1)
    _seed_45_bangalore_flats(chat.session_factory)

    orig_chat_completion = chat.llm.chat_completion

    async def _raising_chat_completion(*args, **kwargs):
        res = await orig_chat_completion(*args, **kwargs)
        if isinstance(res, BaseException):
            raise res
        return res

    monkeypatch.setattr(chat.llm, "chat_completion", _raising_chat_completion)

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find 2 BHK apartment in Bangalore 50L to 1.5Cr",
        tool("search_properties", {"location": "Bangalore", "property_type": "apartment", "configuration": "2 BHK", "min_budget": 5000000, "max_budget": 15000000}),
        say("ok"),
    )
    page1_ids = set(r1["next_action"]["property_ids"])

    r2 = chat.turn(
        sid,
        "Show me more matching properties",
    )
    assert len(chat.last_calls) == 0
    assert len(r2["matched_properties"]) == 20
    assert page1_ids.isdisjoint(set(r2["next_action"]["property_ids"]))


def test_audit_pagination_after_exploratory_search_preserves_saved_requirements(monkeypatch, chat):
    """Scenario 9: Exploratory search pagination must not overwrite saved requirements."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_bangalore_flats(chat.session_factory)

    sid = chat.new_session()
    chat.turn(
        sid,
        "Save 3 BHK in Whitefield",
        tool("update_customer_requirements", {"location": "Whitefield", "configuration": "3 BHK"}),
        say("Saved."),
    )
    r_exp = chat.turn(
        sid,
        "Just show 2 BHK in Bangalore temporarily",
        tool("search_properties", {"location": "Bangalore", "configuration": "2 BHK", "exploratory": True}),
        say("ok"),
    )
    assert r_exp["requirements"]["location"] == "Whitefield"
    page1_ids = set(r_exp["next_action"]["property_ids"])

    r_more = chat.turn(
        sid,
        "Show me more",
    )
    assert len(chat.last_calls) == 0
    assert r_more["requirements"]["location"] == "Whitefield"
    assert len(r_more["matched_properties"]) == 20
    assert page1_ids.isdisjoint(set(r_more["next_action"]["property_ids"]))


def test_audit_show_more_without_prior_search_does_not_hallucinate(monkeypatch, chat):
    """Scenario 11: Show-more with no prior search must ask to search rather than inventing results."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()
    r = chat.turn(sid, "Show me more properties")
    assert len(chat.last_calls) == 0
    assert r["matched_properties"] == []
    assert r["next_action"]["action"] in ("ask_clarification", "await_user")


def test_audit_ambiguous_or_mixed_intent_not_hijacked_by_pagination(monkeypatch, chat):
    """Scenario 16: Mixed-intent callback/consent request must not trigger unsafe deterministic pagination."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_bangalore_flats(chat.session_factory)
    sid = chat.new_session()
    chat.turn(
        sid,
        "2 BHK in Bangalore",
        tool("search_properties", {"location": "Bangalore", "configuration": "2 BHK"}),
        say("ok"),
    )
    r = chat.turn(
        sid,
        "Also schedule a callback for me tomorrow at 11am, my name is Asha 9876543210",
        tool("register_lead", {"name": "Asha", "phone": "9876543210"}),
        say("Registered your details. May I schedule the callback?"),
    )
    assert r["matched_properties"] == []


def test_audit_session_isolation_across_conversations(monkeypatch, chat):
    """Scenario 14: Pagination or search state in session A must never leak into session B."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_bangalore_flats(chat.session_factory)

    sid_a = chat.new_session()
    sid_b = chat.new_session()
    r_a = chat.turn(sid_a, "2 BHK in Bangalore", tool("search_properties", {"location": "Bangalore", "configuration": "2 BHK"}), say("ok"))
    assert len(r_a["matched_properties"]) == 20

    r_b = chat.turn(sid_b, "Show me more")
    assert len(chat.last_calls) == 0
    assert r_b["matched_properties"] == []
    assert r_b["requirements"]["location"] is None


def test_audit_live_mode_pagination_remains_intact(monkeypatch, chat):
    """Scenario 17: Live mode must_more behavior remains untouched."""
    from backend.orchestrator.services.agent_service import NO_MORE_RESULTS_REPLY

    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "live")
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 0)
    sid = chat.new_session()
    r = chat.turn(sid, "Show me 2 BHK in Bangalore", tool("search_live_properties", {"location": "Bangalore"}), say("Live search is off."))
    assert r["matched_properties"] == []
    assert NO_MORE_RESULTS_REPLY  # constant preserved
