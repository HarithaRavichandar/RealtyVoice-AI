"""Phase 6B.4 offline regression tests: requirement sync, payload compaction, 413/429, fallback, locality."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx
import pytest
from sqlalchemy.exc import SQLAlchemyError

from backend import config
from backend.models import Conversation, Lead, Property
from backend.orchestrator.providers.base import Message, MessageRole, ProviderResponse, ToolCall
from backend.orchestrator.providers.groq_provider import (
    GroqPayloadTooLargeError,
    GroqProvider,
    GroqRateLimitError,
)
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.tool_executor import execute_tool
from backend.services.location_normalizer import suggest_locations
from backend.tests.test_multi_turn_conversations import chat, say, tool


def _seed_whitefield_flats(session_factory, count: int = 20, *, with_names: bool = True, long_desc: bool = False):
    desc = ("Luxury spacious flat near metro and tech park. " * 25) if long_desc else "Nice flat."
    with session_factory() as db:
        for idx in range(1, count + 1):
            db.add(
                Property(
                    project_name=f"Project {idx}" if with_names else None,
                    location="Whitefield",
                    property_type="flat" if idx % 2 == 0 else "apartment",
                    configuration="2 BHK",
                    listing_price=Decimal(str(5000000 + idx * 500000)),
                    description=desc,
                    source_name="kaggle_house_price_india",
                )
            )
        db.commit()


def test_initial_search_synchronizes_and_persists_requirements_across_sessions(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_whitefield_flats(chat.session_factory, count=3)

    sid1 = chat.new_session()
    r1 = chat.turn(
        sid1,
        "2 BHK apartment in Whitefield between 50 lakh and 1.2 crore",
        tool(
            "search_properties",
            {
                "location": "Whitefield",
                "property_type": "apartment",
                "configuration": "2 BHK",
                "min_budget": 5000000,
                "max_budget": 12000000,
            },
        ),
        say("Found matching 2 BHK flats in Whitefield."),
    )
    assert len(chat.last_calls) == 2
    assert r1["requirements"]["location"] == "Whitefield"
    assert r1["requirements"]["property_type"] == "apartment"
    assert r1["requirements"]["configuration"] == "2 BHK"
    assert Decimal(str(r1["requirements"]["budget_min"])) == Decimal("5000000")
    assert Decimal(str(r1["requirements"]["budget_max"])) == Decimal("12000000")

    # Verify DB persistence in a fresh session
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid1).one()
        assert conv.temp_requirements["location"] == "Whitefield"
        assert conv.temp_requirements["configuration"] == "2 BHK"

    # Partial budget modification retains location, type, and configuration; omitted fields don't erase
    r2 = chat.turn(
        sid1,
        "Increase max budget to 1.5 crore",
        tool("search_properties", {"max_budget": 15000000}),
        say("Updated budget to 1.5 crore."),
    )
    assert r2["requirements"]["location"] == "Whitefield"
    assert r2["requirements"]["configuration"] == "2 BHK"
    assert Decimal(str(r2["requirements"]["budget_max"])) == Decimal("15000000")

    # Exploratory search does not overwrite saved requirements
    r3 = chat.turn(
        sid1,
        "Just checking 3 BHK in Indiranagar out of curiosity",
        tool("search_properties", {"location": "Indiranagar", "configuration": "3 BHK", "exploratory": True}),
        say("Checked Indiranagar temporarily."),
    )
    assert r3["requirements"]["location"] == "Whitefield"
    assert r3["requirements"]["configuration"] == "2 BHK"

    # Explicit preference removal clears field
    r4 = chat.turn(
        sid1,
        "Remove budget limit",
        tool("update_customer_requirements", {"budget_max": None}),
        say("Removed max budget."),
    )
    assert r4["requirements"]["budget_max"] is None
    assert r4["requirements"]["location"] == "Whitefield"

    # Second session remains completely isolated
    sid2 = chat.new_session()
    r_other = chat.turn(sid2, "Hello", say("Hi! How can I help?"))
    assert r_other["requirements"]["location"] is None


def test_payload_compaction_preserves_20_app_records_and_achieves_80pct_reduction(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_whitefield_flats(chat.session_factory, count=20, long_desc=True)

    sid = chat.new_session()
    r = chat.turn(
        sid,
        "Show 2 BHK flats in Whitefield",
        tool("search_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
        say("Here are the top 5 of 20 matching properties."),
    )

    # Full 20 records preserved for application response, IDs, and match summaries
    assert len(r["matched_properties"]) == 20
    assert len(r["next_action"]["property_ids"]) == 20
    assert len(r["match_summaries"]) == 20
    assert set(r["next_action"]["property_ids"]) == {p["property_id"] for p in r["matched_properties"]}

    # Model-facing TOOL message is compact (<= 5 items, <= 3000 chars, valid JSON)
    second_call_msgs = chat.last_calls[1]["messages"]
    tool_msgs = [m for m in second_call_msgs if m.role == MessageRole.TOOL]
    assert len(tool_msgs) == 1
    compact_text = tool_msgs[0].content
    compact_obj = json.loads(compact_text)
    assert compact_obj["returned_count"] == 20
    assert compact_obj["summarized_count"] <= 5
    assert len(compact_obj["items"]) <= 5
    assert len(compact_text) <= 3000
    assert "description" not in compact_obj["items"][0]

    # Subsequent turn does NOT re-inject historical tool payloads into provider messages
    chat.turn(sid, "Thanks!", say("You're welcome!"))
    turn2_msgs = chat.last_calls[0]["messages"]
    assert all(m.role != MessageRole.TOOL for m in turn2_msgs)


def test_compact_search_result_80pct_reduction_and_live_provenance():
    full_demo = {
        "tool": "search_properties",
        "total": 20,
        "items": [
            {
                "property_id": i,
                "project_name": f"Long Project Name {i} " + ("X" * 30),
                "location": "Whitefield, Bengaluru",
                "property_type": "flat",
                "configuration": "2 BHK",
                "listing_price": "9500000.00",
                "description": "Very long property description. " * 35,
                "availability_status": None,
                "possession_date": None,
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:00Z",
                "is_synthetic": False,
                "source_name": "kaggle_house_price_india",
                "match": {
                    "matched": [{"filter": "location", "requested": "Whitefield", "actual": "Whitefield"}],
                    "notes": [{"code": "price_unverified", "message": "Dataset price is historical."}],
                },
            }
            for i in range(1, 21)
        ],
    }
    full_chars = len(json.dumps(full_demo))
    assert full_chars > 25000
    compact = agent_service._compact_search_tool_result("search_properties", full_demo)
    compact_chars = len(json.dumps(compact, ensure_ascii=False))
    reduction = (full_chars - compact_chars) / full_chars
    assert reduction >= 0.80
    assert compact_chars <= 3000

    # Live provenance and credits preserved in compact summary
    full_live = {
        "tool": "search_live_properties",
        "inventory": "live",
        "multi_provider": True,
        "total": 10,
        "credits": {"used_this_search": 1, "remaining": 2},
        "items": [
            {
                "listing_id": f"nb-{i}",
                "title": f"2 BHK Flat {i}",
                "source": "NoBroker via API.SH",
                "locality": "Whitefield",
                "city": "Bangalore",
                "price_display": "₹95 lakh",
                "fetched_at": "2026-12-13T10:00:00Z",
                "also_listed_on": ["99acres"],
            }
            for i in range(1, 8)
        ],
    }
    compact_live = agent_service._compact_search_tool_result("search_live_properties", full_live)
    assert compact_live["inventory"] == "live"
    assert compact_live["credits"]["remaining"] == 2
    assert len(compact_live["items"]) == 5
    assert compact_live["items"][0]["source"] == "NoBroker via API.SH"
    assert compact_live["items"][0]["also_listed_on"] == ["99acres"]


def test_tool_ordering_dedup_and_iteration_limit(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_whitefield_flats(chat.session_factory, count=2)

    sid = chat.new_session()
    # Even if LLM emits search_properties BEFORE update_customer_requirements and duplicates search:
    r = chat.turn(
        sid,
        "Save 2 BHK Whitefield and search",
        ProviderResponse(
            content=None,
            tool_calls=[
                ToolCall(id="c1", function_name="search_properties", arguments={"location": "Whitefield", "configuration": "2 BHK"}),
                ToolCall(id="c2", function_name="update_customer_requirements", arguments={"location": "Whitefield", "configuration": "2 BHK"}),
                ToolCall(id="c3", function_name="search_properties", arguments={"location": "Whitefield", "configuration": "2 BHK"}),
            ],
        ),
        say("Saved and searched once."),
    )
    assert r["requirements"]["location"] == "Whitefield"
    assert len(chat.tool_payloads(key="search_properties")) == 1

    # Requirements-only turn does not trigger unwanted search
    sid2 = chat.new_session()
    r2 = chat.turn(
        sid2,
        "Remember my max budget is 1 crore",
        tool("update_customer_requirements", {"budget_max": 10000000}),
        say("Saved your budget of 1 crore."),
    )
    assert r2["matched_properties"] == []


def test_http_413_classification_bounded_retry_and_fallback(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_whitefield_flats(chat.session_factory, count=20, with_names=False)

    # Verify GroqProvider classifies 413 as GroqPayloadTooLargeError
    transport = httpx.MockTransport(
        lambda req: httpx.Response(413, json={"error": {"message": "Request too large"}})
    )
    gp = GroqProvider(api_key="test", client=httpx.AsyncClient(transport=transport))
    with pytest.raises(GroqPayloadTooLargeError) as exc_info:
        asyncio.run(gp.chat_completion([Message(role=MessageRole.USER, content="hi")]))
    assert exc_info.value.status_code == 413

    orig_chat_completion = chat.llm.chat_completion

    async def _raising_chat_completion(*args, **kwargs):
        res = await orig_chat_completion(*args, **kwargs)
        if isinstance(res, BaseException):
            raise res
        return res

    monkeypatch.setattr(chat.llm, "chat_completion", _raising_chat_completion)

    # Seed history so 413 can attempt 1 bounded shrunk retry, then fail into grounded fallback
    sid = chat.new_session()
    chat.turn(sid, "Hi", say("Hello!"))
    r = chat.turn(
        sid,
        "Find 2 BHK in Whitefield",
        tool("search_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
        GroqPayloadTooLargeError("Groq API returned HTTP 413: too large"),
        GroqPayloadTooLargeError("Groq API returned HTTP 413: still too large"),
    )
    # Completed tool was NOT re-executed, and grounded fallback rendered cleanly:
    assert len(r["matched_properties"]) == 20
    assert len(r["next_action"]["property_ids"]) == 20
    assert "This page contains 20 results. Here are 5 options to start with:" in r["reply"]
    assert "₹55 lakh" in r["reply"] or "₹60 lakh" in r["reply"]
    assert "2 BHK" in r["reply"]
    assert "Property (" not in r["reply"]  # descriptive label used instead of generic "Property"
    assert "5000000" not in r["reply"]

    # Initial 413 before any tool -> HTTP 502 (not fabricated)
    sid_init = chat.new_session()
    chat.llm.queue.append(GroqPayloadTooLargeError("too large"))
    r_init = chat.client.post("/api/agent/turn", json={"session_id": sid_init, "message": "Hi"})
    assert r_init.status_code == 502


def test_cancellation_and_db_error_propagate_not_swallowed(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")

    async def _raise_cancel(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(agent_service, "_chat_with_retry", _raise_cancel)
    sid = chat.new_session()
    with pytest.raises(asyncio.CancelledError):
        with chat.session_factory() as db:
            asyncio.run(agent_service.run_agent_loop(db, sid, "Hello", provider=chat.llm))

    async def _raise_db_err(*args, **kwargs):
        raise SQLAlchemyError("db failure")

    monkeypatch.setattr(agent_service, "_chat_with_retry", _raise_db_err)
    with pytest.raises(SQLAlchemyError):
        with chat.session_factory() as db:
            asyncio.run(agent_service.run_agent_loop(db, sid, "Hello", provider=chat.llm))


def test_locality_suggestions_no_redundant_self_suggestion_and_inr_formatting():
    # Exact Whitefield query must NOT suggest "Whitefield" as similar_name
    labels = ["Whitefield, Bengaluru", "Bangalore", "Indiranagar"]
    exact_suggestions = suggest_locations("Whitefield", labels)
    assert all(s["location"].lower() != "whitefield" for s in exact_suggestions)

    # Genuine typo still suggests Whitefield
    typo_suggestions = suggest_locations("Whitefeild", labels)
    assert any(s["location"] == "Whitefield" and s["type"] == "similar_name" for s in typo_suggestions)

    # Indian currency formatting checks (missing/zero never formatted as ₹0)
    assert agent_service._format_inr(5000000) == "₹50 lakh"
    assert agent_service._format_inr(12000000) == "₹1.2 crore"
    assert agent_service._format_inr(15000000) == "₹1.5 crore"
    assert agent_service._format_inr(0) == "Price not stated"
    assert agent_service._format_inr(None) == "Price not stated"
