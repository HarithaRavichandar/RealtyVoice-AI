# -*- coding: utf-8 -*-
"""Phase 7G.4C.1 backend regression tests for consent refusal vs withdrawal wording (1-15)."""

from __future__ import annotations

from backend import config
from backend.models import CallbackRequest, ConsentRecord, Conversation, Lead, Message
from backend.orchestrator.services.conversation import create_conversation
from backend.orchestrator.services.tool_executor import execute_tool
from backend.tests.test_multi_turn_conversations import chat


def _post(chat, sid: str, payload: dict):
    return chat.client.post(f"/api/conversations/{sid}/actions", json=payload)


def _setup_registered_session(chat, *, name: str = "Asha", email: str = "asha@example.com") -> str:
    sid = chat.new_session()
    resp = _post(
        chat,
        sid,
        {
            "action": "register_or_update_contact",
            "customer_name": name,
            "email": email,
            "contact_preference": "email",
            "contact_storage_consent": True,
        },
    )
    assert resp.status_code == 200
    return sid


def test_consent_refusal_vs_withdrawal_wording_all_categories(monkeypatch, chat):
    """Covers 1-15: initial refusal, withdrawal after grant, repeated refusal, regrant,
    independence, ownership, no unintended lead/callback writes, and audit consistency.
    """
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = _setup_registered_session(chat)

    # 1. Initial marketing refusal (not_set -> refused)
    r_mkt_ref = _post(chat, sid, {"action": "revoke_consent", "consent_type": "marketing_communications"})
    assert r_mkt_ref.status_code == 200
    assert r_mkt_ref.json()["message"] == "You have declined marketing communications."
    assert r_mkt_ref.json()["conversion_state"]["consents"] == {
        "contact_storage": "granted",
        "callback_contact": "not_set",
        "marketing_communications": "refused",
    }

    # 7. Repeated marketing refusal (refused -> refused)
    r_mkt_rep = _post(chat, sid, {"action": "revoke_consent", "consent_type": "marketing_communications"})
    assert r_mkt_rep.status_code == 200
    assert r_mkt_rep.json()["message"] == "Your marketing communications permission remains declined."

    # 8 & 2. Regrant following refusal, then withdraw previously granted marketing consent
    r_mkt_grant = _post(chat, sid, {"action": "grant_consent", "consent_type": "marketing_communications"})
    assert r_mkt_grant.status_code == 200
    assert r_mkt_grant.json()["message"] == "Your marketing communications permission has been granted."

    r_mkt_wd = _post(chat, sid, {"action": "revoke_consent", "consent_type": "marketing_communications"})
    assert r_mkt_wd.status_code == 200
    assert r_mkt_wd.json()["message"] == "Your marketing communications permission has been withdrawn."
    assert r_mkt_wd.json()["conversion_state"]["consents"]["marketing_communications"] == "revoked"

    # 3 & 4. Initial callback refusal, then grant, then withdrawal
    r_cb_ref = _post(chat, sid, {"action": "revoke_consent", "consent_type": "callback_contact"})
    assert r_cb_ref.status_code == 200
    assert r_cb_ref.json()["message"] == "You have declined callback contact."
    assert r_cb_ref.json()["conversion_state"]["consents"]["callback_contact"] == "refused"

    r_cb_grant = _post(chat, sid, {"action": "grant_consent", "consent_type": "callback_contact"})
    assert r_cb_grant.status_code == 200
    assert r_cb_grant.json()["conversion_state"]["consents"]["callback_contact"] == "granted"

    r_cb_wd = _post(chat, sid, {"action": "revoke_consent", "consent_type": "callback_contact"})
    assert r_cb_wd.status_code == 200
    assert r_cb_wd.json()["message"] == "Your callback contact permission has been withdrawn."
    assert r_cb_wd.json()["conversion_state"]["consents"]["callback_contact"] == "revoked"

    # 6. Storage consent withdrawal preserves contact record note
    r_st_wd = _post(chat, sid, {"action": "revoke_consent", "consent_type": "contact_storage"})
    assert r_st_wd.status_code == 200
    assert (
        r_st_wd.json()["message"]
        == "Your contact storage permission has been withdrawn. Note: previously saved contact fields remain on record."
    )

    # 10, 11, 12, 13, 15: Verify ownership, 0 callbacks created, 1 lead, and assistant message consistency
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 1
        assert db.query(CallbackRequest).count() == 0
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        asst_msgs = [
            m.content
            for m in db.query(Message)
            .filter_by(conversation_id=conv.conversation_id, role="assistant")
            .all()
        ]
        assert "You have declined marketing communications." in asst_msgs
        assert "Your marketing communications permission remains declined." in asst_msgs
        assert "Your marketing communications permission has been withdrawn." in asst_msgs
        assert "You have declined callback contact." in asst_msgs
        assert "Your callback contact permission has been withdrawn." in asst_msgs
        mkt_hist = (
            db.query(ConsentRecord)
            .filter_by(conversation_id=conv.conversation_id, consent_type="marketing_communications")
            .order_by(ConsentRecord.consent_id.asc())
            .all()
        )
        assert [r.granted for r in mkt_hist] == [False, False, True, False]


def test_initial_storage_refusal_before_lead_creation(dbsession):
    """Covers 5 & 14: initial storage refusal before lead creation works without placeholder lead."""
    conv = create_conversation(dbsession, channel="browser_text")
    dbsession.flush()

    res = execute_tool(
        dbsession,
        "record_consent",
        {"consent_type": "contact_storage", "granted": False},
        conversation_id=conv.conversation_id,
        incoming_message="No, do not store my contact info.",
    )
    assert res["consent"]["granted"] is False
    assert res["consent"]["lead_id"] is None
    assert dbsession.query(Lead).count() == 0
