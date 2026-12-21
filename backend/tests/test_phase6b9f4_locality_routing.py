"""Phase 6B.9F.4.11 tests: Explicit-ID locality routing, negative safeguards, and grounding."""

from __future__ import annotations

from decimal import Decimal
import pytest

from backend import config
from backend.models import Message, Property
from backend.orchestrator.services.property_routing import parse_explicit_property_references
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F401


def _seed_locality_props(session_factory):
    with session_factory() as db:
        p1 = Property(
            property_id=16830,
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5000000"),
            description="2 BHK flat in B Channasandra, Bangalore. Ready to move.",
            source_name="kaggle_house_price_india",
        )
        p2 = Property(
            property_id=17960,
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5100000"),
            description="2 BHK flat in Total Cirrus Minor township, GM Palya, Bangalore. Semi-furnished, ready to move.",
            source_name="kaggle_house_price_india",
        )
        p3 = Property(
            property_id=29999,
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5300000"),
            description="Well-maintained 2 BHK flat with good ventilation.",
            source_name="kaggle_house_price_india",
        )
        db.add_all([p1, p2, p3])
        db.commit()


@pytest.mark.parametrize(
    ("text", "expected_id"),
    [
        ("Which locality is property ID 17960 located in?", 17960),
        ("What is the locality of property ID 17960?", 17960),
        ("What is the location of property ID 17960?", 17960),
        ("Where is property ID 17960 located?", 17960),
        ("Which locality is property ID 16830 located in?", 16830),
        ("Which locality is property ID 17960 in?", 17960),
        ("Tell me the locality of property ID 17960.", 17960),
        ("What area is property ID 17960 located in?", 17960),
        ("Which neighborhood is property ID 17960 in?", 17960),
        ("Which neighbourhood is property ID 17960 in?", 17960),
        ("Which city is property ID 17960 in?", 17960),
    ],
)
def test_positive_locality_questions_route_deterministically(text, expected_id):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "ok"
    assert res.property_ids == [expected_id]


@pytest.mark.parametrize(
    "text",
    [
        "Search for properties in the same locality as property ID 17960.",
        "Find more apartments near property ID 17960.",
        "Show me more properties and tell me the locality of property ID 17960.",
        "Change my preferred locality to Whitefield and tell me about property ID 17960.",
        "Check property ID 17960 on 99acres and verify its locality.",
        "Verify the current exact address of property ID 17960.",
        "Find schools near property ID 17960 using Mappls.",
        "Calculate the rental yield of property ID 17960 in this locality.",
        "Book a visit to property ID 17960.",
        "Compare property ID 17960 with other properties in the same locality.",
    ],
)
def test_negative_mixed_and_unsupported_locality_questions_fallback(text):
    res = parse_explicit_property_references(text)
    assert res.eligible is False


@pytest.mark.parametrize(
    "text",
    [
        "Which locality is property ID 17960abc in?",
        "Which locality is property ID -17960 in?",
        "Which locality is property ID 17960.5 in?",
        "Which locality is property ID 0 in?",
    ],
)
def test_malformed_id_in_locality_question_rejected_without_lookup(text, monkeypatch, chat):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "invalid_id"
    assert res.property_ids == []

    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_locality_props(chat.session_factory)
    sid = chat.new_session()
    r = chat.turn(sid, text)
    assert len(chat.last_calls) == 0
    assert r["matched_properties"] == []


def test_five_diagnostic_locality_queries_fresh_lookup_and_grounding(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_locality_props(chat.session_factory)
    sid = chat.new_session()

    chat.turn(
        sid,
        "Save 2 BHK apartment in Bangalore 50L-80L",
        tool(
            "update_customer_requirements",
            {
                "location": "Bangalore",
                "property_type": "Apartment",
                "configuration": "2 BHK",
                "budget_min": 5000000,
                "budget_max": 8000000,
            },
        ),
        say("Saved."),
    )

    queries = [
        ("Which locality is property ID 17960 located in?", 17960, "GM Palya"),
        ("What is the locality of property ID 17960?", 17960, "GM Palya"),
        ("What is the location of property ID 17960?", 17960, "GM Palya"),
        ("Where is property ID 17960 located?", 17960, "GM Palya"),
        ("Which locality is property ID 16830 located in?", 16830, "B Channasandra"),
    ]
    for prompt, pid, expected_loc in queries:
        r = chat.turn(sid, prompt)
        assert len(chat.last_calls) == 0
        assert r["intent"] == "property_details"
        assert r["live_listings"] == []
        assert [p["property_id"] for p in r["matched_properties"]] == [pid]
        assert r["matched_properties"][0]["price_note"] == "historical"
        assert r["matched_properties"][0]["is_synthetic"] is False
        assert r["next_action"]["action"] == "show_properties"
        assert r["next_action"]["property_ids"] == [pid]
        assert "bangalore" in r["reply"].lower()
        assert expected_loc.lower() in r["reply"].lower()
        assert expected_loc.lower() in r["spoken_reply"].lower()
        assert "not been verified" in r["spoken_reply"].lower()
        assert r["requirements"]["location"] == "Bangalore"
        assert r["requirements"]["configuration"] == "2 BHK"

        with chat.session_factory() as db:
            last_u = (
                db.query(Message)
                .filter(Message.role == "customer")
                .order_by(Message.message_id.desc())
                .first()
            )
            tools = (
                db.query(Message)
                .filter(Message.turn_id == last_u.turn_id, Message.role == "tool")
                .all()
            )
            assert [t.tool_name for t in tools] == ["get_property_details"]
            assert [t.tool_arguments["property_id"] for t in tools] == [pid]


def test_missing_id_and_no_locality_in_description(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_locality_props(chat.session_factory)
    sid = chat.new_session()

    r_missing = chat.turn(sid, "What is the locality of property ID 999999?")
    assert len(chat.last_calls) == 0
    assert r_missing["matched_properties"] == []
    assert r_missing["next_action"]["action"] == "ask_clarification"
    assert "999999" in r_missing["reply"]

    r_noloc = chat.turn(sid, "What is the locality of property ID 29999?")
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r_noloc["matched_properties"]] == [29999]
    assert "bangalore" in r_noloc["reply"].lower()
    assert "gm palya" not in r_noloc["reply"].lower()
    assert "channasandra" not in r_noloc["reply"].lower()
