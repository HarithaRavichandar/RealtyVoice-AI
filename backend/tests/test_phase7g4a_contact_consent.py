# -*- coding: utf-8 -*-
"""Phase 7G.4A regression tests: contact validation, storage consent enforcement, and privacy hardening (A-AO)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from backend import config
from backend.models import CallbackRequest, ConsentRecord, Conversation, Lead, Message
from backend.orchestrator.services.conversation import create_conversation, update_temp_requirements
from backend.orchestrator.services.tool_executor import execute_tool
from backend.services.conversion_state import build_customer_conversion_state
from backend.services.qualification_values import normalize_contact_preference
from backend.tests.test_multi_turn_conversations import chat


def _post_action(chat, sid: str, payload: dict):
    return chat.client.post(f"/api/conversations/{sid}/actions", json=payload)


def _get_state(chat, sid: str):
    resp = chat.client.get(f"/api/conversations/{sid}/state")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_scenarios_a_to_k_contact_validation_and_preference_consistency(monkeypatch, chat):
    """Covers A, B, C, D, E, F, G, H, I, J, K, AG, AH."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()

    # Seed saved property requirements to verify they remain untouched by rejected actions (AG)
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        update_temp_requirements(
            db,
            conv.conversation_id,
            {"location": "Bangalore", "property_type": "Apartment", "configuration": "2 BHK", "budget_max": "6000000"},
        )
        db.commit()

    # A: empty submission rejected
    r_a = _post_action(chat, sid, {"action": "register_or_update_contact", "contact_storage_consent": True})
    assert r_a.status_code == 422

    # B: whitespace-only rejected
    r_b = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "   ", "phone": "   ", "email": "   ", "contact_storage_consent": True},
    )
    assert r_b.status_code == 422

    # C: invalid phone rejected
    r_c = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Asha", "phone": "12345", "contact_storage_consent": True},
    )
    assert r_c.status_code == 422

    # D: invalid email rejected
    r_d = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Asha", "email": "asha@", "contact_storage_consent": True},
    )
    assert r_d.status_code == 422

    # E: phone preference with email only rejected (exact RV-7G-003)
    r_e = _post_action(
        chat, sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Test Customer",
            "email": "testcustomer@example.com",
            "contact_preference": "phone",
            "contact_storage_consent": True,
        },
    )
    assert r_e.status_code == 422
    assert "phone number" in r_e.json()["detail"].lower()

    # F: email preference with phone only rejected
    r_f = _post_action(
        chat, sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Test Customer",
            "phone": "9876543210",
            "contact_preference": "email",
            "contact_storage_consent": True,
        },
    )
    assert r_f.status_code == 422
    assert "email address" in r_f.json()["detail"].lower()

    # K: unsupported contact preference rejected
    r_k = _post_action(
        chat, sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Test Customer",
            "phone": "9876543210",
            "contact_preference": "carrier_pigeon",
            "contact_storage_consent": True,
        },
    )
    assert r_k.status_code == 422

    # Verify zero leads & zero consent records persisted after all rejections
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(ConsentRecord).count() == 0

    # G: phone preference with valid phone + consent accepted
    r_g = _post_action(
        chat, sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Asha",
            "phone": "9876543210",
            "contact_preference": "phone",
            "contact_storage_consent": True,
        },
    )
    assert r_g.status_code == 200
    assert r_g.json()["conversion_state"]["lead"]["phone_masked"].endswith("3210")
    assert r_g.json()["conversion_state"]["consents"] == {
        "contact_storage": "granted",
        "callback_contact": "not_set",
        "marketing_communications": "not_set",
    }

    # Verify saved property requirements preserved (AG)
    st = _get_state(chat, sid)
    assert st["requirements"]["location"] == "Bangalore"
    assert st["requirements"]["configuration"] == "2 BHK"
    assert Decimal(str(st["requirements"]["budget_max"])) == Decimal("6000000")

    # H: email preference with valid email on fresh session
    sid2 = chat.new_session()
    r_h = _post_action(
        chat, sid2,
        {
            "action": "register_or_update_contact",
            "customer_name": "Rohan",
            "email": "rohan@example.com",
            "contact_preference": "email",
            "contact_storage_consent": True,
        },
    )
    assert r_h.status_code == 200
    assert r_h.json()["conversion_state"]["lead"]["email_masked"] == "r***@example.com"

    # I: both contacts valid with matching preference
    sid3 = chat.new_session()
    r_i = _post_action(
        chat, sid3,
        {
            "action": "register_or_update_contact",
            "customer_name": "Vikram",
            "phone": "9812345678",
            "email": "vikram@example.com",
            "contact_preference": "whatsapp",
            "contact_storage_consent": True,
        },
    )
    assert r_i.status_code == 200

    # J: optional preference omitted
    sid4 = chat.new_session()
    r_j = _post_action(
        chat, sid4,
        {
            "action": "register_or_update_contact",
            "customer_name": "Neha",
            "email": "neha@example.com",
            "contact_storage_consent": True,
        },
    )
    assert r_j.status_code == 200


def test_scenarios_l_to_p_v_w_x_consent_enforcement_and_privacy(monkeypatch, chat):
    """Covers L, M, N, O, P, V, W, X, AM, AN."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()

    # L: missing contact_storage_consent rejected (RV-7G-004)
    r_l = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Priya", "email": "priya@example.com"},
    )
    assert r_l.status_code == 422
    assert "contact storage" in r_l.json()["detail"].lower()

    # M: explicitly refused contact_storage_consent rejected
    r_m = _post_action(
        chat, sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Priya",
            "email": "priya@example.com",
            "contact_storage_consent": False,
        },
    )
    assert r_m.status_code == 422

    # AM: invalid explicit consent value rejected by Pydantic
    r_am = _post_action(
        chat, sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Priya",
            "email": "priya@example.com",
            "contact_storage_consent": "maybe",
        },
    )
    assert r_am.status_code == 422

    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(ConsentRecord).count() == 0

    # N, O, P, AN: name-only registration with explicit storage consent succeeds, does NOT grant callback/marketing
    r_n = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Priya", "email": "priya@example.com", "contact_storage_consent": True},
    )
    assert r_n.status_code == 200
    body = r_n.json()
    assert body["conversion_state"]["consents"]["contact_storage"] == "granted"
    assert body["conversion_state"]["consents"]["callback_contact"] == "not_set"  # O
    assert body["conversion_state"]["consents"]["marketing_communications"] == "not_set"  # P
    assert body["conversion_state"]["lead"]["email_masked"] == "p***@example.com"  # V
    assert "priya@example.com" not in str(body)  # V

    # W: restored state masks email
    st = _get_state(chat, sid)
    assert st["conversion_state"]["lead"]["email_masked"] == "p***@example.com"
    assert "priya@example.com" not in str(st)

    # X: derived audit messages do not duplicate raw email
    with chat.session_factory() as db:
        msgs = db.query(Message).all()
        for m in msgs:
            assert "priya@example.com" not in (m.content or "")
            assert "priya@example.com" not in str(m.tool_result or "")
            assert "priya@example.com" not in str(m.tool_arguments or "")


def test_scenarios_q_r_u_aa_ab_ac_ad_ak_al_ao_partial_updates_revocation_reconsent(monkeypatch, chat):
    """Covers Q, R, U, AA, AB, AC, AD, AK, AL, AO."""
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()

    # Initial registration with phone & email + consent
    r1 = _post_action(
        chat, sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Dev",
            "phone": "9876501111",
            "email": "dev@example.com",
            "contact_preference": "phone",
            "contact_storage_consent": True,
        },
    )
    assert r1.status_code == 200

    # Q, AK: partial update omitting phone preserves existing valid phone
    r_q = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Dev Kumar"},
    )
    assert r_q.status_code == 200
    assert r_q.json()["conversion_state"]["lead"]["phone_masked"].endswith("1111")
    assert r_q.json()["conversion_state"]["lead"]["email_masked"] == "d***@example.com"

    # AL: switch preference to email omitting email succeeds using saved email
    r_al = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Dev Kumar", "contact_preference": "email"},
    )
    assert r_al.status_code == 200

    # U: repeated submission does not duplicate leads
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 1

    # Masked value rejected (not usable raw contact)
    r_mask = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "phone": "******1111"},
    )
    assert r_mask.status_code == 422

    # AC, AD: callback still requires callback_contact consent; marketing remains independent
    r_cb_no_consent = _post_action(
        chat, sid,
        {
            "action": "request_callback",
            "preferred_contact": "phone",
            "preferred_date": "2027-01-15",
            "preferred_time": "11:00",
            "reason": "Visit",
            "association_mode": "general",
        },
    )
    assert r_cb_no_consent.status_code == 409

    # AA: revoke contact_storage -> subsequent update without re-consent is blocked
    r_rev = _post_action(chat, sid, {"action": "revoke_consent", "consent_type": "contact_storage"})
    assert r_rev.status_code == 200
    assert r_rev.json()["conversion_state"]["consents"]["contact_storage"] == "revoked"

    r_blocked = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Dev New Name"},
    )
    assert r_blocked.status_code == 422

    # AB: explicit re-consent allows update and preserves consent history
    r_re = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "customer_name": "Dev Reconsented", "contact_storage_consent": True},
    )
    assert r_re.status_code == 200
    assert r_re.json()["conversion_state"]["consents"]["contact_storage"] == "granted"
    with chat.session_factory() as db:
        hist = db.query(ConsentRecord).filter_by(consent_type="contact_storage").all()
        assert len(hist) == 3  # initial grant, revoke, re-grant

    # AO: explicitly passing invalid empty phone cannot clear required contact
    r_ao = _post_action(
        chat, sid,
        {"action": "register_or_update_contact", "phone": "", "contact_preference": "phone"},
    )
    assert r_ao.status_code == 422


def test_scenarios_s_t_z_ae_af_y_rollback_historical_agent_and_normalization(dbsession):
    """Covers S, T, Y, Z, AE, AF."""
    # AF: contact preference normalization mapping documented
    assert normalize_contact_preference("phone") == "phone_call"
    assert normalize_contact_preference("email") == "email"
    assert normalize_contact_preference("whatsapp") == "whatsapp"
    assert normalize_contact_preference("sms") == "sms"

    # AE: agent tool register_lead cannot bypass contact preference consistency
    conv = create_conversation(dbsession, channel="browser_text")
    update_temp_requirements(dbsession, conv.conversation_id, {"contact_preference": "phone"})
    dbsession.flush()

    bad = execute_tool(
        dbsession,
        "register_lead",
        {"customer_name": "Chat User", "email": "chat@example.com", "contact_storage_consent": True},
        conversation_id=conv.conversation_id,
    )
    assert bad.get("error") == "invalid_contact_preference"
    assert dbsession.query(Lead).count() == 0

    # Direct agent register_lead without storage consent is blocked
    no_consent = execute_tool(
        dbsession,
        "register_lead",
        {"customer_name": "Chat User", "phone": "9876543210"},
        conversation_id=conv.conversation_id,
    )
    assert no_consent.get("error") == "contact_storage_consent_required"
    assert dbsession.query(Lead).count() == 0

    # Z: historical lead without consent record is readable without auto-grant/mutation
    legacy_lead = Lead(
        customer_name="Legacy User",
        email="legacy@example.com",
        contact_preference="email",
        qualification_status="Unqualified",
        pipeline_status="New",
    )
    dbsession.add(legacy_lead)
    dbsession.flush()
    conv2 = create_conversation(dbsession, channel="browser_text")
    conv2.lead_id = legacy_lead.lead_id
    dbsession.commit()

    state = build_customer_conversion_state(dbsession, conv2)
    assert state.lead.registered is True
    assert state.lead.email_masked == "l***@example.com"
    assert state.consents.contact_storage == "not_set"
    assert dbsession.query(ConsentRecord).filter_by(lead_id=legacy_lead.lead_id).count() == 0

    # S & T: rollback safety when transaction rolls back after lead + consent creation
    lead_count_before = dbsession.query(Lead).count()
    consent_count_before = dbsession.query(ConsentRecord).count()
    tmp_lead = Lead(
        customer_name="Rollback Lead",
        phone="9998887776",
        contact_preference="phone",
        qualification_status="Unqualified",
        pipeline_status="New",
    )
    dbsession.add(tmp_lead)
    dbsession.flush()
    dbsession.add(
        ConsentRecord(
            lead_id=tmp_lead.lead_id,
            conversation_id=conv.conversation_id,
            consent_type="contact_storage",
            granted=True,
            source="web",
            policy_version="1.0",
        )
    )
    dbsession.rollback()
    assert dbsession.query(Lead).count() == lead_count_before
    assert dbsession.query(ConsentRecord).count() == consent_count_before


@pytest.mark.parametrize("malformed", ["true", "false", "yes", 1, 0, "", {"granted": True}])
def test_malformed_storage_consent_values_rejected_strictly(malformed, chat):
    sid = chat.new_session()
    resp = _post_action(
        chat,
        sid,
        {
            "action": "register_or_update_contact",
            "customer_name": "Strict Test",
            "phone": "9876543210",
            "contact_storage_consent": malformed,
        },
    )
    assert resp.status_code == 422

    from pydantic import ValidationError
    from backend.orchestrator.tools.schemas import RegisterLeadRequest

    with pytest.raises(ValidationError):
        RegisterLeadRequest(
            customer_name="Strict Test",
            phone="9876543210",
            contact_storage_consent=malformed,
        )


def test_chat_and_voice_agent_cannot_bypass_storage_consent_or_leak_raw_pii(monkeypatch, chat):
    from backend.tests.test_multi_turn_conversations import say, tool

    # Chat turn: LLM tries register_lead with contact_storage_consent=True without user permission -> blocked!
    sid_chat = chat.new_session()
    chat.turn(
        sid_chat,
        "My name is Neha and my phone is 9876509999.",
        tool("register_lead", {"customer_name": "Neha", "phone": "9876509999", "contact_storage_consent": True}),
        say("May I store your name and phone number for this inquiry?"),
    )
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(ConsentRecord).count() == 0

    # Voice-originated conversation: same enforcement
    sid_voice = chat.client.post("/api/conversations", json={"channel": "browser_voice"}).json()["session_id"]
    chat.turn(
        sid_voice,
        "I am Vikram, email vikram@example.com.",
        tool("register_lead", {"customer_name": "Vikram", "email": "vikram@example.com"}),
        say("May I save your contact details for this inquiry?"),
    )
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0

    # After explicit affirmative following assistant question, atomic registration + consent succeeds and redacts audit PII
    chat.turn(
        sid_voice,
        "Yes, you may store my contact details.",
        tool("register_lead", {"customer_name": "Vikram", "email": "vikram@example.com", "contact_storage_consent": True}),
        say("Thank you, Vikram. Your details are saved."),
    )
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 1
        assert db.query(ConsentRecord).filter_by(consent_type="contact_storage", granted=True).count() == 1
        tool_rows = db.query(Message).filter_by(role="tool", tool_name="register_lead").all()
        for row in tool_rows:
            assert "vikram@example.com" not in str(row.tool_result or "")
            assert "vikram@example.com" not in str(row.tool_arguments or "")


def test_refusal_before_lead_creation_blocks_later_registration_without_reconsent(dbsession):
    conv = create_conversation(dbsession, channel="browser_text")
    dbsession.flush()

    refusal = execute_tool(
        dbsession,
        "record_consent",
        {"consent_type": "contact_storage", "granted": False},
        conversation_id=conv.conversation_id,
        incoming_message="No, do not store my contact details.",
    )
    assert refusal["consent"]["granted"] is False
    assert refusal["consent"]["lead_id"] is None
    assert dbsession.query(Lead).count() == 0

    blocked = execute_tool(
        dbsession,
        "register_lead",
        {"customer_name": "Blocked", "phone": "9876543210"},
        conversation_id=conv.conversation_id,
    )
    assert blocked.get("error") == "contact_storage_consent_required"
    assert dbsession.query(Lead).count() == 0


def test_session_isolation_y_and_repeated_idempotent_consent_registration(chat):
    sid_a = chat.new_session()
    sid_b = chat.new_session()

    r_a = _post_action(
        chat,
        sid_a,
        {
            "action": "register_or_update_contact",
            "customer_name": "Alice",
            "phone": "9876500011",
            "contact_storage_consent": True,
            "idempotency_key": "reg-1",
        },
    )
    assert r_a.status_code == 200
    r_a_dup = _post_action(
        chat,
        sid_a,
        {
            "action": "register_or_update_contact",
            "customer_name": "Alice",
            "phone": "9876500011",
            "contact_storage_consent": True,
            "idempotency_key": "reg-1",
        },
    )
    assert r_a_dup.status_code == 200
    assert r_a_dup.json()["status"] == "noop"

    # Session B remains unregistered and unconsented
    st_b = _get_state(chat, sid_b)
    assert st_b["conversion_state"]["lead"]["registered"] is False
    assert st_b["conversion_state"]["consents"]["contact_storage"] == "not_set"
