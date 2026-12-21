# -*- coding: utf-8 -*-
"""Phase 7B isolated tests for GET /api/conversations/{session_id}/state & search_outcome."""

from __future__ import annotations

from decimal import Decimal

from backend.models import Conversation, Message as MessageModel, Property
from backend.orchestrator.services.conversation import update_temp_requirements
from backend.orchestrator.services.message import add_message, add_tool_message
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F401


def test_session_state_restores_demo_and_live_without_leaking_audit(chat):  # noqa: F811
    with chat.session_factory() as db:
        prop = Property(
            project_name="State Restoration Heights",
            location="Bengaluru",
            property_type="Apartment",
            configuration="2 BHK",
            price_min=Decimal("6000000"),
            price_max=Decimal("6500000"),
            listing_price=Decimal("6200000"),
            availability_status="available",
            source_name="synthetic",
            description="Sample.",
        )
        db.add(prop)
        db.commit()
        pid = prop.property_id

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find 2 BHK in Bangalore.",
        tool("search_properties", {"location": "Bangalore", "configuration": "2 BHK"}),
        say("Found 1 demo property."),
    )
    assert r1["search_outcome"]["status"] == "ok"
    assert r1["search_outcome"]["inventory"] == "demo"

    # Follow-up non-search turn reports no_search
    r2 = chat.turn(sid, f"Tell me about property ID {pid}.")
    assert r2["search_outcome"]["status"] == "no_search"

    # Read-only state endpoint restores saved requirements + demo batch
    client = chat.client
    resp = client.get(f"/api/conversations/{sid}/state")
    assert resp.status_code == 200
    body = resp.json()
    assert body["session_id"] == sid
    assert body["requirements"]["configuration"] == "2 BHK"
    assert len(body["matched_properties"]) == len(r1["matched_properties"])
    assert pid in [p["property_id"] for p in body["matched_properties"]]
    assert body["search_outcome"]["status"] == "ok"
    assert "_evidence" not in str(body)

    # Messages endpoint stays a list and does not break
    m_resp = client.get(f"/api/conversations/{sid}/messages")
    assert m_resp.status_code == 200
    assert isinstance(m_resp.json(), list)


def test_session_state_404_and_isolation_and_failed_fallback(chat):  # noqa: F811
    client = chat.client
    assert client.get("/api/conversations/nonexistent-id/state").status_code == 404

    sid_a = chat.new_session()
    sid_b = chat.new_session()

    with chat.session_factory() as db:
        conv_a = db.query(Conversation).filter_by(external_session_id=sid_a).one()
        update_temp_requirements(db, conv_a.conversation_id, {"location": "Whitefield", "budget_max": "9000000"})
        add_message(db, conv_a.conversation_id, 1, "Find 2 BHK", "customer")
        add_tool_message(
            db,
            conv_a.conversation_id,
            1,
            "ok",
            tool_name="search_live_properties",
            tool_status="ok",
            tool_result={
                "inventory": "live",
                "multi_provider": True,
                "items": [{"listing_id": "L-1", "title": "Oakwood 2BHK", "source": "99acres", "listing_kind": "property"}],
                "_evidence": [{"kind": "property", "source": "apish_99acres", "price": 7500000}],
            },
        )
        # Turn 2: failed live search
        add_tool_message(
            db,
            conv_a.conversation_id,
            2,
            "err",
            tool_name="search_live_properties",
            tool_status="error",
            tool_result={"inventory": "live", "error": "provider_error", "message": "Provider timeout."},
        )
        db.commit()

    res_a = client.get(f"/api/conversations/{sid_a}/state")
    assert res_a.status_code == 200
    data_a = res_a.json()
    assert data_a["search_outcome"]["status"] == "failed"
    assert data_a["search_outcome"]["is_previous"] is True
    assert len(data_a["live_listings"]) == 1
    assert data_a["live_listings"][0]["listing_id"] == "L-1"
    assert "_evidence" not in str(data_a)

    # Session B remains completely isolated
    res_b = client.get(f"/api/conversations/{sid_b}/state")
    assert res_b.status_code == 200
    data_b = res_b.json()
    assert data_b["live_listings"] == []
    assert data_b["matched_properties"] == []
    assert data_b["search_outcome"]["status"] == "no_search"
