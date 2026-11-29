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
    chat.turn(sid, "show me more", tool("search_live_properties", {**args, "page": 2}), say("More."))
    assert [c.page for c in provider.calls] == [1, 2]
    r = chat.turn(sid, "show me even more", tool("search_live_properties", {**args, "page": 2}),
                  say("That is all I can show."))
    assert [c.page for c in provider.calls] == [1, 2]          # no third call
    assert chat.tool_payloads(key="live_more_pages_limit")[0]["error"] == "live_more_pages_limit"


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

    provider = live_mode()
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", 1)
    sid = chat.new_session()
    args = {"location": "Whitefield"}
    chat.turn(sid, "Find a flat in Whitefield", tool("search_live_properties", args), say("One."))
    chat.turn(sid, "show me more", tool("search_live_properties", {**args, "page": 2}), say("Limit."))
    assert [c.page for c in provider.calls] == [1]
    assert chat.tool_payloads(key="live_credit_limit_reached")
