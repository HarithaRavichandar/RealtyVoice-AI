"""Phase 6B.9D tests: Deterministic explicit property-ID routing and LLM efficiency."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import pytest
from sqlalchemy.exc import SQLAlchemyError

from backend import config
from backend.models import Conversation, Lead, Property
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.property_routing import (
    MAX_EXPLICIT_PROPERTY_IDS,
    parse_explicit_property_references,
)
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F401


def _seed_props(session_factory):
    with session_factory() as db:
        p1 = Property(
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5000000"),
            description="2 BHK flat in B Channasandra, Bangalore.",
            source_name="kaggle_house_price_india",
        )
        p2 = Property(
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5100000"),
            description="2 BHK flat in Total Cirrus Minor, GM Palya, semi-furnished.",
            source_name="kaggle_house_price_india",
        )
        p3 = Property(
            project_name="Prestige Lakeside",
            location="Whitefield",
            property_type="apartment",
            configuration="3 BHK",
            listing_price=Decimal("9500000"),
            description="3 BHK apartment in Whitefield.",
            source_name="kaggle_house_price_india",
        )
        db.add_all([p1, p2, p3])
        db.commit()
        return p1.property_id, p2.property_id, p3.property_id


@pytest.mark.parametrize(
    ("text", "expected_ids"),
    [
        ("Give me full details for property 16830.", [16830]),
        ("Show details for property ID: 17960", [17960]),
        ("Tell me about property #16830", [16830]),
        ("Compare properties 16830 and 17960.", [16830, 17960]),
        ("What are the differences between property IDs 16830 and 17960?", [16830, 17960]),
        ("Which is cheaper, 16830 or 17960?", [16830, 17960]),
        ("Property 17960 versus property 16830", [17960, 16830]),
        ("Compare property IDs 16830, 17960, and 188541.", [16830, 17960, 188541]),
        ("Compare property IDs 1, 2, 3, 4, 5", [1, 2, 3, 4, 5]),
        ("Compare property IDs 17960, 16830, 17960, 188541, 188541", [17960, 16830, 188541]),
    ],
)
def test_parser_positive_explicit_property_ids(text, expected_ids):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "ok"
    assert res.property_ids == expected_ids


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "Show me 2 BHK flats in Whitefield under 80 lakhs",
        "Show me 5 properties in Bangalore",
        "I want a 2026 ready to move apartment around 5 pm",
        "Call me on 9876543210 about 2 BHK flats",
        "Compare these two properties",
        "Tell me about the first property",
        "Compare the previous property and the second one",
        "Tell me about property ID 16830 within my 80 lakh budget.",
        "Property 16830 has 2 bedrooms, right?",
        "Update my budget to 90 lakhs and show property 16830",
        "Schedule a callback for property 16830",
        "Find nearby amenities for property 16830",
        "Get live listings for property 16830 on 99acres",
    ],
)
def test_parser_rejects_ambiguous_numeric_mixed_and_external_requests(text):
    res = parse_explicit_property_references(text)
    assert res.eligible is False


@pytest.mark.parametrize(
    "text",
    [
        "Show details for property 0",
        "Show details for property -5",
        "Show details for property 12.5",
        "Show details for property 999999999999",
        "Compare properties 16830 and 0",
        "Compare properties 16830 and -1",
    ],
)
def test_parser_invalid_id_returns_controlled_clarification(text):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "invalid_id"
    assert res.message


def test_parser_oversized_list_rejected_without_silent_truncation():
    res = parse_explicit_property_references("Compare property IDs 1, 2, 3, 4, 5, 6")
    assert res.eligible is True
    assert res.status == "oversized"
    assert len(res.property_ids) == 6
    assert str(MAX_EXPLICIT_PROPERTY_IDS) in (res.message or "")

    # 6 tokens with duplicate -> 5 distinct -> accepted without truncation
    res_dup = parse_explicit_property_references("Compare property IDs 1, 2, 3, 4, 5, 1")
    assert res_dup.eligible is True
    assert res_dup.status == "ok"
    assert res_dup.property_ids == [1, 2, 3, 4, 5]


def test_deterministic_routing_zero_groq_calls_and_groq_outage_independence(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    id1, id2, id3 = _seed_props(chat.session_factory)
    sid = chat.new_session()

    # Even if LLM provider would raise 429/502, eligible explicit-ID routing must never call it
    def _boom(*args, **kwargs):
        raise AssertionError("LLM provider must not be called for eligible explicit property-ID routing")

    monkeypatch.setattr(agent_service, "_chat_with_retry", _boom)

    # 1 ID details
    r1 = chat.turn(sid, f"Give me full details for property {id1}.")
    assert len(chat.last_calls) == 0
    assert r1["next_action"]["property_ids"] == [id1]
    assert "Historical recorded price: ₹50 lakh" in r1["reply"]

    # 2 ID comparison
    r2 = chat.turn(sid, f"Compare property IDs {id1} and {id2}.")
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r2["matched_properties"]] == [id1, id2]
    assert "Property Comparison" in r2["reply"]
    assert f"Property {id1} (₹50 lakh) has the lower recorded price" in r2["reply"]

    # 3 ID comparison with duplicate in prompt -> deduplicated cleanly
    r3 = chat.turn(sid, f"Compare properties {id3}, {id1}, {id3}, and {id2}.")
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r3["matched_properties"]] == [id3, id1, id2]
    assert r3["reply"].count(f"| {id3} |") == 1

    # Mixed valid + missing
    r_mix = chat.turn(sid, f"Compare {id1} and 9999999.")
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r_mix["matched_properties"]] == [id1]
    assert "9999999" in r_mix["reply"] and "not found" in r_mix["reply"].lower()

    # Single not found
    r_nf = chat.turn(sid, "Show details for property 9999999.")
    assert len(chat.last_calls) == 0
    assert r_nf["matched_properties"] == []
    assert r_nf["next_action"]["action"] == "ask_clarification"
    assert "9999999" in r_nf["reply"]

    # Invalid ID & oversized list -> controlled clarification, 0 Groq calls
    r_inv = chat.turn(sid, "Show details for property -42.")
    assert len(chat.last_calls) == 0
    assert r_inv["next_action"]["action"] in ("ask_clarification", "await_user")

    r_over = chat.turn(sid, "Compare property IDs 10, 11, 12, 13, 14, 15.")
    assert len(chat.last_calls) == 0
    assert r_over["next_action"]["action"] in ("ask_clarification", "await_user")
    assert "5 distinct property IDs" in r_over["reply"]


def test_deterministic_routing_preserves_state_and_persists_tool_audit(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    id1, id2, _ = _seed_props(chat.session_factory)
    sid = chat.new_session()

    chat.turn(
        sid,
        "Save 2 BHK in Bangalore up to 60L",
        tool("update_customer_requirements", {"location": "Bangalore", "configuration": "2 BHK", "budget_max": 6000000}),
        say("Saved."),
    )

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        lead = Lead(
            customer_name="Riya",
            phone="+919876543210",
            qualification_status="Warm",
            pipeline_status="New",
        )
        db.add(lead)
        db.flush()
        conv.lead_id = lead.lead_id
        db.commit()
        lid = lead.lead_id

    r = chat.turn(sid, f"Compare property IDs {id1} and {id2}.")
    assert len(chat.last_calls) == 0
    assert r["requirements"]["location"] == "Bangalore"
    assert r["requirements"]["configuration"] == "2 BHK"
    assert float(r["requirements"]["budget_max"]) == 6000000

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        assert conv.lead_id == lid


def test_deterministic_routing_propagates_db_error_and_cancellation(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()

    async def _raise_db(*args, **kwargs):
        raise SQLAlchemyError("simulated db error")

    monkeypatch.setattr(agent_service, "_execute_registered_tool", _raise_db)
    with pytest.raises(SQLAlchemyError):
        with chat.session_factory() as db:
            asyncio.run(agent_service.run_agent_loop(db, sid, "Show details for property 16830.", provider=chat.llm))

    async def _raise_cancel(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(agent_service, "_execute_registered_tool", _raise_cancel)
    with pytest.raises(asyncio.CancelledError):
        with chat.session_factory() as db:
            asyncio.run(agent_service.run_agent_loop(db, sid, "Show details for property 16830.", provider=chat.llm))


def test_deterministic_demo_routing_does_not_bypass_live_mode(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "live")
    sid = chat.new_session()
    r = chat.turn(sid, "Show details for property 16830.", say("Live mode handled by LLM."))
    assert len(chat.last_calls) == 1
    assert r["reply"] == "Live mode handled by LLM."
