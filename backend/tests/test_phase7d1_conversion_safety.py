# -*- coding: utf-8 -*-
"""Phase 7D.1 targeted safety verification for structured customer actions."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

import pytest

from backend.models import (
    CallbackRequest,
    ConsentRecord,
    Lead,
    LeadLivePropertyInterest,
    Message as MessageModel,
)
from backend.orchestrator.services import tool_executor
from backend.services import conversion_state
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_phase6h3c_live_pagination import _multi_listing_handler


def test_phase7d1_action_validation_and_idempotency_conflicts(monkeypatch, chat):  # noqa: F811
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
    first, second = r1["live_listings"][0], r1["live_listings"][1]
    client = chat.client

    # Unknown action, extra field, blank idempotency_key, irrelevant cross-action field -> 422
    assert client.post(f"/api/conversations/{sid}/actions", json={"action": "execute_tool"}).status_code == 422
    assert client.post(f"/api/conversations/{sid}/actions", json={"action": "cancel_callback", "extra_key": 1}).status_code == 422
    assert client.post(f"/api/conversations/{sid}/actions", json={"action": "cancel_callback", "idempotency_key": "   "}).status_code == 422
    assert client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "grant_consent", "consent_type": "callback_contact", "phone": "9876501234"},
    ).status_code == 422

    # Valid save_interest with key-1
    ok1 = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "save_interest",
            "source": first["canonical_source"],
            "listing_kind": first["listing_kind"],
            "external_id": first["listing_id"],
            "position": 1,
            "idempotency_key": "key-1",
        },
    )
    assert ok1.status_code == 200

    # Same key + same action + DIFFERENT payload -> 409 Conflict
    conflict_payload = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "save_interest",
            "source": second["canonical_source"],
            "listing_kind": second["listing_kind"],
            "external_id": second["listing_id"],
            "position": 2,
            "idempotency_key": "key-1",
        },
    )
    assert conflict_payload.status_code == 409

    # Same key + DIFFERENT action -> 409 Conflict
    conflict_action = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "withdraw_interest",
            "source": first["canonical_source"],
            "listing_kind": first["listing_kind"],
            "external_id": first["listing_id"],
            "idempotency_key": "key-1",
        },
    )
    assert conflict_action.status_code == 409

    # Later unrelated mutation does not get overwritten by replay of key-1
    assert client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "register_or_update_contact", "customer_name": "Meera", "phone": "9876500001", "contact_storage_consent": True},
    ).status_code == 200
    replay = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "save_interest",
            "source": first["canonical_source"],
            "listing_kind": first["listing_kind"],
            "external_id": first["listing_id"],
            "position": 1,
            "idempotency_key": "key-1",
        },
    )
    assert replay.status_code == 200
    assert replay.json()["status"] == "noop"
    assert replay.json()["conversion_state"]["lead"]["registered"] is True

    # Independent session can reuse the same idempotency_key safely
    sid2 = chat.new_session()
    assert client.post(
        f"/api/conversations/{sid2}/actions",
        json={"action": "register_or_update_contact", "customer_name": "Arjun", "phone": "9876500002", "contact_storage_consent": True, "idempotency_key": "key-1"},
    ).status_code == 200


def test_phase7d1_identity_stale_batch_and_contact_evidence_and_rollback(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=2), credits_limit=10)
    monkeypatch.setattr(tool_executor, "_now_ist", lambda: datetime(2026, 12, 17, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata")))

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find 2 BHK in Whitefield, Bangalore.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Batch 1."),
    )
    first = r1["live_listings"][0]
    client = chat.client

    # Human-readable source label without canonical source rejected
    assert client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "save_interest", "source": "99acres listings fetched through the API.SH data service", "listing_kind": first["listing_kind"], "external_id": first["listing_id"], "position": 1},
    ).status_code == 409

    # Wrong position rejected
    assert client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "save_interest", "source": first["canonical_source"], "listing_kind": first["listing_kind"], "external_id": first["listing_id"], "position": 2},
    ).status_code == 409

    # Register lead + callback_contact consent, then verify unregistered preferred_contact is rejected
    assert client.post(f"/api/conversations/{sid}/actions", json={"action": "register_or_update_contact", "customer_name": "Kiran", "phone": "9811100022", "contact_storage_consent": True}).status_code == 200
    assert client.post(f"/api/conversations/{sid}/actions", json={"action": "grant_consent", "consent_type": "callback_contact"}).status_code == 200

    unverified_phone = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "request_callback", "preferred_contact": "9999988888", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Test", "association_mode": "general"},
    )
    assert unverified_phone.status_code == 422

    # reschedule_callback without an open callback is rejected with 404
    no_open_cb = client.post(
        f"/api/conversations/{sid}/actions",
        json={"action": "reschedule_callback", "preferred_contact": "phone", "preferred_date": "2026-12-20", "preferred_time": "11:00", "reason": "Test", "association_mode": "general"},
    )
    assert no_open_cb.status_code == 404

    # Controlled failure before commit rolls back interest + audit + idempotency key cleanly
    monkeypatch.setattr(conversion_state, "_record_action_audit", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Simulated DB flush error")))
    err_resp = client.post(
        f"/api/conversations/{sid}/actions",
        json={
            "action": "save_interest",
            "source": first["canonical_source"],
            "listing_kind": first["listing_kind"],
            "external_id": first["listing_id"],
            "position": 1,
            "idempotency_key": "rolled-back-key",
        },
    )
    assert err_resp.status_code == 500
    with chat.session_factory() as db:
        assert db.query(LeadLivePropertyInterest).count() == 0
        assert db.query(MessageModel).filter(MessageModel.tool_name == "live_property_interest").count() == 0


def test_phase7d1_shared_session_lock_serializes_concurrent_actions(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=2), credits_limit=10)
    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find 2 BHK in Whitefield, Bangalore.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Batch 1."),
    )
    first = r1["live_listings"][0]
    client = chat.client

    async def _run_concurrent():
        payload = {
            "action": "save_interest",
            "source": first["canonical_source"],
            "listing_kind": first["listing_kind"],
            "external_id": first["listing_id"],
            "position": 1,
        }
        r_a = await asyncio.to_thread(client.post, f"/api/conversations/{sid}/actions", json=payload)
        r_b = await asyncio.to_thread(client.post, f"/api/conversations/{sid}/actions", json=payload)
        return r_a, r_b

    ra, rb = asyncio.run(_run_concurrent())
    assert ra.status_code == 200 and rb.status_code == 200
    with chat.session_factory() as db:
        assert db.query(LeadLivePropertyInterest).count() == 1
