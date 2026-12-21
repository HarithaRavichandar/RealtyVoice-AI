"""Phase 6B.9F.5.6B tests: Negation-aware comparison routing and negative-control safeguards."""

from __future__ import annotations

from decimal import Decimal
import pytest

from backend import config
from backend.models import CallbackRequest, Conversation, Lead, Message, Property
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.property_routing import parse_explicit_property_references
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F401


def _seed_comparison_props(session_factory):
    with session_factory() as db:
        p1 = Property(
            property_id=16830,
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5000000"),
            description=(
                "This exquisite 2 BHK Flat is offered for sale in B Channasandra, Bangalore. "
                "This flat is available as a resale property. This ready to move flat in B Channasandra "
                "comes at an affordable price of INR 50 Lac."
            ),
            source_name="kaggle_house_price_india",
        )
        p2 = Property(
            property_id=17960,
            project_name=None,
            location="bangalore",
            property_type="flat",
            configuration="2 BHK",
            listing_price=Decimal("5100000"),
            description=(
                "This lovely 2 BHK Flat in GM Palya, Bangalore is up for sale. "
                "It is housed in the well-planned Total Cirrus Minor township in an advantageous location. "
                "In GM Palya, this ready to move flat is available at an attractive price of INR 51 Lac. "
                "The apartment is semi-furnished."
            ),
            source_name="kaggle_house_price_india",
        )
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
        db.add_all([p1, p2, *extras])
        db.commit()


A8_ORIGINAL_PROMPT = (
    "Compare property IDs 16830 and 17960 side by side. Compare their recorded prices, "
    "price difference, location, configuration, project name, furnishing, amenities, "
    "possession status and current availability. Tell me which is cheaper and whether "
    "both match my saved requirements. Do not change my preferences or search for new properties."
)


@pytest.mark.parametrize(
    "text",
    [
        "Compare property IDs 16830 and 17960.",
        "Compare property IDs 16830 and 17960 side by side.",
        "Compare property IDs 16830 and 17960. Tell me which is cheaper and whether both match my saved requirements.",
        "Compare property IDs 16830 and 17960. Do not change my preferences.",
        "Compare property IDs 16830 and 17960. Do not search for new properties.",
        "Compare property IDs 16830 and 17960. Do not change my preferences or search for new properties.",
        "Compare property IDs 16830 and 17960. Compare their recorded prices, price difference, location, configuration, project name, furnishing, amenities, possession status and current availability.",
        A8_ORIGINAL_PROMPT,
        "Compare property IDs 16830 and 17960 without changing my saved requirements.",
        "Compare property IDs 16830 and 17960 using only the existing records.",
        "Compare property IDs 16830 and 17960. Keep my existing preferences unchanged.",
        "Compare property IDs 16830 and 17960. No new property search is needed.",
        "Compare property IDs 16830 and 17960 from my previous search results using historical recorded prices.",
    ],
)
def test_positive_a1_to_a12_and_harmless_read_only_comparisons(text):
    res = parse_explicit_property_references(text)
    assert res.eligible is True
    assert res.status == "ok"
    assert res.property_ids == [16830, 17960]


@pytest.mark.parametrize(
    "text",
    [
        "Compare property IDs 16830 and 17960 and search for new properties in Whitefield.",
        "Compare property IDs 16830 and 17960 and change my maximum budget to 90 lakhs.",
        "Compare property IDs 16830 and 17960, then find other properties in the same locality.",
        "Compare property IDs 16830 and 17960 and schedule a callback.",
        "Compare property IDs 16830 and 17960 using verified current market prices.",
        "Compare property IDs 16830 and 17960 with live listings from Square Yards.",
        "Compare property IDs 16830 and 17960. Do not change my budget, but search for new properties in Whitefield.",
        "Compare property IDs 16830 and 17960. Do not search for new properties, but update my maximum budget to 90 lakhs.",
        "Compare property IDs 16830 and 17960. Do not search Whitefield; search Electronic City instead.",
        "Compare property IDs 16830 and 17960. Do not change my location, but change my configuration to 3 BHK.",
        "Compare property IDs 16830 and 17960. Do not schedule a callback, but register me as a lead.",
        "Compare property IDs 16830 and 17960 and verify their current availability.",
        "Compare property IDs 16830 and 17960. Do not search Whitefield, search Electronic City.",
        "Compare property IDs 16830 and 17960. Do not change my budget and find new properties in Whitefield.",
        "Compare property IDs 16830 and 17960. Do not search for new properties, then schedule a callback.",
        "Compare property IDs 16830 and 17960. Do not change my preferences. Search Whitefield instead.",
        "Compare property IDs 16830 and 17960 and update my preferences.",
        "Compare property IDs 16830 and 17960 using verified current market prices and availability.",
    ],
)
def test_negative_n1_to_n12_and_mixed_contrast_safeguards(text):
    res = parse_explicit_property_references(text)
    assert res.eligible is False


def test_e2e_a8_original_prompt_zero_groq_and_state_preservation(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_comparison_props(chat.session_factory)
    sid = chat.new_session()

    # Save requirements + initial search page 1
    chat.turn(
        sid,
        "2 BHK apartment in Bangalore between 50L and 80L",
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
        tool(
            "search_properties",
            {
                "location": "Bangalore",
                "property_type": "Apartment",
                "configuration": "2 BHK",
                "min_budget": 5000000,
                "max_budget": 8000000,
            },
        ),
        say("ignored"),
    )

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        cid = conv.conversation_id
        assert conv.lead_id is None

    r = chat.turn(sid, A8_ORIGINAL_PROMPT)
    assert len(chat.last_calls) == 0
    assert r["session_id"] == sid
    assert r["intent"] == "property_details"
    assert r["live_listings"] == []
    assert [p["property_id"] for p in r["matched_properties"]] == [16830, 17960]
    assert all(p["price_note"] == "historical" and p["is_synthetic"] is False for p in r["matched_properties"])
    assert r["next_action"]["action"] == "show_properties"
    assert r["next_action"]["property_ids"] == [16830, 17960]
    assert "₹1 lakh" in r["reply"] and "2%" in r["reply"]
    assert r["requirements"]["location"] == "Bangalore"
    assert r["requirements"]["property_type"] == "Apartment"
    assert r["requirements"]["configuration"] == "2 BHK"

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.conversation_id == cid).one()
        assert conv.lead_id is None
        assert db.query(Lead).count() == 0
        assert db.query(CallbackRequest).count() == 0

        cust = (
            db.query(Message)
            .filter(Message.conversation_id == cid, Message.role == "customer")
            .order_by(Message.message_id.desc())
            .first()
        )
        turn_msgs = (
            db.query(Message)
            .filter(Message.conversation_id == cid, Message.turn_id == cust.turn_id)
            .order_by(Message.message_id.asc())
            .all()
        )
        tool_msgs = [m for m in turn_msgs if m.role == "tool"]
        assert [m.tool_name for m in tool_msgs] == ["get_property_details", "get_property_details"]
        assert [m.tool_arguments["property_id"] for m in tool_msgs] == [16830, 17960]
        assert all(m.tool_status == "success" for m in tool_msgs)
        asst_msgs = [m for m in turn_msgs if m.role == "assistant"]
        assert len(asst_msgs) == 1 and asst_msgs[0].content == r["reply"]

    # Pagination state remains intact for subsequent continuation
    r_next = chat.turn(sid, "Show me more properties")
    assert len(chat.last_calls) == 0
    assert len(r_next["matched_properties"]) > 0


def test_negative_control_falls_back_to_mocked_llm(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    _seed_comparison_props(chat.session_factory)
    sid = chat.new_session()

    r = chat.turn(
        sid,
        "Compare property IDs 16830 and 17960. Do not search Whitefield; search Electronic City instead.",
        say("Mocked fallback handled mixed Electronic City search."),
    )
    assert len(chat.last_calls) == 1
    assert "Electronic City" in r["reply"]
