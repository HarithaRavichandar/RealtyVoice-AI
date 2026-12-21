# -*- coding: utf-8 -*-
"""Phase 7G.4E backend regression tests: callback messaging, error mapping, IST formatting, open_callback_ids."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from backend import config
from backend.models import CallbackRequest, ConsentRecord, Conversation, Message
from backend.orchestrator.services import tool_executor
from backend.services.conversion_state import _format_ist_slot
from backend.tests.test_multi_turn_conversations import chat


def _post(chat, sid: str, payload: dict):
    return chat.client.post(f"/api/conversations/{sid}/actions", json=payload)


def _setup_lead(chat, *, grant_callback: bool = False) -> str:
    sid = chat.new_session()
    r = _post(
        chat,
        sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Asha",
            "email": "asha@example.com",
            "contact_preference": "email",
            "contact_storage_consent": True,
        },
    )
    assert r.status_code == 200
    if grant_callback:
        g = _post(chat, sid, {"action": "grant_consent", "consent_type": "callback_contact"})
        assert g.status_code == 200
    return sid


def test_ist_slot_formatting_am_pm_and_noon_midnight_boundaries():
    """Covers AD."""
    assert _format_ist_slot("2026-12-23", "14:30") == "23 December 2026 at 2:30 PM IST"
    assert _format_ist_slot("2026-12-23", "12:00") == "23 December 2026 at 12:00 PM IST"
    assert _format_ist_slot("2026-12-23", "00:15") == "23 December 2026 at 12:15 AM IST"
    assert _format_ist_slot("2026-12-23", "23:59") == "23 December 2026 at 11:59 PM IST"
    assert _format_ist_slot("2026-12-23", "09:05") == "23 December 2026 at 9:05 AM IST"


def test_callback_consent_required_friendly_error_and_ist_validation(monkeypatch, chat):
    """Covers B, C, E, AI."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
    sid = _setup_lead(chat, grant_callback=False)

    # Direct API submission without callback_contact consent returns friendly 409 (not raw identifier)
    r_no = _post(
        chat,
        sid,
        {
            "action": "request_callback",
            "preferred_contact": "email",
            "preferred_date": "2026-12-23",
            "preferred_time": "14:30",
            "reason": "Visit",
            "association_mode": "general",
        },
    )
    assert r_no.status_code == 409
    assert r_no.json()["detail"] == "Please grant Callback Contact permission before submitting a callback request."

    # Grant consent, then verify IST past-slot validation remains human-readable
    assert _post(chat, sid, {"action": "grant_consent", "consent_type": "callback_contact"}).status_code == 200
    r_past = _post(
        chat,
        sid,
        {
            "action": "request_callback",
            "preferred_contact": "email",
            "preferred_date": "2026-12-20",
            "preferred_time": "09:00",
            "reason": "Too early",
            "association_mode": "general",
        },
    )
    assert r_past.status_code == 422
    assert "IST" in r_past.json()["detail"]
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).count() == 0


def test_duplicate_reschedule_cancel_open_callback_ids_and_audit_consistency(monkeypatch, chat):
    """Covers N, O, P, T, AE, AI, AK."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 20, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))
    sid = _setup_lead(chat, grant_callback=True)

    # 1. Creation -> open_callback populated, open_callback_ids=[]
    r_create = _post(
        chat,
        sid,
        {
            "action": "request_callback",
            "preferred_contact": "email",
            "preferred_date": "2026-12-23",
            "preferred_time": "14:30",
            "reason": "Discuss shortlist",
            "association_mode": "general",
        },
    )
    assert r_create.status_code == 200
    b_create = r_create.json()
    cb_id = b_create["conversion_state"]["open_callback"]["callback_id"]
    assert b_create["open_callback_ids"] == []
    assert "23 December 2026 at 2:30 PM IST" in b_create["message"]
    assert "not an externally confirmed call" in b_create["message"]

    # 2. Duplicate identical submission -> same callback_id, distinct duplicate message, open_callback_ids=[]
    r_dup = _post(
        chat,
        sid,
        {
            "action": "request_callback",
            "preferred_contact": "email",
            "preferred_date": "2026-12-23",
            "preferred_time": "14:30",
            "reason": "Discuss shortlist",
            "association_mode": "general",
        },
    )
    assert r_dup.status_code == 200
    b_dup = r_dup.json()
    assert b_dup["conversion_state"]["open_callback"]["callback_id"] == cb_id
    assert b_dup["open_callback_ids"] == []
    assert (
        b_dup["message"]
        == "You already have a pending callback request for 23 December 2026 at 2:30 PM IST. You can reschedule or cancel your existing request."
    )

    # 3. Reschedule -> distinct reschedule confirmation, open_callback_ids=[]
    r_resched = _post(
        chat,
        sid,
        {
            "action": "reschedule_callback",
            "preferred_contact": "email",
            "preferred_date": "2026-12-24",
            "preferred_time": "11:15",
            "reason": "Moved slot",
            "association_mode": "general",
        },
    )
    assert r_resched.status_code == 200
    b_resched = r_resched.json()
    assert b_resched["conversion_state"]["open_callback"]["callback_id"] == cb_id
    assert b_resched["open_callback_ids"] == []
    assert b_resched["message"] == "Your callback request has been rescheduled to 24 December 2026 at 11:15 AM IST."

    # 4. Manual cancellation -> open_callback_ids=[cb_id], open_callback=None, consent remains granted
    r_cancel = _post(chat, sid, {"action": "cancel_callback"})
    assert r_cancel.status_code == 200
    b_cancel = r_cancel.json()
    assert b_cancel["open_callback_ids"] == [cb_id]
    assert b_cancel["conversion_state"]["open_callback"] is None
    assert b_cancel["conversion_state"]["consents"]["callback_contact"] == "granted"

    # 5. Create second callback, then withdraw callback_contact -> automatic cancellation returns open_callback_ids=[cb2_id]
    r_create2 = _post(
        chat,
        sid,
        {
            "action": "request_callback",
            "preferred_contact": "email",
            "preferred_date": "2026-12-25",
            "preferred_time": "16:00",
            "reason": "Second visit",
            "association_mode": "general",
        },
    )
    assert r_create2.status_code == 200
    cb2_id = r_create2.json()["conversion_state"]["open_callback"]["callback_id"]

    r_wd = _post(chat, sid, {"action": "revoke_consent", "consent_type": "callback_contact"})
    assert r_wd.status_code == 200
    b_wd = r_wd.json()
    assert b_wd["open_callback_ids"] == [cb2_id]
    assert b_wd["conversion_state"]["open_callback"] is None
    assert b_wd["conversion_state"]["consents"]["callback_contact"] == "revoked"

    # Verify persisted assistant confirmations match action responses (AK)
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        asst = [
            m.content
            for m in db.query(Message)
            .filter_by(conversation_id=conv.conversation_id, role="assistant")
            .all()
        ]
        assert b_dup["message"] in asst
        assert b_resched["message"] in asst
        assert db.query(CallbackRequest).filter_by(status="Pending").count() == 0
        assert db.query(CallbackRequest).filter_by(status="Cancelled").count() == 2
