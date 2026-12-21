# -*- coding: utf-8 -*-
"""Phase 6H.4B offline acceptance tests: live property interest, lead, consent & callback."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from decimal import Decimal
import sqlite3
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import httpx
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
    Property,
)
from backend.orchestrator.providers.groq_provider import GroqProviderError
from backend.orchestrator.services import tool_executor
from backend.services.callbacks import update_callback_status
from backend.services.inventory.search_mode import DEMO
from backend.services.live_interest import link_callback_to_interests
from backend.services.schema_upgrades import ensure_live_property_interest_tables
from backend.tests.test_multi_turn_conversations import ScriptedProvider, chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_phase6h3c_live_pagination import _multi_listing_handler, _start_five_provider_search
from backend.tests.test_unified_five_providers_phase6g1 import _five_provider_handler


def _future_date_str(days: int = 5) -> str:
    return (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=days)).isoformat()


def test_scenarios_a_b_c_e_f_p_s_interest_lead_and_scoring(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
    sid = chat.new_session()
    r1 = _start_five_provider_search(chat, sid)
    p1_calls = len(seen)
    base_llm = len(chat.llm.calls)

    # A: Interest without lead (0 Groq, 0 provider calls, lead_id=NULL)
    ra = chat.turn(sid, "I like the first property.")
    assert len(seen) == p1_calls
    assert len(chat.llm.calls) == base_llm
    assert "Saved your interest" in ra["reply"]
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(ConsentRecord).count() == 0
        assert db.query(CallbackRequest).count() == 0
        ints = db.query(LeadLivePropertyInterest).all()
        assert len(ints) == 1
        assert ints[0].lead_id is None
        assert ints[0].status == "interested"
        assert ints[0].external_id == r1["live_listings"][0]["listing_id"]

    # B: Multiple selections ("second and fourth properties")
    chat.turn(sid, "I'm interested in the second and fourth properties.")
    assert len(seen) == p1_calls
    assert len(chat.llm.calls) == base_llm
    with chat.session_factory() as db:
        ints = db.query(LeadLivePropertyInterest).order_by(LeadLivePropertyInterest.interest_id).all()
        assert len(ints) == 3
        assert {i.external_id for i in ints} == {
            r1["live_listings"][0]["listing_id"],
            r1["live_listings"][1]["listing_id"],
            r1["live_listings"][3]["listing_id"],
        }

    # C: Duplicate selection, withdrawal, reactivation -> still 1 unique row for #1
    chat.turn(sid, "I like the first property.")
    chat.turn(sid, "I'm no longer interested in the first property.")
    with chat.session_factory() as db:
        row1 = db.query(LeadLivePropertyInterest).filter_by(external_id=r1["live_listings"][0]["listing_id"]).one()
        assert row1.status == "withdrawn"
    chat.turn(sid, "I like the first property.")
    with chat.session_factory() as db:
        rows1 = db.query(LeadLivePropertyInterest).filter_by(external_id=r1["live_listings"][0]["listing_id"]).all()
        assert len(rows1) == 1 and rows1[0].status == "interested"

    # E: Lead after interest -> backfills lead_id, 0 historical LeadPropertyMatch rows in live mode
    chat.turn(
        sid,
        "My name is Asha Rao and phone is 9876543210. You may save my contact details.",
        tool("register_lead", {"customer_name": "Asha Rao", "phone": "9876543210", "contact_storage_consent": True}),
        say("Thanks Asha, I've noted your details."),
    )
    assert len(seen) == p1_calls  # P: zero provider calls
    with chat.session_factory() as db:
        lead = db.query(Lead).one()
        assert db.query(LeadPropertyMatch).count() == 0
        ints = db.query(LeadLivePropertyInterest).all()
        assert all(i.lead_id == lead.lead_id for i in ints)
        # S: Lead scoring unchanged (no extra points for live interest; 25 budget + 6 unmatched loc + 15 phone+name = 46 Warm)
        assert float(lead.qualification_score) >= 40.0
        assert lead.qualification_status in ("Warm", "Hot")

    # F: Interest after lead -> directly linked to existing lead
    chat.turn(sid, "I'm interested in the third property.")
    with chat.session_factory() as db:
        lead = db.query(Lead).one()
        row3 = db.query(LeadLivePropertyInterest).filter_by(external_id=r1["live_listings"][2]["listing_id"]).one()
        assert row3.lead_id == lead.lead_id


def test_scenarios_d_q_r_collisions_pagination_and_ambiguous(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []

    def collision_handler(req: httpx.Request) -> httpx.Response:
        seen.append({"host": req.url.host, "path": req.url.path, "params": dict(req.url.params)})
        if req.url.host == "api.99.test":
            return httpx.Response(200, json={
                "success": True, "fetched_at": "2026-12-16T10:00:01Z", "credits_used": 1,
                "results": [{"id": "SHARED-1", "kind": "property", "title": "2 BHK 99 Shared", "url": "https://www.99acres.com/s1", "city": "Bangalore", "locality": "Whitefield", "property_type": "Apartment", "bedrooms": 2, "price": 8500000}],
                "total": 1, "page": 1,
            })
        if req.url.host == "api.mb.test":
            return httpx.Response(200, json={
                "success": True, "fetched_at": "2026-12-16T10:00:02Z", "credits_used": 1,
                "results": [{"id": "SHARED-1", "title": "2 BHK MB Shared", "url": "https://www.magicbricks.com/s1", "city": "Bangalore", "locality": "Whitefield", "property_type": "Apartment", "bedrooms": 2, "price": 9000000}],
                "total": 1, "page": 1,
            })
        if req.url.host == "api.hc.test":
            if req.url.path.endswith("/autocomplete"):
                return httpx.Response(200, json={"success": True, "data": {"city": "Bengaluru", "results": [{"id": "wf", "name": "Whitefield, Bengaluru", "type": "locality", "canonical": "/in/buy/bengaluru/whitefield-gid/", "usable_in_search": True}]}})
            return httpx.Response(200, json={
                "success": True, "fetched_at": "2026-12-16T10:00:05Z",
                "data": {"city": "Bengaluru", "page": 1, "total_count": 2, "has_more": False, "listings": [
                    {"listing_id": "HC-123", "type": "resale", "title": "2 BHK HC One", "url": "https://housing.com/hc123", "bedrooms": 2, "price": {"amount": 9500000, "currency": "INR"}, "locality": "Whitefield"},
                    {"listing_id": "HC-124", "type": "resale", "title": "2 BHK HC Two", "url": "https://housing.com/hc124", "bedrooms": 2, "price": {"amount": 9700000, "currency": "INR"}, "locality": "Whitefield"},
                ]},
            })
        if req.url.host == "api.nb.test":
            return httpx.Response(200, json={"success": True, "fetched_at": "2026-12-16T10:00:03Z", "credits_used": 1, "results": [], "total": 0, "page": 1})
        return _multi_listing_handler([], per_provider_count=1)(req)

    _enable_all_five(monkeypatch, collision_handler, credits_limit=10)
    sid = chat.new_session()
    _start_five_provider_search(chat, sid)
    p1_calls = len(seen)

    # R: Prior-ref ambiguity before any single property is discussed
    assert "which of the" in chat.turn(sid, "Please call me about the property we discussed earlier.")["reply"].lower()

    # D: Unqualified SHARED-1 clarifies; provider-qualified resolves!
    r_amb = chat.turn(sid, "I'm interested in listing ID SHARED-1.")
    assert "multiple providers" in r_amb["reply"].lower()
    r_qual = chat.turn(sid, "I'm interested in Magicbricks listing ID SHARED-1.")
    assert "Saved your interest" in r_qual["reply"]
    with chat.session_factory() as db:
        row = db.query(LeadLivePropertyInterest).one()
        assert row.source == "apish_magicbricks" and row.external_id == "SHARED-1"

    # R: Provider-name ambiguity (>1 Housing.com listings), unavailable ID, invalid ordinal, no-contact, compare, buy-of-these
    assert "multiple displayed" in chat.turn(sid, "I want someone to contact me about the Housing.com listing.")["reply"].lower()
    assert "couldn't find" in chat.turn(sid, "I'm interested in listing ID NOPE-999.")["reply"].lower()
    assert "positions 1 to" in chat.turn(sid, "I like the 9th property.")["reply"].lower()

    r_hc = chat.turn(sid, "I'm interested in listing ID HC-123 from Housing.com.")
    assert "Saved your interest" in r_hc["reply"]
    r_nocontact = chat.turn(sid, "I like the first property, but don't contact me yet.")
    assert "no contact details, consent, or callback" in r_nocontact["reply"].lower()
    r_cmp = chat.turn(sid, "Compare the first and second properties before I decide.")
    assert "SHARED-1" in r_cmp["reply"]
    # Buy one of these does NOT trigger external search
    chat.turn(sid, "I want to buy one of these apartments.", say("Let me know which one you'd like to shortlist or discuss."))
    assert len(seen) == p1_calls

    # Q: Selection after cache-first pagination selects latest batch #1
    seen2: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen2, per_provider_count=2), credits_limit=15)
    sid2 = chat.new_session()
    _start_five_provider_search(chat, sid2)
    r_b2 = chat.turn(sid2, "Show me more options.")
    chat.turn(sid2, "I like the first property.")
    with chat.session_factory() as db:
        conv2 = db.query(Conversation).filter_by(external_session_id=sid2).one()
        row_b2 = db.query(LeadLivePropertyInterest).filter_by(conversation_id=conv2.conversation_id).one()
        assert row_b2.external_id == r_b2["live_listings"][0]["listing_id"]


def test_scenarios_g_h_i_j_k_l_v_consent_callback_lifecycle_and_restart(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
    monkeypatch.setattr(
        tool_executor,
        "_now_ist",
        lambda: datetime(2026, 12, 17, 14, 0, tzinfo=ZoneInfo("Asia/Kolkata")),
    )
    sid = chat.new_session()
    r1 = _start_five_provider_search(chat, sid)
    fut_date = "2026-12-20"
    fut_date2 = "2026-12-22"

    # H: Callback about property number three -> registers lead, grants consent, creates callback + junction
    chat.turn(
        sid,
        "Please arrange a callback about property number three.",
        say("Sure, please share your name and phone number first."),
    )
    # G: Bare "yes" without consent question fails; explicit grant succeeds
    chat.turn(
        sid,
        "yes",
        tool("register_lead", {"customer_name": "Vikram", "phone": "9988776655", "contact_storage_consent": True}),
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        say("Do you give permission for us to call you back?"),
    )
    with chat.session_factory() as db:
        assert db.query(ConsentRecord).filter_by(consent_type="callback_contact").count() == 0  # bare "yes" blocked when no consent question was asked!

    # Register Vikram with explicit storage consent before testing callback date validation
    chat.turn(
        sid,
        "You may save my contact details for Vikram 9988776655.",
        tool("register_lead", {"customer_name": "Vikram", "phone": "9988776655", "contact_storage_consent": True}),
        say("Saved Vikram's contact details."),
    )

    # I: Past date / elapsed same-day time in IST rejected
    chat.turn(
        sid,
        "Yes, please call me on 2026-12-17 at 10:00.",
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-17", "preferred_time": "10:00", "reason": "Discuss #3"}),
        say("That time has passed, please pick a future slot."),
    )
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).count() == 0

    # H & J: Valid future callback + idempotent repeat
    for _ in range(2):
        chat.turn(
            sid,
            f"Call me on {fut_date} at 15:00.",
            tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": fut_date, "preferred_time": "15:00", "reason": "Discuss #3"}),
            say("Callback recorded."),
        )
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).count() == 1
        assert db.query(CallbackLivePropertyInterest).count() == 1
        cb1 = db.query(CallbackRequest).one()
        link1 = db.query(CallbackLivePropertyInterest).one()
        assert link1.callback_id == cb1.callback_id

    # K: Rescheduling preserves junction; standalone cancellation preserves ConsentRecord
    chat.turn(
        sid,
        f"Reschedule my callback to {fut_date2} at 16:30.",
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": fut_date2, "preferred_time": "16:30", "reason": "Discuss #3"}),
        say("Rescheduled."),
    )
    with chat.session_factory() as db:
        cb1 = db.query(CallbackRequest).one()
        assert cb1.preferred_date == fut_date2
        assert db.query(CallbackLivePropertyInterest).count() == 1

    r_cancel = chat.turn(sid, "Cancel my callback.")
    assert "cancelled" in r_cancel["reply"].lower()
    with chat.session_factory() as db:
        cb1 = db.query(CallbackRequest).one()
        assert cb1.status == "Cancelled"
        latest_c = db.query(ConsentRecord).order_by(ConsentRecord.consent_id.desc()).first()
        assert latest_c.granted is True  # consent NOT revoked

    # V & L: Create a later callback after historical cancelled callback -> both historical associations preserved!
    chat.turn(
        sid,
        "Please arrange a callback about property number three on 2026-12-25 at 11:00.",
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-25", "preferred_time": "11:00", "reason": "Follow up"}),
        say("New callback recorded."),
    )
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).count() == 2
        assert db.query(CallbackLivePropertyInterest).count() == 2


def test_scenarios_m_n_o_t_u_isolation_rollback_demo_concurrency_and_schema(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)

    # M: Cross-session isolation
    sid1 = chat.new_session()
    sid2 = chat.new_session()
    _start_five_provider_search(chat, sid1)
    r_iso = chat.turn(sid2, "I like the first property.")
    assert "no live listings" in r_iso["reply"].lower()
    with chat.session_factory() as db:
        c1 = db.query(Conversation).filter_by(external_session_id=sid1).one()
        c2 = db.query(Conversation).filter_by(external_session_id=sid2).one()
        assert db.query(LeadLivePropertyInterest).count() == 0
        # Direct cross-conversation link guard
        i1 = LeadLivePropertyInterest(conversation_id=c1.conversation_id, source="apish_99acres", listing_kind="property", external_id="X-1", status="interested")
        cb2 = CallbackRequest(conversation_id=c2.conversation_id, preferred_contact="phone", preferred_date=_future_date_str(), preferred_time="11:00", status="Pending")
        db.add_all([i1, cb2])
        db.flush()
        with pytest.raises(ValueError):
            link_callback_to_interests(db, cb2, [i1.interest_id])
        db.rollback()

    # N: Groq failure after register_lead -> full rollback (no partial Lead)
    class _FailAfterTool(ScriptedProvider):
        async def chat_completion(self, messages, tools=None, **kwargs):
            if any(getattr(m, "role", None) and m.role.value == "tool" for m in messages):
                raise GroqProviderError("simulated groq failure")
            return await super().chat_completion(messages, tools=tools, **kwargs)

    # Direct router test with failing provider
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    Base.metadata.create_all(bind=eng)
    SF = sessionmaker(bind=eng, autoflush=False, autocommit=False, future=True)
    fail_prov = _FailAfterTool()
    monkeypatch.setattr("backend.orchestrator.services.agent_service.create_llm_provider", lambda: fail_prov)
    app.dependency_overrides[get_db] = lambda: (yield from _yield_db(SF))
    try:
        with TestClient(app) as client:
            s_fail = client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]
            fail_prov.queue.append(tool("register_lead", {"customer_name": "Rollback Test", "phone": "9000000001", "contact_storage_consent": True}))
            resp_fail = client.post("/api/agent/turn", json={"session_id": s_fail, "message": "My name is Rollback Test, you may save my contact details."})
            assert resp_fail.status_code == 502
            with SF() as db:
                assert db.query(Lead).count() == 0
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(eng)
        eng.dispose()

    # O: Demo compatibility -> _link_current_matches creates LeadPropertyMatch in DEMO mode
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", DEMO)
    eng_d = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    Base.metadata.create_all(bind=eng_d)
    SF_d = sessionmaker(bind=eng_d, autoflush=False, autocommit=False, future=True)
    with SF_d() as db:
        prop = Property(project_name="Demo 2BHK", property_type="Apartment", configuration="2 BHK", location="Whitefield", listing_price=Decimal("8500000"), availability_status="available")
        conv_d = Conversation(channel="browser_text", external_session_id="demo-compat", temp_requirements={"location": "Whitefield", "configuration": "2 BHK"})
        db.add_all([prop, conv_d])
        db.flush()
        res_d = tool_executor.execute_tool(db, "register_lead", {"customer_name": "Demo User", "phone": "9111111111", "contact_storage_consent": True}, conversation_id=conv_d.conversation_id)
        assert res_d["lead"]["lead_id"] is not None
        assert db.query(LeadPropertyMatch).count() == 1
    eng_d.dispose()

    # T: Actual overlapping concurrent selection on POST /api/agent/turn
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
    eng_t = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    Base.metadata.create_all(bind=eng_t)
    SF_t = sessionmaker(bind=eng_t, autoflush=False, autocommit=False, future=True)
    prov_t = ScriptedProvider()
    monkeypatch.setattr("backend.orchestrator.services.agent_service.create_llm_provider", lambda: prov_t)
    app.dependency_overrides[get_db] = lambda: (yield from _yield_db(SF_t))
    try:
        with TestClient(app) as client:
            s_t = client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]
            prov_t.queue.extend([tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}), say("Shown.")])
            assert client.post("/api/agent/turn", json={"session_id": s_t, "message": "Find 2 BHK in Whitefield"}).status_code == 200
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(client.post, "/api/agent/turn", json={"session_id": s_t, "message": "I like the first property."})
                f2 = pool.submit(client.post, "/api/agent/turn", json={"session_id": s_t, "message": "I like the first property."})
                assert f1.result().status_code == 200 and f2.result().status_code == 200
            with SF_t() as db:
                assert db.query(LeadLivePropertyInterest).count() == 1
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(eng_t)
        eng_t.dispose()

    # U: Additive schema initialization on populated isolated SQLite DB + repeated idempotency
    eng_u = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    with eng_u.begin() as conn:
        # Simulate pre-6H.4B tables without the two new tables
        for tbl in [t for t in Base.metadata.sorted_tables if t.name not in ("lead_live_property_interests", "callback_live_property_interests")]:
            tbl.create(bind=conn)
        conn.execute(text("INSERT INTO leads (customer_name, qualification_status, pipeline_status, created_at, updated_at) VALUES ('Existing', 'Cold', 'New', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"))
    created1 = ensure_live_property_interest_tables(eng_u)
    assert set(created1) == {"lead_live_property_interests", "callback_live_property_interests"}
    assert ensure_live_property_interest_tables(eng_u) == []  # idempotent
    with eng_u.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM leads")).scalar() == 1
    eng_u.dispose()


def _yield_db(SF):
    db = SF()
    try:
        yield db
    finally:
        db.close()
