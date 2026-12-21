"""Phase 6B.6 offline regression tests: deterministic factual grounding, INR formatting, provenance, spoken text, UTF-8."""

from __future__ import annotations

import json
from decimal import Decimal

from backend import config
from backend.models import Conversation, Property
from backend.orchestrator.providers.base import MessageRole
from backend.orchestrator.services import agent_service
from backend.orchestrator.services.tool_executor import execute_tool
from backend.services.currency import (
    format_budget_range,
    format_budget_range_spoken,
    format_inr,
    format_inr_spoken,
)
from backend.tests.test_multi_turn_conversations import chat, say, tool


def test_currency_formatting_and_spoken_conversions():
    assert format_inr(100000) == "₹1 lakh"
    assert format_inr(500000) == "₹5 lakh"
    assert format_inr(5000000) == "₹50 lakh"
    assert format_inr(10000000) == "₹1 crore"
    assert format_inr(12000000) == "₹1.2 crore"
    assert format_inr(15000000) == "₹1.5 crore"
    assert format_inr(25000000) == "₹2.5 crore"
    assert format_inr(85000) == "₹85,000"
    assert format_inr(Decimal("12500000.00")) == "₹1.25 crore"
    assert format_inr("5000000") == "₹50 lakh"
    assert format_inr(None) == "Price not stated"
    assert format_inr(0) == "Price not stated"
    assert format_inr(-500) == "Price not stated"
    assert format_inr("invalid") == "Price not stated"

    assert format_inr_spoken(5000000) == "50 lakh rupees"
    assert format_inr_spoken(12000000) == "1.2 crore rupees"
    assert "₹" not in format_inr_spoken(5000000)

    assert format_budget_range(5000000, 12000000) == "₹50 lakh to ₹1.2 crore"
    assert format_budget_range(5000000, None) == "above ₹50 lakh"
    assert format_budget_range(None, 12000000) == "up to ₹1.2 crore"
    assert format_budget_range_spoken(5000000, 15000000) == "50 lakh rupees to 1.5 crore rupees"


def test_adversarial_llm_hallucinations_blocked_from_customer_reply(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    with chat.session_factory() as db:
        for idx in range(1, 21):
            db.add(
                Property(
                    project_name=f"Bangalore Flat {idx}",
                    location="Bangalore",
                    property_type="flat",
                    configuration="2 BHK",
                    listing_price=Decimal("5000000"),
                    source_name="kaggle_house_price_india",
                    availability_status=None,
                    possession_date=None,
                )
            )
        db.commit()

    sid = chat.new_session()
    # LLM hallucinates wrong prices (5 lakh), wrong budget (5-12 crore), wrong provenance (synthetic),
    # wrong availability (Ready to Move), wrong ID (999999), and invented project name!
    adversarial_reply = (
        "Here are 3 synthetic demo records at ₹5 lakh each. "
        "Your budget of ₹5 crore to ₹12 crore matches Prestige Fake Project (ID 999999), "
        "which is Ready to Move!"
    )
    r = chat.turn(
        sid,
        "I am looking for a 2 BHK apartment in Bangalore between 50 lakhs and 1.2 crore.",
        tool(
            "search_properties",
            {
                "location": "Bangalore",
                "property_type": "apartment",
                "configuration": "2 BHK",
                "min_budget": 5000000,
                "max_budget": 12000000,
            },
        ),
        say(adversarial_reply),
    )

    reply = r["reply"]
    spoken = r["spoken_reply"]
    assert "₹50 lakh" in reply
    assert "₹50 lakh to ₹1.2 crore" in reply
    assert "historical property records" in reply
    assert "This page contains 20 results. Here are 5 options to start with:" in reply
    assert "availability unverified" in reply
    assert "50 lakh rupees" in spoken
    assert "historical records" in spoken
    assert "₹" not in spoken

    # Adversarial fabrications must NOT reach the customer:
    for forbidden in ("5 lakh", "5 crore", "12 crore", "synthetic", "Ready to Move", "999999", "Prestige Fake Project"):
        assert forbidden.lower() not in reply.lower()
        assert forbidden.lower() not in spoken.lower()

    assert len(r["matched_properties"]) == 20
    assert len(r["next_action"]["property_ids"]) == 20
    assert len(set(r["next_action"]["property_ids"])) == 20


def test_provenance_historical_synthetic_mixed_and_unknown(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    with chat.session_factory() as db:
        db.add(Property(project_name="Hist Home", location="Nagpur", property_type="flat", configuration="2 BHK", listing_price=Decimal("6000000"), source_name="kaggle_house_price_india"))
        db.add(Property(project_name="Synth Home", location="Jaipur", property_type="flat", configuration="2 BHK", listing_price=Decimal("8000000"), source_name="synthetic"))
        db.add(Property(project_name="Unknown Home", location="Surat", property_type="flat", configuration="2 BHK", listing_price=Decimal("7000000"), source_name=None))
        db.commit()

    sid = chat.new_session()
    r_hist = chat.turn(sid, "2 BHK in Nagpur", tool("search_properties", {"location": "Nagpur"}), say("ok"))
    assert "historical property records" in r_hist["reply"]
    assert "synthetic" not in r_hist["reply"].lower()

    r_synth = chat.turn(sid, "2 BHK in Jaipur", tool("search_properties", {"location": "Jaipur"}), say("ok"))
    assert "synthetic sample records" in r_synth["reply"]

    r_unk = chat.turn(sid, "2 BHK in Surat", tool("search_properties", {"location": "Surat"}), say("ok"))
    assert "unverified provenance" in r_unk["reply"]

    # Mixed historical + synthetic in one result
    r_all = chat.turn(sid, "All 2 BHKs", tool("search_properties", {"configuration": "2 BHK"}), say("ok"))
    assert "both historical dataset records and" in r_all["reply"] or "unverified provenance" in r_all["reply"]


def test_details_zero_match_and_distinct_price_spoken_summary(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    with chat.session_factory() as db:
        p1 = Property(project_name="Alpha", location="Kochi", property_type="flat", configuration="2 BHK", listing_price=Decimal("5000000"), source_name="kaggle_house_price_india")
        p2 = Property(project_name="Beta", location="Kochi", property_type="flat", configuration="2 BHK", listing_price=Decimal("9000000"), source_name="kaggle_house_price_india")
        db.add_all([p1, p2])
        db.commit()
        p1_id = p1.property_id

    sid = chat.new_session()
    r_search = chat.turn(sid, "2 BHK in Kochi", tool("search_properties", {"location": "Kochi"}), say("wrong"))
    assert "50 lakh rupees to 90 lakh rupees" in r_search["spoken_reply"]

    r_det = chat.turn(sid, "Details for Alpha", tool("get_property_details", {"property_id": p1_id}), say("wrong ₹5 lakh"))
    assert "₹50 lakh" in r_det["reply"]
    assert "50 lakh rupees" in r_det["spoken_reply"]
    assert "5 lakh" not in r_det["reply"]

    r_zero = chat.turn(sid, "5 BHK in Whitefield", tool("search_properties", {"location": "Whitefield", "configuration": "5 BHK"}), say("ok"))
    assert "could not find matching" in r_zero["reply"]
    assert "demonstration dataset" in r_zero["spoken_reply"]


def test_redundant_update_idempotency_and_initial_db_persistence(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()
    chat.turn(
        sid,
        "2 BHK flat in Bangalore up to 1.2 crore",
        tool("search_properties", {"location": "Bangalore", "property_type": "flat", "configuration": "2 BHK", "max_budget": 12000000}),
        say("ok"),
    )

    # Verify fresh DB connection sees committed initial requirements
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
        assert conv.temp_requirements["location"] == "Bangalore"
        assert conv.temp_requirements["budget_max"] == "12000000"

        # Identical update is idempotent and reports already_synchronized=True
        res = execute_tool(
            db,
            "update_customer_requirements",
            {"location": "Bangalore", "property_type": "flat", "configuration": "2 BHK", "budget_max": 12000000},
            conversation_id=conv.conversation_id,
        )
        assert res.get("already_synchronized") is True

        # Legitimate update succeeds normally
        res2 = execute_tool(
            db,
            "update_customer_requirements",
            {"budget_max": 15000000},
            conversation_id=conv.conversation_id,
        )
        assert res2.get("already_synchronized") is None
        assert res2["requirements"]["budget_max"] == "15000000"


def test_utf8_json_bytes_unicode_and_compact_payload_bounds(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    with chat.session_factory() as db:
        for i in range(1, 21):
            db.add(
                Property(
                    project_name=f"Unicode Residency {i} — Phase",
                    location="Bangalore",
                    property_type="flat",
                    configuration="2 BHK",
                    listing_price=Decimal("5000000"),
                    description="Long description " * 30,
                    source_name="kaggle_house_price_india",
                )
            )
        db.commit()

    sid = chat.new_session()
    chat.llm.queue.extend(
        [
            tool("search_properties", {"location": "Bangalore", "min_budget": 5000000, "max_budget": 12000000}),
            say("ok"),
        ]
    )
    resp = chat.client.post("/api/agent/turn", json={"session_id": sid, "message": "2 BHK in Bangalore 50L to 1.2Cr"})
    assert resp.status_code == 200
    assert "application/json" in resp.headers.get("content-type", "")
    decoded = resp.content.decode("utf-8")
    data = json.loads(decoded)
    assert "₹50 lakh" in data["reply"]
    assert "—" in data["reply"]

    # Verify model-facing TOOL message has authoritative price_inr, price_display, source_type, provenance, and <= 3000 chars
    tool_msgs = [m for m in chat.llm.calls[1]["messages"] if m.role == MessageRole.TOOL]
    assert len(tool_msgs) == 1
    assert len(tool_msgs[0].content) <= 3000
    tool_obj = json.loads(tool_msgs[0].content)
    assert tool_obj["provenance"] == "historical"
    assert tool_obj["items"][0]["price_inr"] == 5000000
    assert tool_obj["items"][0]["price_display"] == "₹50 lakh"
    assert tool_obj["items"][0]["source_type"] == "historical"
