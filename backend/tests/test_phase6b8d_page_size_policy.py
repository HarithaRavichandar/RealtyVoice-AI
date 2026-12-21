"""Phase 6B.8D deterministic page-size policy and tool argument hardening tests."""

from __future__ import annotations

import json
from decimal import Decimal

from fastapi.testclient import TestClient

from backend import config
from backend.main import app
from backend.models import Conversation, Message, Property
from backend.orchestrator.providers.base import MessageRole
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.provider_tools import get_provider_tool_definitions
from backend.orchestrator.services.tool_executor import execute_tool
from backend.tests.test_multi_turn_conversations import chat, say, tool


def _seed_45_properties(session_factory, *, location: str = "Hubli", configuration: str = "3 BHK"):
    with session_factory() as db:
        for i in range(1, 46):
            db.add(
                Property(
                    project_name=f"Policy Residency {i}",
                    location=location,
                    property_type="apartment",
                    configuration=configuration,
                    listing_price=Decimal("5000000") + Decimal(i * 10000),
                    description="Spacious property. " * 25,
                    source_name="kaggle_house_price_india",
                )
            )
        db.commit()


def test_model_facing_schema_hides_offset_limit_and_skip_sync():
    """Model-facing tool schema for search_properties omits offset, limit, and skip_requirement_sync."""
    tools = {t.name: t for t in get_provider_tool_definitions()}
    sp_props = set(tools["search_properties"].parameters.get("properties", {}).keys())
    assert "offset" not in sp_props
    assert "limit" not in sp_props
    assert "skip_requirement_sync" not in sp_props
    assert {"location", "property_type", "configuration", "min_budget", "max_budget", "sort", "exploratory"} <= sp_props

    live_props = set(tools["search_live_properties"].parameters.get("properties", {}).keys())
    assert "offset" not in live_props and "limit" not in live_props and "skip_requirement_sync" not in live_props


def test_normal_and_exploratory_initial_search_default_to_20_and_ignore_adversarial_model_args(monkeypatch, chat):
    """Scenarios 1-5, 9, 10, 14-16, 19: Adversarial limit=5, offset=10, skip_requirement_sync=True are stripped."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_properties(chat.session_factory, location="Hubli", configuration="3 BHK")

    sid = chat.new_session()
    # Save 2 BHK first
    chat.turn(sid, "Save 2 BHK in Hubli", tool("update_customer_requirements", {"location": "Hubli", "configuration": "2 BHK"}), say("Saved."))

    # Adversarial model tries limit=5, offset=10, skip_requirement_sync=True on normal search
    r_norm = chat.turn(
        sid,
        "Show me 3 BHK apartments in Hubli between 50 lakhs and 1.5 crore",
        tool("search_properties", {"location": "Hubli", "configuration": "3 BHK", "min_budget": 5000000, "max_budget": 15000000, "limit": 5, "offset": 10, "skip_requirement_sync": True}),
        say("ok"),
    )
    assert len(r_norm["matched_properties"]) == 20
    # skip_requirement_sync=True was stripped -> requirements updated to 3 BHK
    assert r_norm["requirements"]["configuration"] == "3 BHK"

    # Reset saved back to 2 BHK, then run exploratory 3 BHK search with adversarial limit=5, offset=10
    chat.turn(sid, "Switch saved back to 2 BHK", tool("update_customer_requirements", {"configuration": "2 BHK"}), say("ok"))
    r_exp = chat.turn(
        sid,
        "Just for comparison, temporarily show me 3 BHK apartments in Hubli between 50 lakhs and 1.5 crore, starting with the lowest-priced options. Do not change my saved 2 BHK preferences.",
        tool("search_properties", {"location": "Hubli", "configuration": "3 BHK", "min_budget": 5000000, "max_budget": 15000000, "exploratory": True, "limit": 5, "offset": 10}),
        say("ok"),
    )
    assert len(r_exp["matched_properties"]) == 20
    assert r_exp["requirements"]["configuration"] == "2 BHK"
    assert "Temporary search:" in r_exp["reply"]
    assert "Your saved 2 BHK preferences remain unchanged." in r_exp["reply"]

    # Model-facing TOOL message has <= 5 summaries & <= 3000 chars while app has 20
    tool_msgs = [m for m in chat.last_calls[1]["messages"] if m.role == MessageRole.TOOL]
    assert len(tool_msgs[0].content) <= 3000
    assert len(json.loads(tool_msgs[0].content)["items"]) <= 5

    # Exploratory page 2 -> next 20 records with 0 Groq calls, saved 2 BHK still intact
    r_exp2 = chat.turn(sid, "Next page.")
    assert len(chat.last_calls) == 0
    assert len(r_exp2["matched_properties"]) == 20
    assert r_exp2["requirements"]["configuration"] == "2 BHK"
    assert set(r_exp["next_action"]["property_ids"]).isdisjoint(set(r_exp2["next_action"]["property_ids"]))
    assert "Temporary search:" in r_exp2["reply"]


def test_direct_execute_tool_cannot_bypass_page_size_or_sync_hardening(dbsession):
    """Adversarial direct execute_tool call (allow_internal_pagination=False) strips offset/limit/skip_sync."""
    for i in range(1, 26):
        dbsession.add(
            Property(
                project_name=f"Direct {i}",
                location="Belgaum",
                property_type="apartment",
                configuration="2 BHK",
                listing_price=Decimal("5000000") + Decimal(i * 10000),
                source_name="kaggle_house_price_india",
            )
        )
    conv = Conversation(external_session_id="direct-hardening", channel="web")
    dbsession.add(conv)
    dbsession.flush()

    res = execute_tool(
        dbsession,
        "search_properties",
        {"location": "Belgaum", "configuration": "2 BHK", "limit": 5, "offset": 10, "skip_requirement_sync": True},
        conversation_id=conv.conversation_id,
    )
    assert res["pagination"]["limit"] == 20
    assert res["pagination"]["offset"] == 0
    assert len(res["items"]) == 20
    assert conv.temp_requirements["location"] == "Belgaum"


def test_explicit_customer_result_count_respected_and_unrelated_numbers_ignored(monkeypatch, chat):
    """Scenarios 6, 7, 8: '5 properties' -> 5, 'top 10' -> 10, '2 BHK / 50 lakh / ID 12' -> 20."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_properties(chat.session_factory, location="Udupi", configuration="2 BHK")

    assert agent_service._extract_explicit_result_count("Show me 5 properties.") == 5
    assert agent_service._extract_explicit_result_count("Show me the top 10 matching apartments.") == 10
    assert agent_service._extract_explicit_result_count("2 BHK in Udupi between 50 lakhs and 1.5 crore, ID 12, 1200 sq ft") is None

    sid = chat.new_session()
    r5 = chat.turn(sid, "Show me 5 properties in Udupi", tool("search_properties", {"location": "Udupi"}), say("ok"))
    assert len(r5["matched_properties"]) == 5

    r10 = chat.turn(sid, "Show me the top 10 matching apartments in Udupi", tool("search_properties", {"location": "Udupi"}), say("ok"))
    assert len(r10["matched_properties"]) == 10


def test_legacy_persisted_limit_5_continues_without_gaps_or_duplicates(monkeypatch, chat):
    """Scenario 11: Existing limit=5 pagination state continues at offset=10 with limit=5."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_45_properties(chat.session_factory, location="Mangalore", configuration="3 BHK")
    sid = chat.new_session()

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        db.add(
            Message(
                conversation_id=conv.conversation_id,
                turn_id=1,
                role="tool",
                content="{}",
                tool_name="search_properties",
                tool_call_id="hist-5",
                tool_arguments={"location": "Mangalore", "configuration": "3 BHK", "limit": 5, "offset": 5, "exploratory": True},
                tool_status="success",
                tool_result={
                    "tool": "search_properties",
                    "total": 45,
                    "items": [],
                    "pagination": {
                        "mode": "demo",
                        "effective_criteria": {"location": "Mangalore", "configuration": "3 BHK"},
                        "offset": 5,
                        "limit": 5,
                        "sort": "price_asc",
                        "total": 45,
                        "returned_count": 5,
                        "returned_property_ids": [],
                        "has_more": True,
                        "exploratory": True,
                        "saved_requirements_snapshot": {},
                    },
                },
            )
        )
        db.commit()

    r_next = chat.turn(sid, "Next page.")
    assert len(chat.last_calls) == 0
    assert len(r_next["matched_properties"]) == 5
    # Verify persisted pagination metadata moved cleanly from offset=5 -> offset=10 with limit=5
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        latest_tool = (
            db.query(Message)
            .filter(Message.conversation_id == conv.conversation_id, Message.role == "tool")
            .order_by(Message.message_id.desc())
            .first()
        )
        assert latest_tool.tool_result["pagination"]["offset"] == 10
        assert latest_tool.tool_result["pagination"]["limit"] == 5


def test_public_properties_search_api_still_supports_limit_5():
    """Scenario 17: Public GET /properties/search preserves its own limit=5 contract on an isolated DB."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from backend.database import Base
    from backend.routes.property_search import get_property_search_service
    from backend.services.property_search import PropertySearchService

    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    SessionMaker = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    with SessionMaker() as db:
        seeded = [
            Property(
                project_name=f"Public {i}",
                location="Nashik",
                property_type="apartment",
                configuration="2 BHK",
                listing_price=Decimal("5000000") + Decimal(i * 10000),
                source_name="kaggle_house_price_india",
            )
            for i in range(1, 11)
        ]
        db.add_all(seeded)
        db.commit()
        seeded_ids = {p.property_id for p in seeded}

    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_property_search_service] = (
        lambda: PropertySearchService(session_factory=SessionMaker)
    )
    try:
        client = TestClient(app)
        resp1 = client.get("/properties/search", params={"location": "Nashik", "limit": 5, "offset": 0})
        assert resp1.status_code == 200
        d1 = resp1.json()
        assert d1["total"] == 10
        assert len(d1["items"]) == 5
        assert d1["limit"] == 5
        assert d1["offset"] == 0
        assert all(it["location"] == "Nashik" for it in d1["items"])
        ids1 = {it["property_id"] for it in d1["items"]}
        assert len(ids1) == 5 and ids1 <= seeded_ids

        resp2 = client.get("/properties/search", params={"location": "Nashik", "limit": 5, "offset": 5})
        assert resp2.status_code == 200
        d2 = resp2.json()
        assert d2["total"] == 10
        assert len(d2["items"]) == 5
        assert d2["limit"] == 5
        assert d2["offset"] == 5
        ids2 = {it["property_id"] for it in d2["items"]}
        assert len(ids2) == 5 and ids2 <= seeded_ids
        assert ids1.isdisjoint(ids2)
        assert (ids1 | ids2) == seeded_ids
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()
