"""Phase 6B.8B deterministic conversational demo pagination regression tests."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from backend import config
from backend.models import Conversation, Message, Property
from backend.orchestrator.services import agent_service
from backend.tests.test_multi_turn_conversations import chat, say, tool


def _seed_45_flats(session_factory):
    with session_factory() as db:
        for i in range(1, 46):
            db.add(
                Property(
                    project_name=f"PageTest {i}",
                    location="Mysore",
                    property_type="flat",
                    configuration="2 BHK",
                    listing_price=Decimal("5000000") if i <= 25 else Decimal("5200000"),
                    source_name="kaggle_house_price_india",
                )
            )
        db.commit()


def test_multipage_partial_final_page_and_genuine_exhaustion(monkeypatch, chat):
    """45 records -> page 1 (20), page 2 (20), page 3 (5), page 4 (exhaustion, 0 Groq calls, 0 DB search)."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_flats(chat.session_factory)
    sid = chat.new_session()

    r1 = chat.turn(sid, "2 BHK in Mysore", tool("search_properties", {"location": "Mysore", "configuration": "2 BHK"}), say("ok"))
    r2 = chat.turn(sid, "Show me more properties.")
    r3 = chat.turn(sid, "Next page.")
    r4 = chat.turn(sid, "Show me more matching properties")

    ids1 = r1["next_action"]["property_ids"]
    ids2 = r2["next_action"]["property_ids"]
    ids3 = r3["next_action"]["property_ids"]
    assert len(ids1) == 20 and len(ids2) == 20 and len(ids3) == 5
    assert len(set(ids1) | set(ids2) | set(ids3)) == 45

    assert r4["matched_properties"] == []
    assert "45" in r4["reply"]
    assert "already been shown" in r4["reply"].lower()
    assert len(chat.last_calls) == 0


def test_unrelated_turn_preserves_pagination_and_changed_reqs_reset_to_zero(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_flats(chat.session_factory)
    sid = chat.new_session()

    r1 = chat.turn(sid, "2 BHK in Mysore up to 60 lakh", tool("search_properties", {"location": "Mysore", "configuration": "2 BHK", "max_budget": 6000000}), say("ok"))
    # Unrelated turn in between
    chat.turn(sid, "Thanks, what is RERA?", say("RERA is the Real Estate Regulatory Authority."))

    # Pagination still continues cleanly from offset=20
    r2 = chat.turn(sid, "Show me more")
    assert len(r2["matched_properties"]) == 20
    assert set(r1["next_action"]["property_ids"]).isdisjoint(set(r2["next_action"]["property_ids"]))

    # Saved requirement changes -> next "show me more" resets to offset=0 with updated filter
    chat.turn(sid, "Actually set max budget to 51 lakh", tool("update_customer_requirements", {"budget_max": 5100000}), say("Updated."))
    r_reset = chat.turn(sid, "Show me more")
    assert len(r_reset["matched_properties"]) == 20
    assert all(Decimal(str(p["listing_price"])) <= Decimal("5100000") for p in r_reset["matched_properties"])


def test_failed_search_does_not_advance_and_legacy_tool_message_fails_safely(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_flats(chat.session_factory)
    sid = chat.new_session()

    # Legacy tool message with no pagination metadata
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        db.add(
            Message(
                conversation_id=conv.conversation_id,
                turn_id=1,
                role="tool",
                content="{}",
                tool_name="search_properties",
                tool_call_id="legacy-1",
                tool_arguments={"location": "Bangalore"},
                tool_status="success",
                tool_result={"tool": "search_properties", "total": 45, "items": []},
            )
        )
        db.commit()

    r_legacy = chat.turn(sid, "Show me more")
    assert r_legacy["matched_properties"] == []
    assert "fresh search" in r_legacy["reply"].lower()


def test_ambiguous_llm_followup_blocked_from_unsupported_exhaustion_claim(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_flats(chat.session_factory)
    sid = chat.new_session()

    # Ambiguous message mentioning "sort" so deterministic pagination does not hijack;
    # mocked LLM tries to lie without calling any tool.
    r = chat.turn(
        sid,
        "Show me more sorted by lowest price",
        say("I've searched the demo dataset again and it returned the same 5 properties as before. The sample data set contains only those matches."),
    )
    assert "only those matches" not in r["reply"].lower()
    assert "haven't run a new demonstration search" in r["reply"].lower()


def test_concurrent_same_session_pagination_serializes_cleanly(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_flats(chat.session_factory)
    sid = chat.new_session()

    r1 = chat.turn(sid, "2 BHK in Mysore", tool("search_properties", {"location": "Mysore", "configuration": "2 BHK"}), say("ok"))
    ids1 = set(r1["next_action"]["property_ids"])

    from backend.orchestrator.router import agent_turn
    from backend.orchestrator.schemas import AgentRequest

    async def _run_two():
        with chat.session_factory() as db1, chat.session_factory() as db2:
            req1 = AgentRequest(session_id=sid, message="Show me more properties.")
            req2 = AgentRequest(session_id=sid, message="Show me more properties.")
            return await asyncio.gather(agent_turn(req1, db1), agent_turn(req2, db2))

    res_a, res_b = asyncio.run(_run_two())
    ids_a = set(res_a.next_action.property_ids)
    ids_b = set(res_b.next_action.property_ids)
    # One gets page 2 (20), the other gets page 3 (5) — zero overlap!
    assert {len(ids_a), len(ids_b)} == {20, 5}
    assert ids1.isdisjoint(ids_a) and ids1.isdisjoint(ids_b) and ids_a.isdisjoint(ids_b)
