"""Phase 6B.9E targeted integration acceptance tests (read-only verification of production code)."""

from __future__ import annotations

from decimal import Decimal
import pytest

from backend import config
from backend.models import CallbackRequest, ConsentRecord, Conversation, Lead, Message, Property
from backend.orchestrator.schemas import CustomerRequirements
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.property_comparison import (
    PropertyOutcome,
    render_property_comparison,
)
from backend.orchestrator.services.property_routing import parse_explicit_property_references
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F401


def _seed_e3_fixtures(session_factory):
    with session_factory() as db:
        p1 = Property(
            property_id=16830,
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5000000"),
            description="2 BHK flat in B Channasandra, Bangalore. Ready to move. | Near Metro | East facing.",
            source_name="kaggle_house_price_india",
        )
        p2 = Property(
            property_id=17960,
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5100000"),
            description="2 BHK flat in Total Cirrus Minor township, GM Palya, semi-furnished, ready to move.",
            source_name="kaggle_house_price_india",
        )
        p_zero = Property(
            property_id=90001,
            project_name="Zero Price Ref",
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("0"),
            source_name="synthetic",
        )
        db.add_all([p1, p2, p_zero])
        db.commit()


@pytest.mark.parametrize(
    ("text", "expected_ids"),
    [
        ("Compare property 16830 with property 17960.", [16830, 17960]),
        ("  pRoPeRtY   iD  :   16830  ", [16830]),
        ("Compare property IDs 16830 and 16830.", [16830]),
    ],
)
def test_e3a_positive_parsing_variations(text, expected_ids):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "ok"
    assert res.property_ids == expected_ids


@pytest.mark.parametrize(
    ("text", "expected_status"),
    [
        ("Compare property IDs 16830 and 17960.5", "invalid_id"),
        ("Property ID 2147483648", "invalid_id"),
    ],
)
def test_e3a_malformed_ids_rejected(text, expected_status):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == expected_status


def test_e3a_alphanumeric_suffix_defect():
    # Property ID 16830abc must NOT extract 16830 as a valid ID
    res_alpha = parse_explicit_property_references("Property ID 16830abc")
    assert res_alpha.eligible is True and res_alpha.status == "invalid_id"


@pytest.mark.parametrize(
    "text",
    [
        "Property ID 16830abc",
        "Property ID 16830_abc",
        "Property ID 16830abc123",
        "Property ID 16830.5",
        "Property ID -16830",
        "Property ID 0",
        "Property ID 2147483648",
        "Property ID 16830/17960",
        "Property ID 16830-17960",
        "Compare property IDs 16830 and 17960abc",
        "Compare property IDs 16830 and -1",
        "Compare property IDs 16830 and 17960.5",
        "Property ID １６８３０",
    ],
)
def test_e3a_malformed_identifiers_never_extract_valid_prefix(text, monkeypatch, chat):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "invalid_id"
    assert res.property_ids == []

    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_e3_fixtures(chat.session_factory)
    sid = chat.new_session()
    r = chat.turn(sid, text)
    assert len(chat.last_calls) == 0
    assert r["matched_properties"] == []


@pytest.mark.parametrize(
    ("text", "expected_ids"),
    [
        ("Property ID 16830.", [16830]),
        ("Property ID 16830?", [16830]),
        ("Property ID 16830!", [16830]),
        ("Find the recorded price of property ID 16830.", [16830]),
        ("Check property ID 17960.", [17960]),
        ("Show the price difference between property IDs 16830 and 17960.", [16830, 17960]),
    ],
)
def test_e3a_preserves_valid_punctuation_and_supported_verbs(text, expected_ids):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "ok"
    assert res.property_ids == expected_ids


@pytest.mark.parametrize(
    "text",
    [
        "Search in Chennai and check property 9999",
        "Search for apartments in Bangalore and tell me about property 16830.",
        "Find similar properties to property ID 17960.",
        "Show me properties in Chennai and compare property IDs 16830 and 17960.",
        "Look for 3 BHK apartments and show property 16830.",
        "Filter my results to Whitefield and tell me about property 17960.",
        "Show property 16830 and show me more properties.",
        "What rental yield can I expect from property ID 16830?",
        "What is the verified current market price of property ID 16830?",
        "Is property ID 17960 legally approved?",
        "Is property ID 17960 RERA registered?",
        "Does property ID 16830 have a clear legal title?",
        "Calculate the EMI for property ID 16830.",
        "Predict the future appreciation of property ID 17960.",
        "Is property ID 16830 a good investment?",
        "What rental income can property ID 17960 generate?",
        "Find schools near property ID 17960.",
        "How far is property ID 16830 from my office?",
        "Can you negotiate the price of property ID 17960?",
        "Compare the investment returns of property IDs 16830 and 17960.",
        "Tell me the recorded price of property 16830 and calculate its expected rental yield.",
        "Compare property IDs 16830 and 17960 and tell me which has better legal documentation.",
        "Is property ID 17960 furnished and RERA approved?",
        "Tell me about property 16830 and find nearby schools.",
    ],
)
def test_e3b_mixed_and_unsupported_operations_fallback_to_llm(text):
    res = parse_explicit_property_references(text)
    assert res.eligible is False


def test_e3f_structured_table_cells_with_pipes_newlines_and_unicode():
    outcomes = [
        PropertyOutcome(
            property_id=16830,
            status="found",
            prop={
                "property_id": 16830,
                "project_name": "Sunrise | Phase II\nTower <script>alert(1)</script>\x07",
                "location": "Bangalore | Whitefield — Ω",
                "property_type": "flat",
                "configuration": "2 BHK",
                "listing_price": 5000000,
                "availability_status": "Ready\n| Move",
                "source_name": "kaggle_house_price_india",
            },
        ),
        PropertyOutcome(
            property_id=17960,
            status="found",
            prop={
                "property_id": 17960,
                "project_name": "Total | Cirrus",
                "location": "GM Palya | Bangalore",
                "property_type": "flat",
                "configuration": "2 BHK",
                "listing_price": 5100000,
                "source_name": "kaggle_house_price_india",
            },
        ),
    ]
    display, _ = render_property_comparison(
        outcomes,
        reqs=CustomerRequirements(),
        classify_source_type=agent_service._item_source_type,
        classify_aggregate_provenance=agent_service._classify_demo_provenance,
        provenance_disclaimer=agent_service._provenance_disclaimer,
        sanitize_description=agent_service._sanitize_description_text,
        descriptive_label=agent_service._descriptive_demo_label,
        is_explicit_comparison=True,
    )
    table_lines = [ln for ln in display.splitlines() if ln.startswith("|")]
    assert len(table_lines) == 4
    assert all(ln.count("|") == 7 for ln in table_lines)
    assert "Sunrise / Phase II Tower scriptalert(1)/script" in display
    assert "Bangalore / Whitefield — Ω" in display


def test_e3a_numeric_ambiguity_safeguards():
    # Unrelated numbers must never be interpreted as property IDs
    for text in (
        "Compare 2 BHK and 3 BHK apartments.",
        "Find properties between 5000000 and 8000000.",
        "Show properties available before 2027.",
        "My phone number is 9876543210.",
        "Call me at 5 PM.",
    ):
        res = parse_explicit_property_references(text)
        assert res.eligible is False, f"Expected ineligible for {text!r}, got {res}"


@pytest.mark.parametrize(
    "text",
    [
        "Compare properties 16830 and 17960 and update my budget to 60 lakhs.",
        "Tell me about property 16830 and arrange a callback.",
        "Register my interest in property 17960.",
        "Show property 16830 and search for similar live properties.",
        "Compare property 16830 with a current live listing.",
        "Tell me about property 16830 and cancel my callback.",
    ],
)
def test_e3c_mixed_operations_fallback_to_llm(text):
    res = parse_explicit_property_references(text)
    assert res.eligible is False


def test_e3e_zero_denominator_and_nonfinite_price_safety():
    outcomes = [
        PropertyOutcome(
            property_id=90001,
            status="found",
            prop={"property_id": 90001, "location": "bangalore", "listing_price": 0, "source_name": "synthetic"},
        ),
        PropertyOutcome(
            property_id=16830,
            status="found",
            prop={"property_id": 16830, "location": "bangalore", "listing_price": 5000000, "source_name": "kaggle_house_price_india"},
        ),
    ]
    display, spoken = render_property_comparison(
        outcomes,
        reqs=CustomerRequirements(),
        classify_source_type=agent_service._item_source_type,
        classify_aggregate_provenance=agent_service._classify_demo_provenance,
        provenance_disclaimer=agent_service._provenance_disclaimer,
        sanitize_description=agent_service._sanitize_description_text,
        descriptive_label=agent_service._descriptive_demo_label,
        is_explicit_comparison=True,
    )
    assert "₹50 lakh" in display
    assert "ZeroDivisionError" not in display
    assert "%" not in display  # percentage omitted when lower price is 0


def test_e3f_pipe_characters_in_description_do_not_break_comparison_table(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_e3_fixtures(chat.session_factory)
    sid = chat.new_session()

    r = chat.turn(sid, "Compare property IDs 16830 and 17960.")
    assert len(chat.last_calls) == 0
    table_lines = [ln for ln in r["reply"].splitlines() if ln.startswith("|")]
    # Header + separator + 2 property rows = 4 lines; every row has 7 pipes (6 columns)
    assert len(table_lines) == 4
    assert all(ln.count("|") == 7 for ln in table_lines)


def test_e3g_persistence_audit_and_subsequent_pagination_baseline(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_e3_fixtures(chat.session_factory)
    with chat.session_factory() as db:
        # Seed extra properties so pagination has page 1 and page 2
        extras = [
            Property(
                project_name=f"PagProp {i}",
                location="Bangalore",
                property_type="apartment",
                configuration="2 BHK",
                listing_price=Decimal(str(5500000 + i * 10000)),
                source_name="kaggle_house_price_india",
            )
            for i in range(25)
        ]
        db.add_all(extras)
        db.commit()

    sid = chat.new_session()
    # Save requirements + run page 1 search
    chat.turn(
        sid,
        "2 BHK apartment in Bangalore between 50L and 80L",
        tool("update_customer_requirements", {"location": "Bangalore", "property_type": "Apartment", "configuration": "2 BHK", "budget_min": 5000000, "budget_max": 8000000}),
        tool("search_properties", {"location": "Bangalore", "property_type": "Apartment", "configuration": "2 BHK", "min_budget": 5000000, "max_budget": 8000000}),
        say("ignored"),
    )

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        lead = Lead(customer_name="Arjun", phone="+919876543210", qualification_status="Hot", pipeline_status="New", qualification_score=85)
        db.add(lead)
        db.flush()
        conv.lead_id = lead.lead_id
        cb = CallbackRequest(lead_id=lead.lead_id, preferred_contact="+919876543210", preferred_date="2026-12-14", preferred_time="Tomorrow 11 AM", status="Pending")
        consent = ConsentRecord(lead_id=lead.lead_id, consent_type="callback_contact", granted=True, source="web", policy_version="v1")
        db.add_all([cb, consent])
        db.commit()
        cid, lid, cbid = conv.conversation_id, lead.lead_id, cb.callback_id

    # Explicit comparison turn (0 Groq calls)
    r_cmp = chat.turn(sid, "Compare property IDs 16830 and 17960.")
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r_cmp["matched_properties"]] == [16830, 17960]

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.conversation_id == cid).one()
        assert conv.lead_id == lid
        lead_row = db.query(Lead).filter(Lead.lead_id == lid).one()
        assert float(lead_row.qualification_score) == 85
        cb_row = db.query(CallbackRequest).filter(CallbackRequest.callback_id == cbid).one()
        assert cb_row.status == "Pending"
        assert db.query(Lead).count() == 1
        assert db.query(CallbackRequest).count() == 1
        assert db.query(ConsentRecord).count() == 1

        # Audit records for the comparison turn
        cust_msgs = db.query(Message).filter(Message.conversation_id == cid, Message.role == "customer").order_by(Message.message_id.desc()).all()
        last_user = cust_msgs[0]
        turn_msgs = db.query(Message).filter(Message.conversation_id == cid, Message.turn_id == last_user.turn_id).order_by(Message.message_id.asc()).all()
        assert [m.role for m in turn_msgs].count("customer") == 1
        assert [m.role for m in turn_msgs].count("assistant") == 1
        asst_msg = [m for m in turn_msgs if m.role == "assistant"][0]
        assert asst_msg.content == r_cmp["reply"]
        tool_msgs = [m for m in turn_msgs if m.role == "tool"]
        assert [m.tool_name for m in tool_msgs] == ["get_property_details", "get_property_details"]
        assert [m.tool_arguments["property_id"] for m in tool_msgs] == [16830, 17960]
        assert [m.tool_status for m in tool_msgs] == ["success", "success"]

    # Subsequent pagination continuation must still use the prior search baseline (0 Groq calls)
    r_next = chat.turn(sid, "Show me more properties")
    assert len(chat.last_calls) == 0
    assert len(r_next["matched_properties"]) > 0
    assert all(p["property_id"] not in (16830, 17960) or p["listing_price"] for p in r_next["matched_properties"])
