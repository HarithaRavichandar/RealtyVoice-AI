# -*- coding: utf-8 -*-
"""Phase 7 end-to-end scenarios.

Each test is one row of the roadmap's scenario table and drives the real HTTP
API, the real agent loop, the real tools and an in-memory database. Only the
outside world is replaced at its boundary: the language model is scripted,
Sarvam and Mappls are mocked, and no network call is made.

What these tests prove is the application's behaviour for a scripted model.
They do not prove how the live model behaves with a real customer.
"""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import AsyncMock, patch

import pytest

# The conversation harness (scripted model, in-memory database, HTTP client)
# lives with the multi-turn tests and is reused here.
from test_multi_turn_conversations import _ids, chat, say, tool  # noqa: F401
from test_voice_router import FAKE_MP3, FAKE_WAV, _mock_sarvam_provider

from backend.models import CallbackRequest, ConsentRecord, Lead, Message
from backend.models.property import Property
from backend.orchestrator.providers.base import MessageRole
from backend.orchestrator.providers.sarvam_provider import (
    SarvamAPIError,
    SarvamTimeoutError,
    STTResult,
    TTSResult,
)

SOURCE = "e2e_dataset"


def _add_whitefield(chat):
    """Three Whitefield rows with provenance; returns their ids by letter."""
    def row(letter, cfg, low, high):
        return Property(
            project_name=f"Project {letter}",
            location="whitefield",
            property_type="apartment",
            configuration=cfg,
            price_min=low,
            price_max=high,
            listing_price=(low + high) // 2,
            possession_date=datetime(2026, 8, 1),
            description=f"Real description of project {letter}",
            source_name=SOURCE,
            source_record_id=f"rec-{letter}",
            source_url=f"https://example.test/{letter}",
        )

    rows = {
        "W1": row("W1", "2 BHK", 5_500_000, 6_500_000),
        "W2": row("W2", "2 BHK", 7_000_000, 8_000_000),
        "W3": row("W3", "3 BHK", 9_000_000, 11_000_000),
    }
    with chat.session_factory() as db:
        db.add_all(rows.values())
        db.commit()
        return {k: r.property_id for k, r in rows.items()}


def _tool_message_texts(chat):
    return [
        m.content
        for call in chat.last_calls
        for m in call["messages"]
        if m.role == MessageRole.TOOL
    ]


# ---------------------------------------------------------------------------
# 1. Basic property search
# ---------------------------------------------------------------------------

def test_scenario_1_basic_search_returns_matches_with_provenance(chat):
    ids = _add_whitefield(chat)
    sid = chat.new_session()

    r = chat.turn(
        sid,
        "Show me 2 BHK apartments in Whitefield",
        tool("update_customer_requirements", {"location": "Whitefield", "configuration": "2 BHK"}),
        tool("search_properties", {}),
        say("Here are two 2 BHK apartments in Whitefield from our dataset."),
    )

    assert r["intent"] == "property_search"
    assert r["next_action"]["action"] == "show_properties"
    assert _ids(r) == {ids["W1"], ids["W2"]}
    for item in r["matched_properties"]:
        assert item["configuration"] == "2 BHK"
        assert item["source_name"] == SOURCE
    # Every result explains why it matched.
    assert set(r["match_summaries"]) == {str(ids["W1"]), str(ids["W2"])}
    assert r["live_listings"] == []


# ---------------------------------------------------------------------------
# 2. Multi-turn requirements
# ---------------------------------------------------------------------------

def test_scenario_2_three_turns_are_all_kept_and_used(chat):
    ids = _add_whitefield(chat)
    sid = chat.new_session()

    chat.turn(sid, "I'm looking in Whitefield",
              tool("update_customer_requirements", {"location": "Whitefield"}),
              say("Noted. How many bedrooms?"))
    chat.turn(sid, "2 BHK",
              tool("update_customer_requirements", {"configuration": "2 BHK"}),
              say("And your budget?"))
    r = chat.turn(
        sid, "Up to 70 lakh",
        tool("update_customer_requirements", {"budget_max": "7000000"}),
        tool("search_properties", {}),
        say("One match within 70 lakh."),
    )

    assert r["requirements"]["location"] == "Whitefield"
    assert r["requirements"]["configuration"] == "2 BHK"
    assert float(r["requirements"]["budget_max"]) == 7_000_000
    searched = chat.tool_payloads(key="applied_defaults")[0]
    assert set(searched["applied_defaults"]) == {"location", "configuration", "max_budget"}
    # W2 starts at 70 lakh, W1 is below it: both overlap the budget, W3 is a 3 BHK.
    assert ids["W3"] not in _ids(r)
    assert ids["W1"] in _ids(r)


# ---------------------------------------------------------------------------
# 3. Property details
# ---------------------------------------------------------------------------

def test_scenario_3_details_resolve_the_right_property_and_invent_nothing(chat):
    ids = _add_whitefield(chat)
    sid = chat.new_session()
    chat.turn(sid, "2 BHK in Whitefield",
              tool("update_customer_requirements", {"location": "Whitefield", "configuration": "2 BHK"}),
              tool("search_properties", {}),
              say("Two options."))

    r = chat.turn(
        sid, "Tell me more about the second property",
        tool("get_property_details", {"property_id": ids["W2"]}),
        say("It is Project W2."),
    )
    assert r["intent"] == "property_details"
    assert _ids(r) == {ids["W2"]}
    detail = chat.tool_payloads(key="Real description of project W2")[0]
    assert detail["property"]["property_id"] == ids["W2"]
    assert detail["property"]["source_name"] == SOURCE

    # An id that does not exist returns an error, never made-up details.
    missing = chat.turn(
        sid, "And the tenth one?",
        tool("get_property_details", {"property_id": 999_999}),
        say("I could not find that property."),
    )
    assert chat.tool_payloads(key="not_found")[0]["error"] == "not_found"
    assert missing["matched_properties"] == []


# ---------------------------------------------------------------------------
# 4. Lead registration
# ---------------------------------------------------------------------------

def test_scenario_4_lead_is_created_linked_and_gets_the_requirements(chat):
    sid = chat.new_session()
    chat.turn(sid, "3 BHK in Bengaluru under 1.2 crore",
              tool("update_customer_requirements",
                   {"location": "Bengaluru", "configuration": "3 BHK", "budget_max": "12000000"}),
              say("Noted."))
    chat.turn(sid, "I'm Ravi, 9812345678, you may save my contact details",
              tool("register_lead", {"customer_name": "Ravi", "phone": "9812345678", "contact_storage_consent": True}),
              say("Thanks Ravi."))

    with chat.session_factory() as db:
        lead = db.query(Lead).one()
        assert lead.customer_name == "Ravi"
        assert lead.preferred_location and "bengaluru" in lead.preferred_location.lower()
        assert lead.configuration == "3 BHK"
        assert float(lead.budget_max) == 12_000_000
        from backend.models import Conversation
        assert db.query(Conversation).one().lead_id == lead.lead_id


# ---------------------------------------------------------------------------
# 5. Callback flow
# ---------------------------------------------------------------------------

def test_scenario_5_callback_only_after_valid_consent(chat):
    sid = chat.new_session()
    chat.turn(sid, "Register me: Meera 9000000001, you may save my contact details",
              tool("register_lead", {"customer_name": "Meera", "phone": "9000000001", "contact_storage_consent": True}),
              say("Registered."))

    # Asking for a callback before consent is refused.
    chat.turn(sid, "Call me tomorrow at 10",
              tool("create_callback_request", {
                  "preferred_contact": "phone_call", "preferred_date": "2027-12-05",
                  "preferred_time": "10:00", "reason": "Discuss options"}),
              say("I need your permission first."))
    assert chat.tool_payloads(key="callback_consent_required")[0]["error"] == "callback_consent_required"
    with chat.session_factory() as db:
        assert db.query(CallbackRequest).count() == 0

    # Consent, then the callback is created as Pending.
    chat.turn(sid, "Yes, you may call me",
              tool("record_consent", {"consent_type": "callback_contact", "granted": True}),
              tool("create_callback_request", {
                  "preferred_contact": "phone_call", "preferred_date": "2027-12-05",
                  "preferred_time": "10:00", "reason": "Discuss options"}),
              say("Booked."))
    with chat.session_factory() as db:
        consent = db.query(ConsentRecord).filter_by(consent_type="callback_contact").one()
        assert consent.granted is True
        assert db.query(CallbackRequest).one().status == "Pending"


# ---------------------------------------------------------------------------
# 6. Voice round-trip
# ---------------------------------------------------------------------------

def test_scenario_6_voice_round_trip_speech_to_agent_to_speech(chat):
    _add_whitefield(chat)
    stt = STTResult(transcript="Show me 2 BHK apartments in Whitefield",
                    language_code="en-IN", language_probability=0.97)
    tts = TTSResult(audio_bytes=FAKE_MP3)
    mock_cls, mock = _mock_sarvam_provider(stt_result=stt, tts_result=tts)

    with patch("backend.orchestrator.voice_router.SARVAM_API_KEY", "test-key"), \
         patch("backend.orchestrator.voice_router.SarvamProvider", mock_cls):
        heard = chat.client.post(
            "/api/voice/stt",
            files={"file": ("recording.webm", FAKE_WAV, "audio/webm")},
            data={"language": "unknown"},
        )
        assert heard.status_code == 200
        transcript = heard.json()["transcript"]

        sid = chat.new_session()
        turn = chat.turn(
            sid, transcript,
            tool("update_customer_requirements", {"location": "Whitefield", "configuration": "2 BHK"}),
            tool("search_properties", {}),
            say("I found two apartments in Whitefield."),
        )
        spoken = turn["spoken_reply"] or turn["reply"]

        audio = chat.client.post(
            "/api/voice/tts",
            json={"text": spoken, "language_code": heard.json()["language_code"]},
        )

    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/mpeg"
    assert audio.content == FAKE_MP3
    assert turn["matched_properties"]
    # The agent was given exactly what the speech service heard.
    with chat.session_factory() as db:
        first = db.query(Message).filter_by(role="customer").first()
        assert first.content == transcript


# ---------------------------------------------------------------------------
# 7. External API failure
# ---------------------------------------------------------------------------

def test_scenario_7a_language_model_down_gives_a_clear_error_and_no_fake_reply(chat, monkeypatch):
    from backend.orchestrator.providers.groq_provider import GroqNetworkError

    monkeypatch.setattr("backend.orchestrator.services.agent_service._PROVIDER_RETRY_DELAY", 0)

    async def down(messages, tools=None, **kwargs):
        raise GroqNetworkError("SECRET upstream text")

    chat.llm.chat_completion = down
    sid = chat.new_session()
    response = chat.client.post("/api/agent/turn", json={"session_id": sid, "message": "hello"})

    assert response.status_code == 502
    assert "SECRET" not in response.text
    assert "matched_properties" not in response.json()
    with chat.session_factory() as db:
        assert db.query(Message).count() == 0  # nothing half-saved


def test_scenario_7b_speech_service_down_gives_clear_errors(chat):
    for exc, expected in ((SarvamTimeoutError("t"), 504), (SarvamAPIError(500, "SECRET"), 502)):
        mock_cls, _ = _mock_sarvam_provider(exc=exc)
        with patch("backend.orchestrator.voice_router.SARVAM_API_KEY", "test-key"), \
             patch("backend.orchestrator.voice_router.SarvamProvider", mock_cls):
            stt = chat.client.post(
                "/api/voice/stt", files={"file": ("a.wav", FAKE_WAV, "audio/wav")})
            tts = chat.client.post("/api/voice/tts", json={"text": "hello", "language_code": "en-IN"})
        assert stt.status_code == tts.status_code == expected
        assert "SECRET" not in stt.text + tts.text


def test_scenario_7c_maps_down_invents_no_amenities(chat, monkeypatch):
    monkeypatch.setattr(
        "backend.orchestrator.services.agent_service.execute_nearby_amenities",
        AsyncMock(return_value={"tool": "nearby_amenities", "error": "mappls_api_error",
                                "failure_kind": "timeout", "message": "The service took too long."}),
    )
    sid = chat.new_session()
    r = chat.turn(sid, "What is near Whitefield?",
                  tool("nearby_amenities", {"location": "Whitefield"}),
                  say("I can't check nearby places right now."))

    payload = chat.tool_payloads(key="mappls_api_error")[0]
    assert "amenities" not in payload
    assert r["matched_properties"] == []
    assert "can't check nearby places" in r["reply"]


def test_scenario_7d_live_listing_failure_never_falls_back_to_demo(chat, monkeypatch):
    _add_whitefield(chat)
    from backend import config
    from backend.orchestrator.services import tool_executor
    from backend.services.inventory import InventoryNetworkError, MockPropertyProvider

    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 3)
    monkeypatch.setattr(config, "LIVE_CACHE_TTL_SECONDS", 0)
    monkeypatch.setattr(tool_executor, "_live_configured", lambda: True)
    monkeypatch.setattr(
        tool_executor, "_create_live_provider",
        lambda: MockPropertyProvider(InventoryNetworkError("SECRET")),
    )
    sid = chat.new_session()
    r = chat.turn(sid, "Show live 99acres listings in Whitefield",
                  tool("search_live_properties", {"location": "Whitefield"}),
                  say("The live service is unavailable right now."))

    payload = chat.tool_payloads(key="live_search_failed")[0]
    assert payload["fallback_used"] is False
    assert "items" not in payload
    assert r["matched_properties"] == [] and r["live_listings"] == []
    assert "SECRET" not in json.dumps(r)


# ---------------------------------------------------------------------------
# 8. Consent refusal
# ---------------------------------------------------------------------------

def test_scenario_8_refused_consent_blocks_the_callback(chat):
    sid = chat.new_session()
    chat.turn(sid, "I'm Dev, 9000000002, you may save my contact details",
              tool("register_lead", {"customer_name": "Dev", "phone": "9000000002", "contact_storage_consent": True}),
              say("Thanks Dev."))
    chat.turn(sid, "No, please don't call me",
              tool("record_consent", {"consent_type": "callback_contact", "granted": False}),
              tool("create_callback_request", {
                  "preferred_contact": "phone_call", "preferred_date": "2027-12-05",
                  "preferred_time": "10:00", "reason": "x"}),
              say("Understood, I will not arrange a call."))

    with chat.session_factory() as db:
        assert db.query(ConsentRecord).filter_by(consent_type="callback_contact").one().granted is False
        assert db.query(CallbackRequest).count() == 0
    assert chat.tool_payloads(key="callback_consent_required")[0]["error"] == "callback_consent_required"


# ---------------------------------------------------------------------------
# 9. Empty search results
# ---------------------------------------------------------------------------

def test_scenario_9_no_matches_means_no_listings_and_an_honest_reply(chat):
    sid = chat.new_session()
    r = chat.turn(
        sid, "5 BHK villa in Whitefield under 10 lakh",
        tool("update_customer_requirements",
             {"location": "Whitefield", "configuration": "5 BHK", "budget_max": "1000000"}),
        tool("search_properties", {}),
        say("I could not find a match. You could raise the budget or try another area."),
    )

    searched = chat.tool_payloads(key="applied_defaults")[0]
    assert searched["total"] == 0 and searched["items"] == []
    assert r["matched_properties"] == []
    assert r["match_summaries"] == {} and r["live_listings"] == []
    assert r["next_action"]["action"] != "show_properties"
    assert "could not find" in r["reply"]
