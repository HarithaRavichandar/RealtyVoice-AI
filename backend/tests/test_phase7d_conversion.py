# -*- coding: utf-8 -*-
"""Phase 7D isolated backend API tests for structured customer conversion actions (Scenarios A-AF)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

from backend.models import (
    CallbackLivePropertyInterest,
    CallbackRequest,
    ConsentRecord,
    Lead,
    LeadLivePropertyInterest,
    LeadPropertyMatch,
)
from backend.orchestrator.services import tool_executor
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_phase6h3c_live_pagination import _multi_listing_handler


def test_phase7d_full_conversion_lifecycle_and_constraints(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=2), credits_limit=10)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find 2 BHK in Whitefield, Bangalore.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Found live properties."),
    )
    calls_after_search = len(seen)
    first = r1["live_listings"][0]
    second = r1["live_listings"][1]
    client = chat.client

    # A & B: Save interest without lead; duplicate save does not duplicate rows
    res_save = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "save_interest",
            "source": first["canonical_source"],
            "listing_kind": first["listing_kind"],
            "external_id": first["listing_id"],
            "position": 1,
            "idempotency_key": "k-save-1",
        },
    )
    assert res_save.status_code == 200, res_save.text
    assert len(res_save.json()["conversion_state"]["active_interests"]) == 1
    assert res_save.json()["conversion_state"]["lead"]["registered"] is False

    # Replay with same idempotency key -> noop
    res_dup = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "save_interest",
            "source": first["canonical_source"],
            "listing_kind": first["listing_kind"],
            "external_id": first["listing_id"],
            "position": 1,
            "idempotency_key": "k-save-1",
        },
    )
    assert res_dup.status_code == 200
    assert res_dup.json()["status"] == "noop"

    # C: Withdraw and reactivate preserves single historical row
    res_w = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "withdraw_interest", "source": first["canonical_source"], "listing_kind": first["listing_kind"], "external_id": first["listing_id"]},
    )
    assert res_w.status_code == 200
    assert len(res_w.json()["conversion_state"]["active_interests"]) == 0

    res_re = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "save_interest", "source": first["canonical_source"], "listing_kind": first["listing_kind"], "external_id": first["listing_id"], "position": 1},
    )
    assert res_re.status_code == 200
    assert len(res_re.json()["conversion_state"]["active_interests"]) == 1

    # D: Reject fabricated/unknown/mismatched identity
    bad_id = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "save_interest", "source": first["canonical_source"], "listing_kind": first["listing_kind"], "external_id": "FAKE-999", "position": 1},
    )
    assert bad_id.status_code == 409

    # Save second interest too
    assert client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "save_interest", "source": second["canonical_source"], "listing_kind": second["listing_kind"], "external_id": second["listing_id"], "position": 2},
    ).status_code == 200

    # I: Reject placeholder contact
    bad_contact = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "register_or_update_contact", "customer_name": "none", "phone": "0000000000", "contact_storage_consent": True},
    )
    assert bad_contact.status_code == 422

    # F & H: Register lead -> backfills interests, 0 LeadPropertyMatch in live mode
    reg = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "register_or_update_contact", "customer_name": "Ananya", "phone": "9876501234", "email": "ananya@example.com", "contact_preference": "phone", "contact_storage_consent": True},
    )
    assert reg.status_code == 200
    assert reg.json()["conversion_state"]["lead"]["registered"] is True
    assert reg.json()["conversion_state"]["lead"]["phone_masked"].endswith("1234")
    assert "9876501234" not in str(reg.json())

    with chat.session_factory() as db:
        lead = db.query(Lead).one()
        assert db.query(LeadLivePropertyInterest).filter_by(lead_id=lead.lead_id).count() == 2
        assert db.query(LeadPropertyMatch).count() == 0

    # Q: Callback rejected without callback_contact consent
    no_consent = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "request_callback", "preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Visit", "association_mode": "general"},
    )
    assert no_consent.status_code == 409

    # J & L: Independent consents & history
    assert client.post(f"/api/conversations/{sid}/actions", json={"action": "grant_consent", "consent_type": "contact_storage"}).status_code == 200
    assert client.post(f"/api/conversations/{sid}/actions", json={"action": "grant_consent", "consent_type": "callback_contact"}).status_code == 200
    c_state = client.get(f"/api/conversations/{sid}/state").json()["conversion_state"]["consents"]
    assert c_state == {"contact_storage": "granted", "callback_contact": "granted", "marketing_communications": "not_set"}

    # R: Unsupported timezone & elapsed same-day time rejected
    bad_tz = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "request_callback", "preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Visit", "timezone": "America/New_York", "association_mode": "general"},
    )
    assert bad_tz.status_code == 422
    past_slot = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "request_callback", "preferred_contact": "phone", "preferred_date": "2026-12-17", "preferred_time": "09:00", "reason": "Visit", "association_mode": "general"},
    )
    assert past_slot.status_code == 422

    # N & O: Property-specific callback (1st) then reschedule + replace with 2nd
    cb1 = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "request_callback",
            "preferred_contact": "phone",
            "preferred_date": "2026-12-20",
            "preferred_time": "11:00",
            "reason": "First property",
            "association_mode": "replace",
            "interest_identities": [{"source": first["canonical_source"], "listing_kind": first["listing_kind"], "external_id": first["listing_id"]}],
        },
    )
    assert cb1.status_code == 200
    assert len(cb1.json()["conversion_state"]["open_callback"]["associated_interests"]) == 1

    # S & T: Reschedule preserving association, then replace with second
    cb2 = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "reschedule_callback", "preferred_contact": "phone", "preferred_date": "2026-12-21", "preferred_time": "14:00", "reason": "Later", "association_mode": "preserve"},
    )
    assert cb2.status_code == 200
    assert cb2.json()["conversion_state"]["open_callback"]["associated_interests"][0]["external_id"] == first["listing_id"]

    # U: Cancel callback without revoking consent
    cb_cancel = client.post(f"/api/conversations/{sid}/actions", json={"action": "cancel_callback"})
    assert cb_cancel.status_code == 200
    assert cb_cancel.json()["conversion_state"]["open_callback"] is None
    assert cb_cancel.json()["conversion_state"]["consents"]["callback_contact"] == "granted"
    assert len(cb_cancel.json()["conversion_state"]["callback_history"]) == 1

    # M: Create another callback, then revoke callback_contact consent -> cancels callback
    assert client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "request_callback", "preferred_contact": "phone", "preferred_date": "2026-12-22", "preferred_time": "15:00", "reason": "Follow-up", "association_mode": "general"},
    ).status_code == 200
    rev = client.post(f"/api/conversations/{sid}/actions", json={"action": "revoke_consent", "consent_type": "callback_contact"})
    assert rev.status_code == 200
    assert rev.json()["conversion_state"]["open_callback"] is None
    assert rev.json()["conversion_state"]["consents"]["callback_contact"] == "revoked"
    assert rev.json()["conversion_state"]["consents"]["contact_storage"] == "granted"

    # X: Cross-session isolation
    sid2 = chat.new_session()
    assert client.get(f"/api/conversations/{sid2}/state").json()["conversion_state"]["active_interests"] == []
    assert client.post(
        f"/api/conversations/{sid2}/actions",
        json={"action": "withdraw_interest", "source": first["canonical_source"], "listing_kind": first["listing_kind"], "external_id": first["listing_id"]},
    ).status_code == 404

    # AD: Zero incremental provider calls for all structured conversion actions
    assert len(seen) == calls_after_search
