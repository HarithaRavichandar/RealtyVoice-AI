# -*- coding: utf-8 -*-
"""One customer-requested "show more" page per conversation (live search)."""

from __future__ import annotations

from decimal import Decimal

from backend.services.inventory import SearchCriteria
from backend.services.inventory.apish_provider import ApishPropertyProvider
from backend.services.inventory.result_cache import cache_key
from test_default_live_search import live_mode  # noqa: F401  (fixture reuse)
from test_multi_turn_conversations import chat, say, tool  # noqa: F401


def _provider():
    return ApishPropertyProvider(api_key="k", base_url="https://api.api.sh/99acres/v1")


def test_first_page_sends_no_page_parameter_and_page_two_sends_it():
    p = _provider()
    assert "page" not in p.build_params(SearchCriteria(location="Whitefield"))
    assert p.build_params(SearchCriteria(location="Whitefield", page=2))["page"] == "2"


def test_page_is_part_of_the_cache_key():
    a = cache_key("s", SearchCriteria(location="Whitefield"))
    b = cache_key("s", SearchCriteria(location="Whitefield", page=2))
    assert a != b


def test_customer_can_see_one_more_page_once(chat, live_mode):  # noqa: F811
    provider = live_mode()
    sid = chat.new_session()
    args = {"location": "Whitefield", "configuration": "2 BHK"}
    chat.turn(sid, "Find a 2 BHK in Whitefield", tool("search_live_properties", args), say("One."))
    # Deterministic pre-Groq live pagination executes page 2 without calling Groq
    chat.turn(sid, "show me more")
    assert [c.page for c in provider.calls] == [1, 2]
    r = chat.turn(sid, "show me even more")
    assert [c.page for c in provider.calls] == [1, 2]          # no third call
    assert "only one extra" in r["reply"].lower() or "allowed" in r["reply"].lower()


def test_page_two_without_a_first_search_is_refused_without_a_call(chat, live_mode):  # noqa: F811
    provider = live_mode()
    sid = chat.new_session()
    chat.turn(sid, "show me more in Whitefield",
              tool("search_live_properties", {"location": "Whitefield", "page": 2}),
              say("Let me run a search first."))
    assert provider.calls == []
    assert chat.tool_payloads(key="live_page_without_search")


def test_extra_page_still_counts_against_the_conversation_credit_cap(chat, live_mode, monkeypatch):  # noqa: F811
    from backend import config
    from backend.models import Conversation, Message as MessageModel

    provider = live_mode()
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 1)
    monkeypatch.setattr(config, "LIVE_CACHE_TTL_SECONDS", 0)
    sid = chat.new_session()
    args = {"location": "Whitefield"}
    chat.turn(sid, "Find a flat in Whitefield", tool("search_live_properties", args), say("One."))
    chat.turn(sid, "show me more")
    assert [c.page for c in provider.calls] == [1]
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        rows = (
            db.query(MessageModel.tool_result)
            .filter(
                MessageModel.conversation_id == conv.conversation_id,
                MessageModel.tool_name == "search_live_properties",
            )
            .all()
        )
        assert any(isinstance(r, dict) and r.get("error") == "live_credit_limit_reached" for (r,) in rows)


def test_price_display_is_formatted_in_code_and_raw_rupees_are_not_sent():
    from backend.orchestrator.services.tool_executor import _live_item, format_inr

    assert format_inr(15600000) == "\u20b91.56 Cr"
    assert format_inr(14600000) == "\u20b91.46 Cr"
    assert format_inr(10000000) == "\u20b91 Cr"
    assert format_inr(4500000) == "\u20b945 lakh"
    assert format_inr(85000) == "\u20b985,000"
    assert format_inr(None) is None and format_inr(0) is None and format_inr(True) is None
    item = _live_item({"ref": {"external_id": "1"}, "price": 15600000, "price_max": 16170000})
    assert item["price_display"] == "\u20b91.56 Cr to \u20b91.62 Cr"
    assert "price" not in item and "price_max" not in item


def test_new_launch_item_withholds_floor_and_states_status_from_tags():
    from backend.orchestrator.services.tool_executor import _live_item

    new = _live_item({
        "ref": {"external_id": "1"}, "price": 14600000, "price_text": "1.46 Cr",
        "floor": "1", "total_floors": 30, "ownership": "Freehold",
        "transaction": "new", "tags": ["FEATURED", "UNDER CONSTRUCTION", "RERA"],
    })
    assert "floor" not in new and "total_floors" not in new
    assert new["construction_status"] == "Under construction"
    assert new["price_text"] == "1.46 Cr" and "Base price" in new["price_note"]
    assert new["ownership"] == "Freehold"  # a field the source states: kept

    resale = _live_item({
        "ref": {"external_id": "2"}, "floor": "3", "total_floors": 10,
        "transaction": "resale", "tags": ["FEATURED"],
    })
    assert resale["floor"] == "3" and resale["total_floors"] == 10
    assert "construction_status" not in resale and "price_note" not in resale


def test_the_card_keeps_the_price_text_and_gets_the_status():
    from backend.orchestrator.router import _collect_live_listings
    from backend.orchestrator.services.tool_executor import _live_item

    item = _live_item({
        "ref": {"external_id": "1"}, "price": 14600000, "price_text": "1.46 Cr",
        "transaction": "new", "tags": ["UNDER CONSTRUCTION"],
    })
    (card,) = _collect_live_listings(
        [{"result": {"inventory": "live", "items": [item]}}]
    )
    assert card.price_text == "1.46 Cr"
    assert card.construction_status == "Under construction"
    assert card.price_note


def test_groq_usage_is_logged_without_content(caplog):
    import logging
    from types import SimpleNamespace

    from backend.orchestrator.providers.groq_provider import GroqProvider

    caplog.set_level(logging.INFO)
    response = SimpleNamespace(headers={"x-ratelimit-remaining-tokens": "1234",
                                        "x-ratelimit-remaining-requests": "900"})
    data = {"usage": {"prompt_tokens": 7000, "completion_tokens": 50,
                      "prompt_tokens_details": {"cached_tokens": 6000}},
            "choices": [{"message": {"content": "secret customer words"}}]}
    GroqProvider._log_usage(response, data)
    text = caplog.text
    assert "prompt=7000" in text and "cached=6000" in text
    assert "remaining_tokens_this_minute=1234" in text
    assert "secret customer words" not in text


def test_live_mode_hides_demo_only_tools_from_the_model():
    from backend.orchestrator.services.agent_service import _LIVE_HIDDEN_TOOLS

    assert _LIVE_HIDDEN_TOOLS == {"search_properties", "recommend_properties", "get_property_details"}


def test_tool_schemas_are_compacted_without_losing_meaning():
    import json

    from backend.orchestrator.providers.groq_provider import GroqProvider, compact_schema
    from backend.orchestrator.services.provider_tools import get_provider_tool_definitions

    for tool in get_provider_tool_definitions():
        original = tool.parameters
        sent = GroqProvider._serialize_tool(tool)["function"]["parameters"]
        text = json.dumps(sent)
        assert '"title"' not in text and '"default": null' not in text
        assert set(sent.get("properties", {})) == set(original.get("properties", {}))
        assert sent.get("required") == original.get("required")
        assert len(text) < len(json.dumps(original))
        for name, prop in original.get("properties", {}).items():
            if "description" in prop:
                assert sent["properties"][name]["description"] == prop["description"]
    # a property that is literally called "title" is kept
    kept = compact_schema({"type": "object", "title": "X",
                           "properties": {"title": {"type": "string", "title": "T"}}})
    assert "title" in kept["properties"] and "title" not in kept
    assert kept["properties"]["title"] == {"type": "string"}


import pytest


@pytest.mark.parametrize("text", [
    "show me more", "Show more", "can you show me more options", "any more?",
    "more results please", "next page", "see more listings", "give me more flats",
])
def test_more_results_requests_are_recognised(text):
    from backend.services.inventory.search_mode import is_more_results_request

    assert is_more_results_request(text)


@pytest.mark.parametrize("text", [
    "2 BHK in Whitefield", "I need more bedrooms", "what is RERA", "show me the price",
    "hospitals near Whitefield", "",
])
def test_other_messages_are_not_more_results_requests(text):
    from backend.services.inventory.search_mode import is_more_results_request

    assert not is_more_results_request(text)


def test_show_more_is_forced_when_the_model_answers_without_searching(chat, live_mode):  # noqa: F811
    provider = live_mode()
    sid = chat.new_session()
    args = {"location": "Whitefield", "configuration": "2 BHK"}
    chat.turn(sid, "Find a 2 BHK in Whitefield", tool("search_live_properties", args), say("One."))
    # Deterministic pre-Groq pagination executes page 2 directly without relying on the model.
    chat.turn(sid, "show me more")
    assert [c.page for c in provider.calls] == [1, 2]


def test_show_more_never_ends_with_an_unsearched_claim(chat, live_mode, monkeypatch):  # noqa: F811
    from backend import config

    provider = live_mode()
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 1)
    sid = chat.new_session()
    args = {"location": "Whitefield", "configuration": "2 BHK"}
    chat.turn(sid, "Find a 2 BHK in Whitefield", tool("search_live_properties", args), say("One."))
    r = chat.turn(sid, "show me more")
    assert [c.page for c in provider.calls] == [1]
    assert "credit" in r["reply"].lower() or "limit" in r["reply"].lower()
