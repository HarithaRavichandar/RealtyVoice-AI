# -*- coding: utf-8 -*-
"""Live search is the default; the demo dataset is explicit-only.

Real HTTP (TestClient), the real agent loop and tool executor, an in-memory
database, a scripted model and a mocked live provider. No paid API calls.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import func

from backend import config
from backend.models.property import Property
from backend.orchestrator.services import tool_executor
from backend.orchestrator.services.agent_service import NO_SEARCH_REPLY
from backend.services.inventory import (
    Inventory,
    InventoryNetworkError,
    MockPropertyProvider,
    NormalizedProperty,
    ProviderResult,
    SourceRef,
)
from backend.services.inventory.models import RecordKind
from backend.services.inventory.normalize import APISH_SOURCE, APISH_SOURCE_LABEL
from backend.services.inventory.search_mode import (
    customer_asked_for_demo,
    is_property_search_intent,
    search_mode,
)
from test_multi_turn_conversations import chat, say, tool  # noqa: F401  (fixture reuse)
from test_e2e_scenarios import _add_whitefield


@pytest.fixture
def live_mode(monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "live")
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 3)
    monkeypatch.setattr(config, "LIVE_CACHE_TTL_SECONDS", 0)
    monkeypatch.setattr(tool_executor, "_live_configured", lambda: True)

    def use(outcome=None):
        listing = NormalizedProperty(
            ref=SourceRef(APISH_SOURCE, RecordKind.PROPERTY, "L1"),
            inventory=Inventory.LIVE, source_label=APISH_SOURCE_LABEL,
            title="2 BHK in Whitefield", bedrooms=2, locality="Whitefield",
            url="https://example.test/l1",
        )
        provider = MockPropertyProvider(outcome or ProviderResult(
            source=APISH_SOURCE, inventory=Inventory.LIVE, credits_used=1,
            listings=(listing,)))
        monkeypatch.setattr(tool_executor, "_create_live_provider", lambda: provider)
        return provider

    return use


def _demo_rows(chat):
    with chat.session_factory() as db:
        return db.query(func.count(Property.property_id)).scalar()


# ---------------------------------------------------------------- intent rules

@pytest.mark.parametrize("text", [
    "I'm looking for a 2 BHK in Whitefield.",
    "Find an apartment in Chennai under ₹80 lakh.",
    "Show me properties near Electronic City.",
    "Can you suggest some 3 BHK apartments in Bengaluru?",
    "2 BHK in Whitefield",
])
def test_ordinary_search_language_is_a_search_without_the_word_live(text):
    assert is_property_search_intent(text)
    assert "live" not in text.lower() and "99acres" not in text.lower()


@pytest.mark.parametrize("text", [
    "What is a home loan?", "Explain RERA.", "hello",
    "what documents are needed to buy a flat",
])
def test_general_questions_are_not_searches(text):
    assert not is_property_search_intent(text)


def test_requirement_change_after_a_search_is_a_new_search():
    assert is_property_search_intent("make it 3 BHK", prior_live_search=True)
    assert not is_property_search_intent("make it 3 BHK", prior_live_search=False)


def test_demo_requests_are_recognised():
    assert customer_asked_for_demo("show me sample properties in Pune")
    assert customer_asked_for_demo("use the demo dataset")
    assert not customer_asked_for_demo("find a 2 BHK in Pune")


def test_default_mode_is_live_and_invalid_values_are_rejected(monkeypatch):
    import importlib

    monkeypatch.delenv("PROPERTY_SEARCH_MODE", raising=False)
    importlib.reload(config)
    assert config.PROPERTY_SEARCH_MODE == "live"
    monkeypatch.setenv("PROPERTY_SEARCH_MODE", "everything")
    with pytest.raises(ValueError):
        importlib.reload(config)
    monkeypatch.setenv("PROPERTY_SEARCH_MODE", "demo")
    importlib.reload(config)  # leave the suite in demo mode, as conftest sets it
    assert search_mode() == "demo"


# ------------------------------------------------------------- routing in chat

def test_plain_property_request_runs_a_live_search(chat, live_mode):
    provider = live_mode()
    sid = chat.new_session()
    r = chat.turn(sid, "I'm looking for a 2 BHK in Whitefield.",
                  tool("search_live_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
                  say("I found one listing."))
    assert len(provider.calls) == 1
    assert [x["listing_id"] for x in r["live_listings"]] == ["L1"]


def test_model_picking_the_demo_tool_is_redirected_to_live(chat, live_mode):
    _add_whitefield(chat)
    provider = live_mode()
    before = _demo_rows(chat)
    sid = chat.new_session()
    r = chat.turn(sid, "Find a 2 BHK in Whitefield.",
                  tool("search_properties", {"location": "Whitefield", "configuration": "2 BHK",
                                              "availability": "Ready to Move"}),
                  say("Here is what I found."))
    assert len(provider.calls) == 1
    assert provider.calls[0].location == "Whitefield"
    assert r["matched_properties"] == []          # no demo rows surfaced
    assert [x["listing_id"] for x in r["live_listings"]] == ["L1"]
    assert chat.tool_payloads(key="live")[0]["inventory"] == "live"
    assert _demo_rows(chat) == before             # static data untouched


def test_non_property_question_calls_no_property_api(chat, live_mode):
    provider = live_mode()
    sid = chat.new_session()
    r = chat.turn(sid, "What is a home loan?", say("A home loan is money you borrow to buy a home."))
    assert provider.calls == [] and r["live_listings"] == []


def test_skipped_search_is_corrected_before_answering(chat, live_mode):
    provider = live_mode()
    sid = chat.new_session()
    r = chat.turn(sid, "Show me properties near Electronic City.",
                  say("Sure, there are great 2 BHKs at 50 lakh."),      # no search: rejected
                  tool("search_live_properties", {"location": "Electronic City"}),
                  say("I found one listing."))
    assert len(provider.calls) == 1
    assert "50 lakh" not in r["reply"]


def test_repeated_skip_never_lets_an_unsearched_answer_stand(chat, live_mode):
    provider = live_mode()
    sid = chat.new_session()
    r = chat.turn(sid, "Show me properties near Electronic City.",
                  say("Sure, there are great 2 BHKs at 50 lakh."),
                  say("Yes, 2 BHKs at 50 lakh are available."))
    assert provider.calls == [] and r["reply"] == NO_SEARCH_REPLY


def test_clarifying_question_is_allowed_when_no_place_is_given(chat, live_mode):
    provider = live_mode()
    sid = chat.new_session()
    r = chat.turn(sid, "I want to buy a flat", say("Which area are you interested in?"))
    assert provider.calls == [] and "Which area" in r["reply"]


def test_requirement_change_triggers_a_new_search(chat, live_mode):
    provider = live_mode()
    sid = chat.new_session()
    chat.turn(sid, "Find a 2 BHK in Whitefield",
              tool("search_live_properties", {"location": "Whitefield", "configuration": "2 BHK"}),
              say("One option."))
    chat.turn(sid, "make it 3 BHK in Whitefield",
              say("There are 3 BHKs."),                                  # skipped: corrected
              tool("search_live_properties", {"location": "Whitefield", "configuration": "3 BHK"}),
              say("One 3 BHK option."))
    assert [c.configuration for c in provider.calls] == ["2 BHK", "3 BHK"]


# ------------------------------------------------------ static-data isolation

def test_live_failure_does_not_fall_back_to_demo_data(chat, live_mode):
    _add_whitefield(chat)
    live_mode(InventoryNetworkError("SECRET"))
    sid = chat.new_session()
    r = chat.turn(sid, "Find a 2 BHK in Whitefield",
                  tool("search_live_properties", {"location": "Whitefield"}),
                  say("The live service is unavailable right now."))
    payload = chat.tool_payloads(key="live_search_failed")[0]
    assert payload["fallback_used"] is False and "items" not in payload
    assert r["matched_properties"] == [] and r["live_listings"] == []
    assert "SECRET" not in json.dumps(r)


def test_demo_only_tools_are_withheld_in_live_mode(chat, live_mode):
    ids = _add_whitefield(chat)
    live_mode()
    sid = chat.new_session()
    r = chat.turn(sid, "Compare these two properties",
                  tool("get_property_details", {"property_id": ids["W1"]}),
                  say("I can't open sample records here."))
    payload = chat.tool_payloads(key="demo_inventory_disabled")[0]
    assert payload["error"] == "demo_inventory_disabled"
    assert r["matched_properties"] == []


def test_explicit_demo_request_still_reaches_the_static_data(chat, live_mode):
    _add_whitefield(chat)
    provider = live_mode()
    sid = chat.new_session()
    r = chat.turn(sid, "Show me sample properties in Whitefield",
                  tool("search_properties", {"location": "whitefield"}),
                  say("These are sample properties from the demonstration dataset, "
                      "not verified live listings."))
    assert provider.calls == []
    assert len(r["matched_properties"]) == 3 and r["live_listings"] == []


def test_demo_request_stays_active_for_follow_ups(chat, live_mode):
    ids = _add_whitefield(chat)
    live_mode()
    sid = chat.new_session()
    chat.turn(sid, "Show me sample properties in Whitefield",
              tool("search_properties", {"location": "whitefield"}), say("Sample list."))
    r = chat.turn(sid, "Tell me more about the first one",
                  tool("get_property_details", {"property_id": ids["W1"]}), say("Details."))
    assert chat.tool_payloads(key="demo_inventory_disabled") == []


def test_demo_mode_configuration_uses_static_data(chat, monkeypatch):
    _add_whitefield(chat)
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()
    r = chat.turn(sid, "Find a 2 BHK in Whitefield",
                  tool("search_properties", {"location": "whitefield"}), say("Demo list."))
    assert len(r["matched_properties"]) == 3
