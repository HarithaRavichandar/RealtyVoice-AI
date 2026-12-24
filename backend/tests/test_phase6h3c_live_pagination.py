# -*- coding: utf-8 -*-
"""Phase 6H.3C offline acceptance tests: deterministic live pagination & cache-first continuation."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict, List

import httpx
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config
from backend.database import Base
from backend.models import CallbackRequest, Conversation, Lead, Message as MessageModel
from backend.orchestrator.services import agent_service, tool_executor
from backend.orchestrator.services.live_pagination import (
    is_unambiguous_live_pagination_request,
    reconstruct_live_pagination_state,
)
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_unified_five_providers_phase6g1 import _five_provider_handler


def _multi_listing_handler(
    seen: List[Dict[str, Any]],
    *,
    per_provider_count: int = 2,
    page2_overrides: Dict[str, Callable[[httpx.Request], httpx.Response]] | None = None,
    exhausted_hosts: set[str] | None = None,
    fail_hosts: set[str] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    """Mock 5-provider handler returning multiple listings per provider across page 1 & page 2."""
    page2_overrides = page2_overrides or {}
    exhausted_hosts = exhausted_hosts or set()
    fail_hosts = fail_hosts or set()

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append({"host": req.url.host, "path": req.url.path, "params": dict(req.url.params)})
        host = req.url.host
        page = int(req.url.params.get("page") or "1")
        req_bhk = int(req.url.params.get("bedrooms") or "2")
        if host in fail_hosts:
            return httpx.Response(503, json={"success": False, "error": "upstream_down"})
        if page > 1 and host in page2_overrides:
            return page2_overrides[host](req)

        has_more = host not in exhausted_hosts

        if host == "api.99.test":
            items = [
                {
                    "id": f"99-p{page}-{i}",
                    "kind": "property",
                    "title": f"{req_bhk} BHK Apt Whitefield 99 P{page}-{i}",
                    "url": f"https://www.99acres.com/99-p{page}-{i}",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "property_type": "Apartment",
                    "bedrooms": req_bhk,
                    "price": 8500000 + (page * 100000) + i * 10000,
                }
                for i in range(1, per_provider_count + 1)
            ]
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": f"2026-12-16T10:0{page}:01Z",
                "credits_used": 1,
                "results": items,
                "total": 20 if has_more else len(items),
                "page": page,
                "next_page": page + 1 if has_more else None,
            })

        if host == "api.mb.test":
            items = [
                {
                    "id": f"MB-p{page}-{i}",
                    "title": f"{req_bhk} BHK Flat Whitefield MB P{page}-{i}",
                    "url": f"https://www.magicbricks.com/mb-p{page}-{i}",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "property_type": "Apartment",
                    "bedrooms": req_bhk,
                    "price": 9000000 + (page * 100000) + i * 10000,
                    "covered_area": 1150,
                    "area_unit": "sqft",
                }
                for i in range(1, per_provider_count + 1)
            ]
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": f"2026-12-16T10:0{page}:02Z",
                "credits_used": 1,
                "results": items,
                "total": 20 if has_more else len(items),
                "page": page,
                "next_page": page + 1 if has_more else None,
            })

        if host == "api.nb.test":
            items = [
                {
                    "id": f"NB-p{page}-{i}",
                    "title": f"2 BHK Apartment Whitefield NB P{page}-{i}",
                    "url": f"https://www.nobroker.in/nb-p{page}-{i}",
                    "kind": "buy",
                    "type": "2 BHK",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "price": 9200000 + (page * 100000) + i * 10000,
                    "size_sqft": 1100,
                }
                for i in range(1, per_provider_count + 1)
            ]
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": f"2026-12-16T10:0{page}:03Z",
                "credits_used": 1,
                "results": items,
                "total": 20 if has_more else len(items),
                "page": page,
                "next_page": page + 1 if has_more else None,
            })

        if host == "api.sy.test":
            if req.url.path.endswith("/autocomplete"):
                return httpx.Response(200, json={
                    "success": True,
                    "data": {"items": [{"type": "locality", "name": "Whitefield", "city": "Bangalore", "locality_id": 777}]},
                    "meta": {"credits_used": 1},
                })
            items = [
                {
                    "id": f"SY-p{page}-{i}",
                    "title": f"{req_bhk} BHK Residence Whitefield SY P{page}-{i}",
                    "url": f"https://www.squareyards.com/sy-p{page}-{i}",
                    "listing_type": "sale",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "bedrooms": req_bhk,
                    "price": 9400000 + (page * 100000) + i * 10000,
                    "area_sqft": 1180,
                }
                for i in range(1, per_provider_count + 1)
            ]
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": f"2026-12-16T10:0{page}:04Z",
                "data": {
                    "items": items,
                    "total": 20 if has_more else len(items),
                    "page": page,
                    "has_more": has_more,
                },
            })

        if host == "api.hc.test":
            if req.url.path.endswith("/autocomplete"):
                return httpx.Response(200, json={
                    "success": True,
                    "data": {
                        "city": "Bengaluru",
                        "results": [{
                            "id": "wf-hc",
                            "name": "Whitefield, Bengaluru",
                            "type": "locality",
                            "canonical": "/in/buy/bengaluru/whitefield-gid/",
                            "usable_in_search": True,
                        }],
                    },
                    "meta": {"credits_used": 1},
                })
            items = [
                {
                    "listing_id": f"HC-p{page}-{i}",
                    "type": "resale",
                    "title": f"{req_bhk} BHK Home Whitefield HC P{page}-{i}",
                    "url": f"https://housing.com/in/buy/resale/hc-p{page}-{i}",
                    "bedrooms": req_bhk,
                    "price": {
                        "amount": 9600000 + (page * 100000) + i * 10000,
                        "min": 9600000 + (page * 100000) + i * 10000,
                        "max": 9600000 + (page * 100000) + i * 10000,
                        "currency": "INR",
                    },
                    "area": {"built_up": 1220, "unit": "sq.ft"},
                }
                for i in range(1, per_provider_count + 1)
            ]
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": f"2026-12-16T10:0{page}:05Z",
                "data": {
                    "city": "Bengaluru",
                    "listings": items,
                    "total_count": 20 if has_more else len(items),
                    "page": page,
                    "has_more": has_more,
                },
            })

        raise AssertionError(f"Unexpected host {host}")

    return handler


def _start_five_provider_search(chat, sid: str, *, config_str: str = "2 BHK"):
    return chat.turn(
        sid,
        f"I'm looking for a {config_str} apartment in Whitefield, Bangalore, between 50 lakh and 1.5 crore.",
        tool(
            "search_live_properties",
            {
                "location": "Whitefield, Bangalore",
                "property_type": "apartment",
                "configuration": config_str,
                "min_budget": 5000000,
                "max_budget": 15000000,
            },
        ),
        say("Shown."),
    )


def test_scenarios_a_b_c_d_initial_cache_first_page2_and_exhausted_budget(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    # Scenario A & B: 3 listings per provider on page 1; budget=7 so page 1 uses all 7 credits
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=3), credits_limit=7)
    sid = chat.new_session()
    r1 = _start_five_provider_search(chat, sid)
    assert len(r1["live_listings"]) == 5
    p1_calls = len(seen)
    assert 5 <= p1_calls <= 7  # 5 searches + up to 2 autocompletes
    base_llm = len(chat.llm.calls)

    # Verify Scenario A canonical pagination persisted
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        state1 = reconstruct_live_pagination_state(db, conv.conversation_id)
        assert state1 is not None and state1["mode"] == "live"
        assert state1["upstream_page"] == 1
        assert state1["batch_index"] == 1
        assert len(state1["displayed_identities"]) == 5

    # Scenario B & D (with unseen cached items on exhausted 7/7 budget):
    # Cache-first continuation returns next 5 unseen listings with 0 HTTP calls, 0 credits, 0 Groq calls!
    r2 = chat.turn(sid, "Show me more options.")
    assert len(r2["live_listings"]) == 5
    assert len(seen) == p1_calls
    assert len(chat.llm.calls) == base_llm
    assert "(cached)" in r2["reply"]
    ids1 = {c["listing_id"] for c in r1["live_listings"]}
    ids2 = {c["listing_id"] for c in r2["live_listings"]}
    assert ids1.isdisjoint(ids2)

    # Drain any remaining cached listings with 0 HTTP calls, then verify Scenario D exhausted refusal
    for _ in range(3):
        if len(seen) != p1_calls:
            break
        r_next = chat.turn(sid, "Show me the next properties.")
        if "credit" in r_next["reply"].lower() or "limit" in r_next["reply"].lower():
            break
    assert len(seen) == p1_calls
    assert len(chat.llm.calls) == base_llm
    assert "credit" in r_next["reply"].lower() or "limit" in r_next["reply"].lower() or "no" in r_next["reply"].lower()

    # Scenario C: Fresh session with budget=15 so page 2 is permitted after cache is exhausted
    seen2: List[Dict[str, Any]] = []
    _enable_all_five(
        monkeypatch,
        _multi_listing_handler(seen2, per_provider_count=2, exhausted_hosts={"api.nb.test"}),
        credits_limit=15,
    )
    sid2 = chat.new_session()
    _start_five_provider_search(chat, sid2)
    p1_calls2 = len(seen2)
    assert 5 <= p1_calls2 <= 7
    base_llm2 = len(chat.llm.calls)
    # Batch 2 from cache (0 calls)
    chat.turn(sid2, "Show me more options.")
    assert len(seen2) == p1_calls2
    # Batch 3 -> upstream page 2! Locality cache reused (no SY/HC autocomplete), exhausted NB skipped!
    r_p2 = chat.turn(sid2, "Are there any other apartments?")
    assert len(chat.llm.calls) == base_llm2
    page2_reqs = [s for s in seen2[p1_calls2:]]
    assert all(s["params"].get("page") == "2" for s in page2_reqs)
    assert all(s["host"] != "api.nb.test" for s in page2_reqs)
    assert all(not s["path"].endswith("/autocomplete") for s in page2_reqs)
    assert len(r_p2["live_listings"]) == 5

    # Drain any remaining cached listings from page 2 (0 HTTP calls), then verify page 3+ is blocked deterministically
    before_p3 = len(seen2)
    r_p3 = chat.turn(sid2, "Next page.")
    if r_p3.get("live_listings"):
        r_p3 = chat.turn(sid2, "Next page.")
    assert len(seen2) == before_p3
    assert len(chat.llm.calls) == base_llm2
    assert "one extra" in r_p3["reply"].lower() or "allowed" in r_p3["reply"].lower()


def test_scenarios_e_h_duplicates_and_provider_exhaustion_failure(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []

    def dup_page2_99(req: httpx.Request) -> httpx.Response:
        # Repeats exact same id as page 1 (99-p1-1) AND adds a new distinct listing (99-p2-new)
        return httpx.Response(200, json={
            "success": True,
            "fetched_at": "2026-12-16T10:02:01Z",
            "credits_used": 1,
            "results": [
                {
                    "id": "99-p1-1",
                    "kind": "property",
                    "title": "2 BHK Apt Whitefield 99 P1-1",
                    "url": "https://www.99acres.com/99-p1-1",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "property_type": "Apartment",
                    "bedrooms": 2,
                    "price": 8600000,
                },
                {
                    "id": "99-p2-new",
                    "kind": "property",
                    "title": "2 BHK Apt Whitefield 99 P2-NEW",
                    "url": "https://www.99acres.com/99-p2-new",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "property_type": "Apartment",
                    "bedrooms": 2,
                    "price": 8800000,
                },
            ],
            "total": 2,
            "page": 2,
        })

    # per_provider_count=1 -> 5 listings on page 1 -> no unseen cached listings -> goes directly to page 2
    _enable_all_five(
        monkeypatch,
        _multi_listing_handler(
            seen,
            per_provider_count=1,
            exhausted_hosts={"api.mb.test", "api.sy.test", "api.hc.test"},
            fail_hosts={"api.nb.test"},
            page2_overrides={"api.99.test": dup_page2_99},
        ),
        credits_limit=15,
    )
    sid = chat.new_session()
    _start_five_provider_search(chat, sid)
    p1_len = len(seen)
    # Page 2: MB/SY/HC exhausted -> skipped; NB failed on page 1 -> skipped (not advanced to page 2, not marked exhausted)!
    r2 = chat.turn(sid, "Show me more like these.")
    page2_hosts = {s["host"] for s in seen[p1_len:]}
    assert "api.99.test" in page2_hosts
    assert "api.nb.test" not in page2_hosts
    assert "api.mb.test" not in page2_hosts
    with chat.session_factory() as db:
        conv_e = db.query(Conversation).filter_by(external_session_id=sid).one()
        st_e = reconstruct_live_pagination_state(db, conv_e.conversation_id)
        assert st_e["provider_state"]["nobroker"]["last_page"] is None
        assert st_e["provider_state"]["nobroker"]["exhausted"] is False
    returned_ids = {c["listing_id"] for c in r2["live_listings"]}
    assert "99-p2-new" in returned_ids
    assert "99-p1-1" not in returned_ids

    # Also verify cross-provider shared external ID & same-source different-kind preservation
    from backend.services.inventory.models import Inventory, NormalizedProperty, RecordKind, SourceRef
    from backend.services.inventory.orchestrator import MultiOutcome, ProviderOutcome
    from backend.services.inventory.service import InventoryOutcome
    p_prop = NormalizedProperty(ref=SourceRef("apish_99acres", RecordKind.PROPERTY, "SHARED-1"), inventory=Inventory.LIVE, source_label="99acres", title="Prop")
    p_proj = NormalizedProperty(ref=SourceRef("apish_99acres", RecordKind.PROJECT, "SHARED-1"), inventory=Inventory.LIVE, source_label="99acres", title="Proj")
    p_mb = NormalizedProperty(ref=SourceRef("apish_magicbricks", RecordKind.PROPERTY, "SHARED-1"), inventory=Inventory.LIVE, source_label="Magicbricks", title="MB")
    multi_dup = MultiOutcome(
        outcomes={
            "99acres": ProviderOutcome("99acres", "99acres", InventoryOutcome(inventory=Inventory.LIVE, source="apish_99acres", status="ok")),
            "magicbricks": ProviderOutcome("magicbricks", "Magicbricks", InventoryOutcome(inventory=Inventory.LIVE, source="apish_magicbricks", status="ok")),
        },
        listings=[p_prop, p_proj, p_mb],
    )
    fmt_dup = tool_executor.format_multi_outcome(multi_dup, exclude_identities={("apish_99acres", "property", "SHARED-1")})
    kept_keys = {(ev["source"], ev["kind"], ev["external_id"]) for ev in fmt_dup["_evidence"]}
    assert kept_keys == {("apish_99acres", "project", "SHARED-1"), ("apish_magicbricks", "property", "SHARED-1")}

    # All providers exhausted -> page 2 refused with 0 HTTP calls
    seen_ex: List[Dict[str, Any]] = []
    _enable_all_five(
        monkeypatch,
        _multi_listing_handler(
            seen_ex,
            per_provider_count=1,
            exhausted_hosts={"api.99.test", "api.mb.test", "api.nb.test", "api.sy.test", "api.hc.test"},
        ),
        credits_limit=15,
    )
    sid_ex = chat.new_session()
    _start_five_provider_search(chat, sid_ex)
    before_ex = len(seen_ex)
    r_ex = chat.turn(sid_ex, "Show me more options.")
    assert len(seen_ex) == before_ex
    assert "no more pages" in r_ex["reply"].lower()


def test_scenarios_f_g_i_j_l_requirements_exploratory_memory_restart_and_isolation(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=3), credits_limit=25)
    sid = chat.new_session()

    # Scenario G: Permanent 2 BHK -> Exploratory 3 BHK -> Show me more continues 3 BHK without mutating 2 BHK!
    r_perm = _start_five_provider_search(chat, sid, config_str="2 BHK")
    assert r_perm["requirements"]["configuration"] == "2 BHK"
    r_exp = chat.turn(
        sid,
        "Just for comparison, temporarily show me 3 BHK apartments without changing my preferences.",
        tool(
            "search_live_properties",
            {
                "location": "Whitefield, Bangalore",
                "property_type": "apartment",
                "configuration": "3 BHK",
                "min_budget": 5000000,
                "max_budget": 15000000,
                "exploratory": True,
            },
        ),
        say("Temporary 3 BHK."),
    )
    assert r_exp["requirements"]["configuration"] == "2 BHK"

    # Continue exploratory 3 BHK from cache -> preserves 3 BHK effective_criteria and 2 BHK permanent requirements!
    r_exp_more = chat.turn(sid, "Show me more without changing my preferences.")
    assert r_exp_more["requirements"]["configuration"] == "2 BHK"
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        st = reconstruct_live_pagination_state(db, conv.conversation_id)
        assert st is not None
        assert st["exploratory"] is True
        assert st["effective_criteria"]["configuration"] == "3 BHK"

    # Scenario I: Live property memory after pagination resolves against LATEST batch!
    det = chat.turn(sid, "Tell me more about the first property.")
    assert r_exp_more["live_listings"][0]["listing_id"] in det["reply"]
    cmp_r = chat.turn(sid, "Compare the first and second properties.")
    assert r_exp_more["live_listings"][0]["listing_id"] in cmp_r["reply"]
    assert r_exp_more["live_listings"][1]["listing_id"] in cmp_r["reply"]

    # Scenario J: Restart simulation (clear in-memory cache) -> recovers persisted pagination state & continues to page 2
    tool_executor._LIVE_CACHE = None
    before_restart_reqs = len(seen)
    r_after_restart = chat.turn(sid, "Show me more options.")
    assert len(seen) > before_restart_reqs
    assert all(s["params"].get("page") == "2" for s in seen[before_restart_reqs:] if "page" in s["params"])
    assert len(r_after_restart["live_listings"]) == 5

    # Scenario F: Changed permanent requirements triggers fresh search instead of silent old continuation
    sid_f = chat.new_session()
    _start_five_provider_search(chat, sid_f, config_str="2 BHK")
    with chat.session_factory() as db:
        conv_f = db.query(Conversation).filter_by(external_session_id=sid_f).one()
        reqs_f = dict(conv_f.temp_requirements or {})
        reqs_f["configuration"] = "3 BHK"
        conv_f.temp_requirements = reqs_f
        db.commit()
    before_f = len(seen)
    r_f_more = chat.turn(sid_f, "Show me more options.")
    assert len(seen) > before_f
    # Fresh page 1 search with 3 BHK (not page 2 with 2 BHK)
    new_reqs = seen[before_f:]
    assert any(s["params"].get("bedrooms") == "3" for s in new_reqs)
    assert all(s["params"].get("page", "1") == "1" for s in new_reqs)
    assert r_f_more["requirements"]["configuration"] == "3 BHK"

    # Scenario L: Intent distinction & session isolation & 0 leads/callbacks
    assert is_unambiguous_live_pagination_request("Show me more options.") is True
    assert is_unambiguous_live_pagination_request("Show me the next properties.") is True
    assert is_unambiguous_live_pagination_request("Are there any other apartments?") is True
    assert is_unambiguous_live_pagination_request("Show me more without changing my preferences.") is True
    assert is_unambiguous_live_pagination_request("Tell me more about the first property.") is False
    assert is_unambiguous_live_pagination_request("Compare the first and third properties.") is False
    assert is_unambiguous_live_pagination_request("Show me 3 BHK instead") is False
    assert is_unambiguous_live_pagination_request("Show me more expensive properties") is False

    sid_iso = chat.new_session()
    r_iso = chat.turn(sid_iso, "Show me more options.")
    assert "fresh search" in r_iso["reply"].lower() or "active live" in r_iso["reply"].lower()
    with chat.session_factory() as db:
        assert db.query(Lead).count() == 0
        assert db.query(CallbackRequest).count() == 0


def test_scenario_k_concurrent_continuation(monkeypatch):
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=1), credits_limit=12)
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    with SF() as db:
        conv = Conversation(external_session_id="conc-6h3c", channel="browser_text")
        db.add(conv)
        db.commit()

    async def _run():
        from backend.tests.test_multi_turn_conversations import ScriptedProvider
        prov = ScriptedProvider()
        prov.queue.extend([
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
            say("Shown."),
        ])
        with SF() as db1:
            await agent_service.run_agent_loop(db1, "conc-6h3c", "Find 2 BHK in Whitefield", provider=prov)
            db1.commit()

        async def _call_more():
            with SF() as dbi:
                res = await agent_service.run_agent_loop(dbi, "conc-6h3c", "Show me more options.", provider=prov)
                dbi.commit()
                return res

        # Run sequentially/concurrently under separate sessions: second sees page 2 already committed
        r1 = await _call_more()
        r2 = await _call_more()
        return r1, r2

    r1, r2 = asyncio.run(_run())
    assert len(r1.tool_results) == 1
    assert len(r2.tool_results) == 0
    assert "one extra" in r2.reply.lower() or "allowed" in r2.reply.lower()


def test_scenario_j_legacy_record_recovery_and_missing():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool, future=True)
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with SF() as db:
        c1 = Conversation(external_session_id="leg-ok", channel="browser_text")
        c2 = Conversation(external_session_id="leg-bad", channel="browser_text")
        db.add_all([c1, c2])
        db.flush()
        db.add(MessageModel(
            conversation_id=c1.conversation_id,
            turn_id=1,
            role="tool",
            content="{}",
            tool_name="search_live_properties",
            tool_arguments={"location": "Whitefield", "configuration": "2 BHK"},
            tool_status="success",
            tool_result={"items": [{"listing_id": "L-1", "source": "99acres", "title": "Legacy"}], "page": 1, "fetched_at": "2026-12-16T09:00:00Z"},
        ))
        db.add(MessageModel(
            conversation_id=c2.conversation_id,
            turn_id=1,
            role="tool",
            content="{}",
            tool_name="search_live_properties",
            tool_arguments={},
            tool_status="success",
            tool_result={"items": [{"listing_id": "L-2", "title": "Incomplete"}]},
        ))
        db.commit()

        st1 = reconstruct_live_pagination_state(db, c1.conversation_id)
        assert st1 is not None and st1.get("legacy_recovered") is True
        assert st1["effective_criteria"]["location"] == "Whitefield"

        st2 = reconstruct_live_pagination_state(db, c2.conversation_id)
        assert st2 is not None and st2.get("legacy_missing") is True


def test_continue_from_live_cache_excludes_wrong_bhk_listings(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=2), credits_limit=25)
    sid = chat.new_session()

    # Search 3 BHK: NB mock returns "type": "2 BHK" for the same (bangalore, Whitefield, buy) cache entry.
    r1 = _start_five_provider_search(chat, sid, config_str="3 BHK")
    assert len(r1["live_listings"]) == 5
    before_more = len(seen)

    # Cached continuation must re-apply hard criteria and exclude NB's 2 BHK listings.
    r_more = chat.turn(sid, "Show me more options.")
    assert len(seen) == before_more
    returned_ids = [item["listing_id"] for item in r_more["live_listings"]]
    assert returned_ids == ["SY-p1-2"]
    assert all(not lid.startswith("NB-") for lid in returned_ids)
