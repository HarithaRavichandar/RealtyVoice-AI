# -*- coding: utf-8 -*-
"""Phase 6H.4B.1 targeted consent, callback association & transaction safety tests."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from sqlalchemy.schema import CreateTable

from backend.database import Base, get_db
from backend.main import app
from backend.models import (
    CallbackLivePropertyInterest,
    CallbackRequest,
    ConsentRecord,
    Conversation,
    Lead,
    LeadLivePropertyInterest,
)
from backend.orchestrator.providers.groq_provider import GroqProviderError
from backend.orchestrator.services import tool_executor
from backend.services.callbacks import update_callback_status
from backend.services.live_interest import link_callback_to_interests, save_live_interests
from backend.services.schema_upgrades import ensure_live_property_interest_tables
from backend.tests.test_multi_turn_conversations import ScriptedProvider, chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_phase6h3c_live_pagination import _start_five_provider_search
from backend.tests.test_unified_five_providers_phase6g1 import _five_provider_handler


def _yield_db(SF):
    db = SF()
    try:
        yield db
    finally:
        db.close()


def test_objective_1_positive_consent_authorization_matrix(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
    sid = chat.new_session()
    _start_five_provider_search(chat, sid)

    # Register lead first so record_consent reaches authorization checks
    chat.turn(
        sid,
        "My name is Priya, you may save my contact details.",
        tool("register_lead", {"customer_name": "Priya", "contact_storage_consent": True}),
        say("Thanks Priya. What is your phone number?"),
    )

    # Cases A, B, D, F, G, J, K, L, M, N: mocked Groq tries unauthorized granted=True
    unauthorized_prompts = [
        ("My phone number is 9876543210.", "callback_contact"),                     # A: phone only
        ("My email is priya@example.com.", "callback_contact"),                     # B: email only
        ("Please note my preferred timeline is 6 months.", "callback_contact"),     # D: requirement update
        ("yes", "callback_contact"),                                                # G: yes after requirement, not consent Q
        ("Please call me back tomorrow at 11:00.", "marketing_communications"),     # J: callback ask != marketing
        ("You can save my contact details.", "callback_contact"),                   # K: storage != callback
        ("Don't contact me.", "callback_contact"),                                  # L: explicit refusal
        ("What does callback consent mean?", "callback_contact"),                   # M: hypothetical/question
        ("Don't call me unless I confirm later.", "callback_contact"),              # N: negated/conditional
    ]
    for msg, ctype in unauthorized_prompts:
        chat.turn(
            sid,
            msg,
            tool("record_consent", {"consent_type": ctype, "granted": True}),
            say("Understood, I need explicit permission first."),
        )
    with chat.session_factory() as db:
        assert db.query(ConsentRecord).filter_by(consent_type="callback_contact", granted=True).count() == 0

    # Case H: Unambiguous assistant callback consent question followed by "yes" -> authorized!
    chat.turn(
        sid,
        "Can we schedule a call?",
        say("Do you give permission for us to call you back?"),
    )
    chat.turn(
        sid,
        "yes",
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        say("Thank you, permission recorded."),
    )
    with chat.session_factory() as db:
        assert db.query(ConsentRecord).filter_by(consent_type="callback_contact", granted=True).count() == 1


def test_objective_2_cross_turn_refusal_and_consent_lifecycle(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))

    # Scenario A: interest + no-contact -> name -> phone -> 0 consents, 0 callbacks
    sid = chat.new_session()
    _start_five_provider_search(chat, sid)
    chat.turn(sid, "I like the first property, but don't contact me yet.")
    chat.turn(sid, "My name is Test Customer, you may save my contact details.", tool("register_lead", {"customer_name": "Test Customer", "contact_storage_consent": True}), say("Noted."))
    chat.turn(
        sid,
        "My phone number is 9123456789.",
        tool("register_lead", {"phone": "9123456789"}),
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Follow up"}),
        say("Saved your contact only; no callback permission granted."),
    )
    with chat.session_factory() as db:
        assert db.query(LeadLivePropertyInterest).filter_by(status="interested").count() == 1
        assert db.query(ConsentRecord).filter_by(consent_type="callback_contact", granted=True).count() == 0
        assert db.query(CallbackRequest).count() == 0

    # Scenario B: later explicit callback request supersedes earlier refusal
    chat.turn(
        sid,
        "Please call me back on 2026-12-20 at 11:00.",
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Changed mind"}),
        say("Callback scheduled."),
    )
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).filter_by(status="Pending").count() == 1

    # Scenario C & D: revoke ("Don't contact me anymore."), verify cancellation, then re-grant
    chat.turn(
        sid,
        "Don't contact me anymore.",
        tool("record_consent", {"consent_type": "callback_contact", "granted": False}),
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-21", "preferred_time": "11:00", "reason": "Retry"}),
        say("Understood, your callback has been cancelled."),
    )
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).filter_by(status="Pending").count() == 0
        assert db.query(CallbackRequest).filter_by(status="Cancelled").count() == 1

    chat.turn(
        sid,
        "Actually please call me back on 2026-12-22 at 12:00.",
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        say("Re-authorized."),
    )
    with chat.session_factory() as db:
        history = [r.granted for r in db.query(ConsentRecord).filter_by(consent_type="callback_contact").order_by(ConsentRecord.consent_id).all()]
        assert history == [True, False, True]

    # Scenario E: marketing refused while callback_contact granted independently
    chat.turn(
        sid,
        "No marketing emails please.",
        tool("record_consent", {"consent_type": "marketing_communications", "granted": False}),
        say("Marketing opted out; callback permission remains active."),
    )
    with chat.session_factory() as db:
        mk = db.query(ConsentRecord).filter_by(consent_type="marketing_communications").order_by(ConsentRecord.consent_id.desc()).first()
        cb = db.query(ConsentRecord).filter_by(consent_type="callback_contact").order_by(ConsentRecord.consent_id.desc()).first()
        assert mk.granted is False and cb.granted is True


def test_objective_3_and_4_pending_lifecycle_and_callback_associations(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))

    sid = chat.new_session()
    r1 = _start_five_provider_search(chat, sid)
    id_a, id_b, id_c = r1["live_listings"][0]["listing_id"], r1["live_listings"][1]["listing_id"], r1["live_listings"][2]["listing_id"]

    # Objective 3C: Select A for callback, then abandon -> later general callback does NOT attach A
    chat.turn(sid, "Please arrange a callback about the first property.", say("Sure, details?"))
    chat.turn(sid, "Never mind the callback.")
    chat.turn(
        sid,
        "Actually arrange a general callback for me, you may save my contact details.",
        tool("register_lead", {"customer_name": "Kiran", "phone": "9888877777", "contact_storage_consent": True}),
        tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "10:00", "reason": "General"}),
        say("General callback recorded."),
    )
    with chat.session_factory() as db:
        assert db.query(CallbackLivePropertyInterest).count() == 0
        cb_gen = db.query(CallbackRequest).one()
        update_callback_status(db, cb_gen.callback_id, "Completed")
        db.commit()

    # Objective 4 Steps 1–7:
    # Step 1: Create open callback for Property A
    chat.turn(
        sid,
        "Please arrange a callback about the first property on 2026-12-21 at 10:00.",
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-21", "preferred_time": "10:00", "reason": "Prop A"}),
        say("Callback for A."),
    )
    # Step 2: Reschedule date/time without changing property -> still A
    chat.turn(
        sid,
        "Reschedule to 2026-12-22 at 11:00.",
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-22", "preferred_time": "11:00", "reason": "Prop A"}),
        say("Rescheduled A."),
    )
    with chat.session_factory() as db:
        cb_open = db.query(CallbackRequest).filter_by(status="Pending").one()
        ext_ids = [i.external_id for i in db.query(LeadLivePropertyInterest).join(CallbackLivePropertyInterest).filter(CallbackLivePropertyInterest.callback_id == cb_open.callback_id).all()]
        assert ext_ids == [id_a]

    # Step 3: Explicitly change callback to Property B instead -> [B]
    chat.turn(
        sid,
        "Change the callback to the second property instead on 2026-12-22 at 11:00.",
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-22", "preferred_time": "11:00", "reason": "Prop B"}),
        say("Updated to B."),
    )
    with chat.session_factory() as db:
        cb_open = db.query(CallbackRequest).filter_by(status="Pending").one()
        ext_ids = [i.external_id for i in db.query(LeadLivePropertyInterest).join(CallbackLivePropertyInterest).filter(CallbackLivePropertyInterest.callback_id == cb_open.callback_id).all()]
        assert ext_ids == [id_b]

    # Step 4 & 5: Add Property C and repeat -> [B, C], no duplicates
    for _ in range(2):
        chat.turn(
            sid,
            "Also add the third property to the callback on 2026-12-22 at 11:00.",
            tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-22", "preferred_time": "11:00", "reason": "Prop B and C"}),
            say("Added C."),
        )
    with chat.session_factory() as db:
        cb_open = db.query(CallbackRequest).filter_by(status="Pending").one()
        cb_open_id = cb_open.callback_id
        ext_ids = sorted(i.external_id for i in db.query(LeadLivePropertyInterest).join(CallbackLivePropertyInterest).filter(CallbackLivePropertyInterest.callback_id == cb_open_id).all())
        assert ext_ids == sorted([id_b, id_c])
        # Step 6: Complete cb_open
        update_callback_status(db, cb_open_id, "Completed")
        db.commit()

    # Step 7: Create later callback for Property A -> new has [A], old still has [B, C]
    chat.turn(
        sid,
        "Please arrange a callback about the first property on 2026-12-25 at 15:00.",
        tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-25", "preferred_time": "15:00", "reason": "New A"}),
        say("New callback for A."),
    )
    with chat.session_factory() as db:
        cb_new = db.query(CallbackRequest).filter_by(status="Pending").one()
        new_ext = [i.external_id for i in db.query(LeadLivePropertyInterest).join(CallbackLivePropertyInterest).filter(CallbackLivePropertyInterest.callback_id == cb_new.callback_id).all()]
        assert new_ext == [id_a]
        old_ext = sorted(i.external_id for i in db.query(LeadLivePropertyInterest).join(CallbackLivePropertyInterest).filter(CallbackLivePropertyInterest.callback_id == cb_open_id).all())
        assert old_ext == sorted([id_b, id_c])


def test_objective_5_timezone_utc_boundary_and_contact_validation(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=10)
    # 2026-12-17 19:00 UTC == 2026-12-18 00:30 IST! So 2026-12-17 is YESTERDAY in IST.
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 19, 0, tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo("Asia/Kolkata")))

    sid = chat.new_session()
    chat.turn(sid, "Hi, you may save my contact details.", tool("register_lead", {"customer_name": "Meera", "phone": "9777766666", "contact_storage_consent": True}), say("Hello Meera."))
    chat.turn(sid, "Yes, call me back.", tool("record_consent", {"consent_type": "callback_contact", "granted": True}), say("Sure."))

    # 2026-12-17 rejected at 00:30 IST on 2026-12-18; 2026-12-18 00:29 rejected; 2026-12-18 09:00 accepted; EST rejected
    for msg, d_str, t_str, c_str in [
        ("Call me on 2026-12-17 at 23:00.", "2026-12-17", "23:00", "phone"),
        ("Call me on 2026-12-18 at 00:29.", "2026-12-18", "00:29", "phone"),
        ("Call me on 2026-12-18 at 10:00 EST.", "2026-12-18", "10:00", "phone"),
        ("Call me on 2026-12-18 at 10:00.", "2026-12-18", "10:00", "none"),
    ]:
        chat.turn(sid, msg, tool("create_callback_request", {"preferred_contact": c_str, "preferred_date": d_str, "preferred_time": t_str, "reason": "Test"}), say("Rejected."))
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).count() == 0

    # Valid future same-day IST slot succeeds, then rescheduling to past leaves it unchanged
    chat.turn(sid, "Call me on 2026-12-18 at 09:00.", tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-18", "preferred_time": "09:00", "reason": "Valid"}), say("Scheduled."))
    chat.turn(sid, "Move to 2026-12-17 at 10:00.", tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-17", "preferred_time": "10:00", "reason": "Past"}), say("Cannot move to past."))
    with chat.session_factory() as db:
        cb = db.query(CallbackRequest).one()
        assert (cb.preferred_date, cb.preferred_time) == ("2026-12-18", "09:00")


def test_objective_6_7_8_rollback_precision_snapshot_and_ownership(monkeypatch):
    # Objective 7: Numeric(14,2) precision, ranges, rental, non-INR, None & historical snapshot preservation
    eng = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)

    @event.listens_for(eng, "connect")
    def _fk(conn, _):
        c = conn.cursor()
        c.execute("PRAGMA foreign_keys=ON")
        c.close()

    Base.metadata.create_all(bind=eng)
    SF = sessionmaker(bind=eng, autoflush=False, autocommit=False, future=True)

    with SF() as db:
        conv = Conversation(channel="browser_text", external_session_id="prec-1")
        db.add(conv)
        db.flush()
        items = [
            {"_canonical_source": "apish_99acres", "listing_kind": "property", "external_id": "P1", "source": "99acres", "title": "Exact1", "price": "9612345", "currency": "INR", "purpose": "sale", "_fetched_at": "2026-12-16T10:00:00Z", "_served_from_cache": True},
            {"_canonical_source": "apish_magicbricks", "listing_kind": "property", "external_id": "P2", "source": "Magicbricks", "title": "Range2", "price": "12345678", "price_max": "15678901.50", "currency": "INR", "purpose": "sale"},
            {"_canonical_source": "apish_nobroker", "listing_kind": "property", "external_id": "P3", "source": "NoBroker", "title": "Rent3", "price": "35000", "currency": "INR", "purpose": "rent"},
            {"_canonical_source": "scrappa_housing", "listing_kind": "property", "external_id": "P4", "source": "Housing.com", "title": "Usd4", "price": "250000.75", "currency": "USD", "purpose": "sale"},
            {"_canonical_source": "scrappa_squareyards", "listing_kind": "property", "external_id": "P5", "source": "Square Yards", "title": "None5"},
        ]
        res = save_live_interests(db, conv, items)
        assert len(res["created"]) == 5
        rows = db.query(LeadLivePropertyInterest).order_by(LeadLivePropertyInterest.interest_id).all()
        assert rows[0].price == Decimal("9612345.00") and rows[0].cached is True
        assert rows[1].price == Decimal("12345678.00") and rows[1].price_max == Decimal("15678901.50")
        assert rows[2].purpose == "rent" and rows[2].price == Decimal("35000.00")
        assert rows[3].currency == "USD" and rows[3].price == Decimal("250000.75")
        assert rows[4].price is None and rows[4].currency is None

        # Objective 8: FK & UniqueConstraint enforcement + PostgreSQL DDL compilation
        with pytest.raises(IntegrityError):
            db.add(LeadLivePropertyInterest(conversation_id=999999, source="x", listing_kind="property", external_id="bad"))
            db.flush()
        db.rollback()

    pg_ddl = str(CreateTable(LeadLivePropertyInterest.__table__).compile(dialect=postgresql.dialect()))
    assert "NUMERIC(14, 2)" in pg_ddl and "uq_conv_live_interest" in pg_ddl

    # Objective 6: Router rollback on GroqProviderError after consent & callback mutations
    class _FailAfterTool(ScriptedProvider):
        async def chat_completion(self, messages, tools=None, **kwargs):
            if any(getattr(m, "role", None) and m.role.value == "tool" for m in messages):
                raise GroqProviderError("boom after mutation")
            return await super().chat_completion(messages, tools=tools, **kwargs)

    fail_prov = _FailAfterTool()
    monkeypatch.setattr("backend.orchestrator.services.agent_service.create_llm_provider", lambda: fail_prov)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
    app.dependency_overrides[get_db] = lambda: (yield from _yield_db(SF))
    try:
        with TestClient(app) as client:
            sid_r = client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]
            fail_prov.queue.extend([
                tool("register_lead", {"customer_name": "Roll", "phone": "9000000002", "contact_storage_consent": True}),
                tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
                tool("create_callback_request", {"preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Test"}),
            ])
            resp = client.post("/api/agent/turn", json={"session_id": sid_r, "message": "Please save my contact details and call me back on 2026-12-20 at 11:00."})
            assert resp.status_code == 502
            with SF() as db:
                assert db.query(Lead).count() == 0
                assert db.query(ConsentRecord).count() == 0
                assert db.query(CallbackRequest).count() == 0
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(eng)
        eng.dispose()
