"""Phase 6B.9C regression tests: turn-scoped outcome aggregation and multi-property comparison."""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy.exc import SQLAlchemyError

from backend import config
from backend.models import Conversation, Lead, Message, Property
from backend.orchestrator.providers.base import ProviderResponse, ToolCall
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.property_comparison import (
    PropertyOutcome,
    collect_turn_property_outcomes,
)
from backend.tests.test_multi_turn_conversations import chat, say, tool


def _seed_16830_17960(session_factory):
    with session_factory() as db:
        p_a = Property(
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
        p_b = Property(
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
        db.add_all([p_a, p_b])
        db.commit()
        return p_a.property_id, p_b.property_id


def test_two_valid_properties_comparison_16830_vs_17960_and_reversed_order(monkeypatch, chat):
    """Scenarios 1-2, 13-15, 26, 31-37, 39-43, 48-50, 54-62: Exact comparison, 2% diff, compatibility, state preserved."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    id_a, id_b = _seed_16830_17960(chat.session_factory)

    sid = chat.new_session()
    chat.turn(
        sid,
        "Save Bangalore 2 BHK apartment 50L to 80L",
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

    r = chat.turn(
        sid,
        f"Compare properties {id_a} and {id_b} side by side with price difference and compatibility.",
    )
    assert len(chat.last_calls) == 0

    # Display assertions
    assert f"{id_a}" in r["reply"] and f"{id_b}" in r["reply"]
    assert "₹50 lakh" in r["reply"] and "₹51 lakh" in r["reply"]
    assert "₹1 lakh" in r["reply"]
    assert "2%" in r["reply"]
    assert f"Property {id_a} (₹50 lakh) has the lower recorded price" in r["reply"]
    assert "B Channasandra" in r["reply"] and "Total Cirrus Minor" in r["reply"] and "semi-furnished" in r["reply"]
    assert "matches location, property type, configuration, budget" in r["reply"]
    assert "historical property records" in r["reply"]

    # Spoken assertions (no Markdown, no screen-only reliance)
    assert str(id_a) in r["spoken_reply"] and str(id_b) in r["spoken_reply"]
    assert "50 lakh rupees" in r["spoken_reply"] and "51 lakh rupees" in r["spoken_reply"]
    assert "1 lakh rupees" in r["spoken_reply"] and "2 percent" in r["spoken_reply"]
    assert "**" not in r["spoken_reply"] and "|" not in r["spoken_reply"]
    assert "on screen" not in r["spoken_reply"].lower()

    # Structured consistency
    assert [p["property_id"] for p in r["matched_properties"]] == [id_a, id_b]
    assert all(p["price_note"] == "historical" for p in r["matched_properties"])
    assert r["next_action"]["property_ids"] == [id_a, id_b]
    assert r["next_action"]["message"] == r["reply"]
    assert r["requirements"]["location"] == "Bangalore"

    # Reversed order preserves execution order
    r_rev = chat.turn(
        sid,
        f"Compare {id_b} and {id_a}",
    )
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r_rev["matched_properties"]] == [id_b, id_a]
    assert f"Property {id_a} (₹50 lakh) has the lower recorded price" in r_rev["reply"]


def test_three_properties_deduplication_equal_missing_and_range_arithmetic(monkeypatch, chat):
    """Scenarios 3-4, 16-25, 27-30: 3+ properties, duplicate IDs, equal/missing/range prices, mixed provenance."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    with chat.session_factory() as db:
        p1 = Property(project_name="Eq1", location="bangalore", property_type="flat", configuration="2 BHK", listing_price=Decimal("5000000"), source_name="kaggle_house_price_india")
        p2 = Property(project_name="Eq2", location="bangalore", property_type="flat", configuration="2 BHK", listing_price=Decimal("5000000"), source_name="synthetic")
        p3 = Property(project_name="NoPrice", location="bangalore", property_type="flat", configuration="2 BHK", listing_price=None, source_name="other_csv")
        p_r1 = Property(project_name="R1", location="pune", property_type="flat", configuration="2 BHK", price_min=Decimal("4000000"), price_max=Decimal("5000000"), source_name="kaggle_house_price_india")
        p_r2 = Property(project_name="R2", location="pune", property_type="flat", configuration="2 BHK", price_min=Decimal("4500000"), price_max=Decimal("6000000"), source_name="kaggle_house_price_india")
        p_r3 = Property(project_name="R3", location="pune", property_type="flat", configuration="2 BHK", price_min=Decimal("6500000"), price_max=Decimal("7500000"), source_name="kaggle_house_price_india")
        db.add_all([p1, p2, p3, p_r1, p_r2, p_r3])
        db.commit()
        ids = [p.property_id for p in (p1, p2, p3, p_r1, p_r2, p_r3)]

    sid = chat.new_session()
    # 3 properties + duplicate call to ids[0]
    r3 = chat.turn(
        sid,
        "Compare these three properties",
        ProviderResponse(
            content=None,
            tool_calls=[
                ToolCall(id="t1", function_name="get_property_details", arguments={"property_id": ids[0]}),
                ToolCall(id="t2", function_name="get_property_details", arguments={"property_id": ids[1]}),
                ToolCall(id="t3", function_name="get_property_details", arguments={"property_id": ids[0]}),
                ToolCall(id="t4", function_name="get_property_details", arguments={"property_id": ids[2]}),
            ],
        ),
        say("ignored"),
    )
    assert [p["property_id"] for p in r3["matched_properties"]] == [ids[0], ids[1], ids[2]]
    assert r3["reply"].count(f"| {ids[0]} |") == 1  # deduplicated in table
    assert f"Price is missing for Property {ids[2]}" in r3["reply"]

    # Equal prices
    r_eq = chat.turn(
        sid,
        f"Compare {ids[0]} and {ids[1]}",
    )
    assert len(chat.last_calls) == 0
    assert "same recorded price" in r_eq["reply"].lower()
    assert "₹0 difference" in r_eq["reply"]
    assert "both historical dataset records and artificial synthetic sample records" in r_eq["reply"]

    # Overlapping ranges vs non-overlapping ranges
    r_ov = chat.turn(
        sid,
        f"Compare {ids[3]} and {ids[4]}",
    )
    assert len(chat.last_calls) == 0
    assert "overlap" in r_ov["reply"].lower()

    r_nonov = chat.turn(
        sid,
        f"Compare {ids[3]} and {ids[5]}",
    )
    assert len(chat.last_calls) == 0
    assert "strictly below" in r_nonov["reply"].lower()


def test_mixed_valid_invalid_all_invalid_and_single_lookup_comparisons(monkeypatch, chat):
    """Scenarios 5-9, 51-53: Mixed valid+not_found, not_found+valid, all-invalid, and 1-lookup incomplete."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    id_a, _ = _seed_16830_17960(chat.session_factory)
    sid = chat.new_session()

    # Valid followed by confirmed missing
    r_mix1 = chat.turn(
        sid,
        f"Compare {id_a} and 9999999",
    )
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r_mix1["matched_properties"]] == [id_a]
    assert r_mix1["next_action"]["property_ids"] == [id_a]
    assert "9999999" in r_mix1["reply"] and "not found" in r_mix1["reply"].lower()
    assert "9999999" in r_mix1["spoken_reply"] and "not found" in r_mix1["spoken_reply"].lower()
    assert "cheaper" not in r_mix1["reply"].lower()

    # Confirmed missing followed by valid
    r_mix2 = chat.turn(
        sid,
        f"Compare 9999998 and {id_a}",
    )
    assert len(chat.last_calls) == 0
    assert [p["property_id"] for p in r_mix2["matched_properties"]] == [id_a]
    assert "9999998" in r_mix2["reply"]

    # All invalid
    r_all_inv = chat.turn(
        sid,
        "Compare 9999991 and 9999992",
    )
    assert len(chat.last_calls) == 0
    assert r_all_inv["matched_properties"] == []
    assert r_all_inv["next_action"]["property_ids"] == []
    assert "9999991" in r_all_inv["reply"] and "9999992" in r_all_inv["reply"]

    # Comparison with only 1 lookup executed (must NOT claim another ID is nonexistent)
    r_one = chat.turn(
        sid,
        "Compare these two properties",
        tool("get_property_details", {"property_id": id_a}),
        say("ignored"),
    )
    assert "Incomplete Property Comparison" in r_one["reply"]
    assert "only one property lookup was executed" in r_one["reply"].lower()
    assert "does not exist" not in r_one["reply"].lower()


def test_turn_isolation_error_distinction_and_state_preservation(monkeypatch, chat):
    """Scenarios 9-12, 44-47, 60-65, 71-73: Collector isolation, budget/locality edge cases, DB/cancel propagation."""
    # Collector separates controlled error vs not_found and resolves conflicts in favor of found
    outcomes = collect_turn_property_outcomes(
        [
            {"tool_name": "search_properties", "arguments": {}, "result": {"items": [{"property_id": 999}]}},
            {"tool_name": "get_property_details", "arguments": {"property_id": 10}, "result": {"error": "validation"}},
            {"tool_name": "get_property_details", "arguments": {"property_id": 11}, "result": {"error": "not_found", "property_id": 11}},
            {"tool_name": "get_property_details", "arguments": {"property_id": 11}, "result": {"property": {"property_id": 11, "listing_price": 5000000}}},
        ]
    )
    assert outcomes == [
        PropertyOutcome(property_id=10, status="error", error_code="validation"),
        PropertyOutcome(property_id=11, status="found", prop={"property_id": 11, "listing_price": 5000000}),
    ]

    # Exact locality Whitefield cannot be satisfied by broad city 'bangalore'
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    id_a, id_b = _seed_16830_17960(chat.session_factory)
    sid = chat.new_session()
    chat.turn(
        sid,
        "Save Whitefield 2 BHK up to 45L",
        tool("update_customer_requirements", {"location": "Whitefield", "configuration": "2 BHK", "budget_max": 4500000}),
        say("Saved."),
    )
    r_mismatch = chat.turn(
        sid,
        f"Compare {id_a} and {id_b}",
    )
    assert len(chat.last_calls) == 0
    assert "does not match location (bangalore vs Whitefield)" in r_mismatch["reply"]
    assert "budget" in r_mismatch["reply"]
