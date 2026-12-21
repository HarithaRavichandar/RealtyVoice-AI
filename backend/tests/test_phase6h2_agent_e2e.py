# -*- coding: utf-8 -*-
"""Phase 6H.2 mocked E2E integration tests through POST /api/agent/turn."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config
from backend.database import Base
import backend.models  # noqa: F401
from backend.models import CallbackRequest, Conversation, Lead, Message as MessageModel
from backend.orchestrator.services import agent_service, tool_executor
from backend.services.inventory.apish_provider import ApishPropertyProvider
from backend.services.inventory.credits import CreditPolicy
from backend.services.inventory.models import SearchCriteria
from backend.services.inventory.orchestrator import MultiProviderSearch
from backend.services.inventory.portal_adapters import (
    HousingComProvider,
    LocalityCache,
    MagicbricksProvider,
    NoBrokerProvider,
    SquareYardsProvider,
)
from backend.services.inventory.result_cache import LiveResultCache
from backend.services.inventory.sql_ledger import SqlCreditLedger
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F401
from backend.tests.test_unified_five_providers_phase6g1 import _five_provider_handler


def _enable_all_five(
    monkeypatch,
    handler,
    *,
    credits_limit: int,
    cache: LiveResultCache | None = None,
):
    monkeypatch.setattr(tool_executor, "_LIVE_CACHE", cache)
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "live")
    monkeypatch.setattr(config, "LIVE_CREDITS_PER_CONVERSATION", credits_limit)
    monkeypatch.setattr(config, "PROVIDER_99ACRES_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_MAGICBRICKS_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_NOBROKER_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_SQUAREYARDS_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_HOUSING_ENABLED", True)
    monkeypatch.setattr(config, "APISH_API_KEY", "mock-apish-key")
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "mock-scrappa-key")

    transport = httpx.MockTransport(handler)
    sy_cache = LocalityCache()
    hc_cache = LocalityCache()

    monkeypatch.setattr(
        tool_executor,
        "_create_live_provider",
        lambda: ApishPropertyProvider("mock-apish-key", base_url="https://api.99.test", client=httpx.AsyncClient(transport=transport)),
    )
    monkeypatch.setattr(
        tool_executor,
        "_create_magicbricks_provider",
        lambda: MagicbricksProvider("mock-apish-key", base_url="https://api.mb.test", client=httpx.AsyncClient(transport=transport)),
    )
    monkeypatch.setattr(
        tool_executor,
        "_create_nobroker_provider",
        lambda: NoBrokerProvider("mock-apish-key", base_url="https://api.nb.test", client=httpx.AsyncClient(transport=transport)),
    )
    monkeypatch.setattr(
        tool_executor,
        "_create_squareyards_provider",
        lambda: SquareYardsProvider("mock-scrappa-key", base_url="https://api.sy.test", client=httpx.AsyncClient(transport=transport), locality_cache=sy_cache),
    )
    monkeypatch.setattr(
        tool_executor,
        "_create_housing_provider",
        lambda: HousingComProvider("mock-scrappa-key", base_url="https://api.hc.test", client=httpx.AsyncClient(transport=transport), locality_cache=hc_cache),
    )
    return sy_cache, hc_cache


def test_scenario_a_comprehensive_five_provider_conversational_search(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7)

    sid = chat.new_session()
    r = chat.turn(
        sid,
        "I'm looking for a 2 BHK apartment in Whitefield, Bangalore, between 50 lakh and 1.5 crore.",
        tool(
            "search_live_properties",
            {
                "location": "Whitefield, Bangalore",
                "property_type": "apartment",
                "configuration": "2 BHK",
                "min_budget": 5000000,
                "max_budget": 15000000,
            },
        ),
        say("Here are 5 live listings across all 5 portals."),
    )
    assert len(seen) == 7
    hc_calls = [s for s in seen if s["host"] == "api.hc.test"]
    assert all(c["params"]["city"] == "Bengaluru" for c in hc_calls)
    assert hc_calls[1]["params"]["canonical"] == "/in/buy/bengaluru/whitefield-gid/"
    sy_search = [s for s in seen if s["host"] == "api.sy.test" and s["path"].endswith("/search")][0]
    assert sy_search["params"]["locality"] == "777"

    assert r["matched_properties"] == []
    assert len(r["live_listings"]) == 5
    sources = {c["source"] for c in r["live_listings"]}
    assert len(sources) == 5
    assert all(c.get("url") and c.get("fetched_at") for c in r["live_listings"])

    payload = chat.tool_payloads(key="multi_provider")[0]
    assert payload["credits"]["used_this_search"] == 7
    assert payload["credits"]["remaining"] == 0
    assert set(payload["coverage"]["returned_results"]) == {
        "99acres", "magicbricks", "housing", "nobroker", "squareyards"
    }

    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(CallbackRequest).count() == 0


def test_scenario_b_standard_three_credit_deterministic_selection_under_delay(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    base = _five_provider_handler(seen)

    async def delayed_handler(req: httpx.Request) -> httpx.Response:
        if req.url.host in ("api.99.test", "api.nb.test"):
            await asyncio.sleep(0.03)
        return base(req)

    _enable_all_five(monkeypatch, delayed_handler, credits_limit=3)
    sid = chat.new_session()
    r = chat.turn(
        sid,
        "Find 2 BHK apartment in Whitefield, Bangalore between 50 lakh and 1.5 crore.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "property_type": "apartment", "min_budget": 5000000, "max_budget": 15000000}),
        say("Showing listings from the 3 affordable portals."),
    )
    assert len(seen) == 3
    assert {s["host"] for s in seen} == {"api.99.test", "api.mb.test", "api.nb.test"}
    assert len(r["live_listings"]) == 3
    payload = chat.tool_payloads(key="multi_provider")[0]
    assert payload["coverage"]["returned_results"] == ["99acres", "magicbricks", "nobroker"]
    assert payload["coverage"]["skipped_budget"] == ["housing", "squareyards"]
    assert payload["credits"]["used_this_search"] == 3
    assert payload["credits"]["remaining"] == 0


def test_scenario_c_partial_provider_failure(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    overrides = {
        "api.mb.test": lambda req: httpx.Response(200, json={"success": True, "credits_used": 1, "results": [], "total": 0, "page": 1}),
        "api.hc.test": lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("hc timeout", request=req)),
        "api.nb.test": lambda req: httpx.Response(200, text="not-json"),
        "api.sy.test": lambda req: httpx.Response(404, json={"meta": {"billable": False}, "error": {"failure_type": "location_not_found", "message": "x"}, "success": False}),
    }
    _enable_all_five(monkeypatch, _five_provider_handler(seen, overrides=overrides), credits_limit=7)
    sid = chat.new_session()
    r = chat.turn(
        sid,
        "2 BHK in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Found 1 listing from 99acres."),
    )
    assert len(r["live_listings"]) == 1
    payload = chat.tool_payloads(key="multi_provider")[0]
    assert payload["partial"] is True
    assert payload["coverage"]["returned_results"] == ["99acres"]
    assert payload["coverage"]["no_results"] == ["magicbricks"]
    assert set(payload["coverage"]["failed"]) == {"housing", "nobroker", "squareyards"}


def test_scenario_d_cache_reuse_on_exhausted_budget(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    live_cache = LiveResultCache(ttl_seconds=600.0)
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7, cache=live_cache)

    sid = chat.new_session()
    chat.turn(
        sid,
        "2 BHK apartment in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "property_type": "apartment", "min_budget": 5000000, "max_budget": 15000000}),
        say("First search."),
    )
    assert len(seen) == 7

    # Second identical search on exhausted budget (remaining=0) reuses cache at 0 credits
    r2 = chat.turn(
        sid,
        "Show me that 2 BHK apartment search in Whitefield, Bangalore again",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "property_type": "apartment", "min_budget": 5000000, "max_budget": 15000000}),
        say("Cached results."),
    )
    assert len(seen) == 7  # zero new HTTP calls
    assert len(r2["live_listings"]) == 5
    p2 = chat.tool_payloads(key="multi_provider")[0]
    assert p2["credits"]["used_this_search"] == 0
    assert set(p2["coverage"]["cache_served"]) == {"99acres", "magicbricks", "housing", "nobroker", "squareyards"}


def test_scenario_e_f_mode_isolation_and_no_unnecessary_search(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7)

    sid = chat.new_session()
    # F: Greeting & requirement-only update trigger 0 provider calls
    chat.turn(sid, "Hello!", say("Hello! How can I help you today?"))
    chat.turn(
        sid,
        "My budget is up to 1.5 crore",
        tool("update_customer_requirements", {"budget_max": 15000000}),
        say("Noted your budget."),
    )
    assert seen == []

    # E: Live mode blocks hidden demo-only tools if model tries to call them
    chat.turn(
        sid,
        "Show details for property 1",
        tool("get_property_details", {"property_id": 1}),
        say("Live mode is active."),
    )
    assert seen == []
    assert any(p.get("error") == "demo_inventory_disabled" for p in chat.tool_payloads(key="error"))


def test_scenario_g_h_concurrency_cap_and_compaction(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _five_provider_handler(seen), credits_limit=7)

    sid = chat.new_session()
    chat.turn(
        sid,
        "2 BHK apartment in Whitefield, Bangalore",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "property_type": "apartment", "min_budget": 5000000, "max_budget": 15000000}),
        say("Done."),
    )
    # H: Tool audit persisted full items & compaction stayed bounded with coverage
    with chat.session_factory() as db:
        row = db.query(MessageModel).filter(MessageModel.tool_name == "search_live_properties").first()
        assert row is not None and isinstance(row.tool_result, dict)
        assert len(row.tool_result["items"]) == 5
        assert "coverage" in row.tool_result
        compact = agent_service._compact_search_tool_result("search_live_properties", row.tool_result)
        assert len(agent_service._json_content(compact)) <= agent_service.MAX_MODEL_TOOL_PAYLOAD_CHARS
        assert "coverage" in compact and "credits" in compact

    # G: Concurrent MultiProviderSearch calls against one conversation budget never oversubscribe
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    @event.listens_for(engine, "connect")
    def _fk(c, _):
        cur = c.cursor(); cur.execute("PRAGMA foreign_keys=ON"); cur.close()
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with SF() as db:
        conv = Conversation(external_session_id="conc-6h2", channel="browser_text")
        db.add(conv); db.commit(); cid = conv.conversation_id

    async def _conc():
        transport = httpx.MockTransport(_five_provider_handler([]))
        async with httpx.AsyncClient(transport=transport) as client:
            providers = {
                "99acres": ApishPropertyProvider("k", base_url="https://api.99.test", client=client),
                "magicbricks": MagicbricksProvider("k", base_url="https://api.mb.test", client=client),
                "nobroker": NoBrokerProvider("k", base_url="https://api.nb.test", client=client),
            }
            with SF() as db:
                mps = MultiProviderSearch(providers, ledger=SqlCreditLedger(db), policy=CreditPolicy(limit_per_conversation=3))
                c1 = SearchCriteria(location="Whitefield, Bangalore", configuration="2 BHK")
                c2 = SearchCriteria(location="Indiranagar, Bangalore", configuration="2 BHK")
                await asyncio.gather(
                    mps.search(str(cid), c1, request_id="c1"),
                    mps.search(str(cid), c2, request_id="c2"),
                )
                db.commit()
                assert SqlCreditLedger(db).used(str(cid)) <= 3

    asyncio.run(_conc())
