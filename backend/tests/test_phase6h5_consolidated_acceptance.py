# -*- coding: utf-8 -*-
"""Phase 6H.5 consolidated demo/live customer journeys, safety gaps & DB migration readiness."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config
from backend.database import Base, get_db
from backend.main import app
from backend.models import (
    CallbackLivePropertyInterest,
    CallbackRequest,
    ConsentRecord,
    Conversation,
    Lead,
    LeadLivePropertyInterest,
    LeadPropertyMatch,
    Message as MessageModel,
    Property,
)
from backend.orchestrator.services import tool_executor
from backend.services.callbacks import cancel_open_callbacks, create_or_reschedule
from backend.services.inventory.search_mode import DEMO
from backend.services.live_interest import link_callback_to_interests, save_live_interests
from backend.services.schema_upgrades import (
    ensure_lead_qualification_columns,
    ensure_live_credit_ledger_table,
    ensure_live_property_interest_tables,
)
from backend.tests.test_multi_turn_conversations import ScriptedProvider, chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_phase6h3c_live_pagination import _multi_listing_handler


def _yield_db(SF):
    db = SF()
    try:
        yield db
    finally:
        db.close()


def test_objective_5_consolidated_demo_customer_journey(monkeypatch, chat):  # noqa: F811
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", DEMO)
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 0)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))

    with chat.session_factory() as db:
        for i in range(1, 25):
            db.add(Property(
                project_name=f"Demo Skyline {i}",
                location="Bengaluru",
                property_type="Apartment",
                configuration="2 BHK" if i <= 22 else "3 BHK",
                price_min=Decimal(str(5200000 + i * 100000)),
                price_max=Decimal(str(5200000 + i * 100000)),
                listing_price=Decimal(str(5200000 + i * 100000)),
                availability_status="available",
                description="Historical sample unit.",
            ))
        db.commit()

    sid = chat.new_session()
    r_greet = chat.turn(sid, "Hello!", say("Hello! How can I help with your property search?"))
    assert r_greet["reply"]

    r_s1 = chat.turn(
        sid,
        "I am looking for a 2 BHK apartment in Bangalore between 50 lakh and 80 lakh.",
        tool("search_properties", {"location": "Bangalore", "property_type": "Apartment", "configuration": "2 BHK", "min_budget": 5000000, "max_budget": 8000000}),
        say("Found demo properties."),
    )
    assert len(r_s1["matched_properties"]) == 20
    assert r_s1["live_listings"] == []
    assert "₹" in r_s1["reply"] or "lakh" in r_s1["reply"].lower()

    # Deterministic demo pagination (next page -> remaining unique IDs)
    r_p2 = chat.turn(sid, "Show me more options.")
    assert len(r_p2["matched_properties"]) >= 2
    ids1 = {p["property_id"] for p in r_s1["matched_properties"]}
    ids2 = {p["property_id"] for p in r_p2["matched_properties"]}
    assert ids1.isdisjoint(ids2)

    pid_a, pid_b = r_s1["matched_properties"][0]["property_id"], r_s1["matched_properties"][1]["property_id"]
    r_det = chat.turn(sid, f"Tell me about property ID {pid_a}.")
    assert str(pid_a) in r_det["reply"]
    r_cmp = chat.turn(sid, f"Compare property ID {pid_a} and property ID {pid_b}.")
    assert str(pid_a) in r_cmp["reply"] and str(pid_b) in r_cmp["reply"]

    # Exploratory 3 BHK preserves permanent 2 BHK
    r_exp = chat.turn(
        sid,
        "Temporarily show me 3 BHK apartments without changing my preferences.",
        tool("search_properties", {"location": "Bangalore", "property_type": "Apartment", "configuration": "3 BHK", "exploratory": True}),
        say("Temporary 3 BHK options."),
    )
    assert r_exp["requirements"]["configuration"] == "2 BHK"

    # Register lead -> LeadPropertyMatch + deterministic score + consent + future callback + withdraw consent
    chat.turn(sid, "My name is Ananya and phone is 9876501234. You may save my contact details.", tool("register_lead", {"customer_name": "Ananya", "phone": "9876501234", "contact_storage_consent": True}), say("Registered."))
    chat.turn(sid, "Yes, you have permission to call me back.", tool("record_consent", {"consent_type": "callback_contact", "granted": True}), say("Consent noted."))
    chat.turn(sid, "Please call me on 2026-12-20 at 11:00.", tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Demo visit"}), say("Callback created."))
    chat.turn(sid, "I withdraw my permission to call me back.", tool("record_consent", {"consent_type": "callback_contact", "granted": False}), say("Consent withdrawn."))

    with chat.session_factory() as db:
        lead = db.query(Lead).one()
        assert db.query(LeadPropertyMatch).filter_by(lead_id=lead.lead_id).count() >= 1
        assert float(lead.qualification_score) > 0
        cb = db.query(CallbackRequest).one()
        assert cb.status == "Cancelled"
        consent = db.query(ConsentRecord).order_by(ConsentRecord.consent_id.desc()).first()
        assert consent.granted is False

    # Cross-session isolation
    sid2 = chat.new_session()
    assert "don't have an active" in chat.turn(sid2, "Show me more options.")["reply"].lower()


def test_objective_6_consolidated_mocked_live_customer_journey(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=3), credits_limit=15)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find a 2 BHK apartment in Whitefield, Bangalore between 50 lakh and 1.5 crore.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "property_type": "apartment", "configuration": "2 BHK", "min_budget": 5000000, "max_budget": 15000000}),
        say("Here are live listings."),
    )
    assert len(r1["live_listings"]) == 5
    p1_calls = len(seen)

    # Cache-first continuation: 0 HTTP calls, 0 credits
    r2 = chat.turn(sid, "Show me more options.")
    assert len(r2["live_listings"]) == 5
    assert len(seen) == p1_calls

    # Details & compare on latest batch
    det = chat.turn(sid, "Tell me more about the first property.")
    assert r2["live_listings"][0]["listing_id"] in det["reply"]
    cmp_r = chat.turn(sid, "Compare the first and second properties.")
    assert r2["live_listings"][0]["listing_id"] in cmp_r["reply"] and r2["live_listings"][1]["listing_id"] in cmp_r["reply"]

    # Select live property -> no lead/consent yet
    chat.turn(sid, "I like the first property.")
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(LeadLivePropertyInterest).count() == 1

    # Register lead -> backfill lead_id, 0 LeadPropertyMatch in live mode
    chat.turn(sid, "My name is Rohan and phone is 9811122233. You may save my contact details.", tool("register_lead", {"customer_name": "Rohan", "phone": "9811122233", "contact_storage_consent": True}), say("Registered."))
    with chat.session_factory() as db:
        lead = db.query(Lead).one()
        assert db.query(LeadPropertyMatch).count() == 0
        assert db.query(LeadLivePropertyInterest).one().lead_id == lead.lead_id

    # Consent -> callback for #1 -> reschedule -> replace with #2 -> cancel preserving consent
    chat.turn(sid, "Please arrange a callback about the first property on 2026-12-20 at 11:00.", tool("record_consent", {"consent_type": "callback_contact", "granted": True}), tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Live #1"}), say("Callback created."))
    chat.turn(sid, "Reschedule to 2026-12-21 at 12:00.", tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-21", "preferred_time": "12:00", "reason": "Live #1"}), say("Rescheduled."))
    chat.turn(sid, "Change the callback to the second property instead on 2026-12-21 at 12:00.", tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-21", "preferred_time": "12:00", "reason": "Live #2"}), say("Replaced."))
    chat.turn(sid, "Cancel my callback.")

    with chat.session_factory() as db:
        cb = db.query(CallbackRequest).one()
        assert cb.status == "Cancelled"
        linked = db.query(LeadLivePropertyInterest).join(CallbackLivePropertyInterest).filter(CallbackLivePropertyInterest.callback_id == cb.callback_id).all()
        assert [l.external_id for l in linked] == [r2["live_listings"][1]["listing_id"]]
        assert db.query(ConsentRecord).order_by(ConsentRecord.consent_id.desc()).first().granted is True
        assert len(seen) == p1_calls  # zero provider calls after initial search


def test_objective_7_budget_no_search_contact_evidence_and_rollbacks(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=1), credits_limit=10)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))

    sid = chat.new_session()
    chat.turn(sid, "Find 2 BHK in Whitefield.", tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}), say("Found."))
    p1 = len(seen)

    # 7A: Budget-only update with explicit no-search does NOT trigger live search and blocks unauthorized consent
    chat.turn(
        sid,
        "Update my maximum budget to 1 crore. Do not search for properties yet.",
        tool("update_customer_requirements", {"max_budget": 10000000}),
        tool("register_lead", {"customer_name": "Kavita", "phone": "9822233344"}),
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        say("Updated max budget without searching."),
    )
    assert len(seen) == p1
    with chat.session_factory() as db:
        assert db.query(ConsentRecord).filter_by(granted=True).count() == 0

    # 7B: Fabricated phone number in create_callback_request is rejected
    chat.turn(sid, "Yes, please save my contact details and call me back.", tool("register_lead", {"customer_name": "Kavita", "phone": "9822233344", "contact_storage_consent": True}), tool("record_consent", {"consent_type": "callback_contact", "granted": True}), say("Sure."))
    chat.turn(
        sid,
        "Call me on 2026-12-20 at 14:00.",
        tool("create_callback_request", {"preferred_contact": "9999911111", "preferred_date": "2026-12-20", "preferred_time": "14:00", "reason": "Fabricated contact"}),
        say("Contact number unverified."),
    )
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).count() == 0

    # 7D: Controlled transaction rollback for deterministic mutations leaves committed state intact
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        lead = db.query(Lead).one()
        cb, _ = create_or_reschedule(db, lead_id=lead.lead_id, conversation_id=conv.conversation_id, preferred_contact="phone", preferred_date=datetime(2026, 12, 20).date(), preferred_time="14:00", reason="Committed")
        i_res = save_live_interests(db, conv, [{"_canonical_source": "apish_99acres", "listing_kind": "property", "external_id": "R-1", "source": "99acres", "title": "Committed"}])
        iid = i_res["interests"][0]["interest_id"]
        link_callback_to_interests(db, cb, [iid])
        db.commit()

        # Rolled-back consent revocation, rescheduling, replacement, and cancellation
        db.add(ConsentRecord(lead_id=lead.lead_id, conversation_id=conv.conversation_id, consent_type="callback_contact", granted=False, source="web", policy_version="1.0"))
        cancel_open_callbacks(db, lead.lead_id)
        db.rollback()

        assert db.query(CallbackRequest).filter_by(callback_id=cb.callback_id).one().status == "Pending"
        assert db.query(ConsentRecord).filter_by(granted=False).count() == 0


def test_objective_8_isolated_db_migration_readiness_and_lifespan(tmp_path, monkeypatch):
    db_file = tmp_path / "isolated_upgrade.db"
    eng = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False}, future=True)

    # Populate pre-6H.4B tables without lead_live_property_interests / callback_live_property_interests
    with eng.begin() as conn:
        for tbl in [t for t in Base.metadata.sorted_tables if t.name not in ("lead_live_property_interests", "callback_live_property_interests")]:
            tbl.create(bind=conn)
        conn.execute(text("INSERT INTO properties (project_name, location, property_type, configuration, listing_price, created_at, updated_at) VALUES ('Hist', 'Whitefield', 'Apartment', '2 BHK', 8500000, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO leads (customer_name, qualification_status, pipeline_status, created_at, updated_at) VALUES ('PreLead', 'Warm', 'New', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO conversations (lead_id, channel, external_session_id, created_at, updated_at) VALUES (1, 'browser_text', 'pre-sess', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO lead_property_matches (lead_id, property_id, match_score, created_at) VALUES (1, 1, 80.0, CURRENT_TIMESTAMP)"))

    ensure_lead_qualification_columns(eng)
    ensure_live_credit_ledger_table(eng)
    created = ensure_live_property_interest_tables(eng)
    assert set(created) == {"lead_live_property_interests", "callback_live_property_interests"}
    assert ensure_live_property_interest_tables(eng) == []

    # Verify lifespan startup against isolated engine & existing rows preserved
    monkeypatch.setattr("backend.database.engine", eng)
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM properties")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM leads")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM conversations")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM lead_property_matches")).scalar() == 1
    assert "lead_live_property_interests" in inspect(eng).get_table_names()
    eng.dispose()
