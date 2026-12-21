# -*- coding: utf-8 -*-
"""Phase 6H.3C.1 targeted live pagination safety verification tests."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import time
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config
from backend.database import Base, get_db
from backend.main import app
from backend.models import Conversation, Message as MessageModel
from backend.orchestrator.services import tool_executor
from backend.orchestrator.services.live_pagination import (
    build_live_pagination_metadata,
    reconstruct_live_pagination_state,
)
from backend.orchestrator.services.live_property_memory import resolve_displayed_live_listings
from backend.services.inventory.models import Inventory, NormalizedProperty, RecordKind, SourceRef
from backend.services.inventory.orchestrator import MultiOutcome, ProviderOutcome
from backend.services.inventory.result_cache import LiveResultCache
from backend.services.inventory.service import InventoryOutcome
from backend.services.inventory.sql_ledger import SqlCreditLedger
from backend.tests.test_multi_turn_conversations import ScriptedProvider, chat, say, tool  # noqa: F401
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_phase6h3c_live_pagination import _multi_listing_handler, _start_five_provider_search


def test_objective_1_provider_page_advancement_matrix(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    # 99acres: p1 ok with next_page=2; MB: exhausted; NB: failed 503; SY: p1 ok; HC: budget-skipped (limit=4)
    # Use limit=15 after p1? Instead test failed NB + exhausted MB + disabled SY/HC directly
    _enable_all_five(
        monkeypatch,
        _multi_listing_handler(
            seen,
            per_provider_count=1,
            exhausted_hosts={"api.mb.test"},
            fail_hosts={"api.nb.test"},
        ),
        credits_limit=12,
    )
    sid = chat.new_session()
    _start_five_provider_search(chat, sid)
    p1_len = len(seen)

    r2 = chat.turn(sid, "Show me more options.")
    p2_reqs = seen[p1_len:]
    p2_hosts = {s["host"] for s in p2_reqs}
    assert "api.99.test" in p2_hosts
    assert "api.sy.test" in p2_hosts
    assert "api.hc.test" in p2_hosts
    assert "api.mb.test" not in p2_hosts  # known exhausted skipped
    assert "api.nb.test" not in p2_hosts  # failed p1 MUST NOT advance to page 2
    assert all(s["params"].get("page") == "2" for s in p2_reqs)

    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        st = reconstruct_live_pagination_state(db, conv.conversation_id)
        ps = st["provider_state"]
        assert ps["99acres"]["last_page"] == 2
        assert ps["magicbricks"]["exhausted"] is True
        assert ps["nobroker"]["last_page"] is None
        assert ps["nobroker"]["exhausted"] is False
        assert ps["nobroker"]["status"] == "page_one_not_retrieved"


def test_objective_2_effective_criteria_and_rental_vs_sale_preservation(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=2), credits_limit=15)
    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find a 2 BHK apartment in Whitefield, Bangalore between 50 lakh and 1.5 crore.",
        tool(
            "search_live_properties",
            {
                "location": "Whitefield, Bangalore",
                "property_type": "apartment",
                "configuration": "2 BHK",
                "min_budget": "5000000",
                "max_budget": "15000000",
            },
        ),
        say("Shown."),
    )
    assert len(r1["live_listings"]) == 5
    # Batch 2 from cache -> preserves exact criteria; then page 2 -> Bangalore->Bengaluru preserved on HC
    chat.turn(sid, "Show me more options.")
    p1_len = len(seen)
    chat.turn(sid, "Show me the next properties.")
    p2_reqs = seen[p1_len:]
    hc_p2 = [s for s in p2_reqs if s["host"] == "api.hc.test"]
    assert hc_p2 and hc_p2[0]["params"].get("city") == "Bengaluru"
    assert hc_p2[0]["params"].get("bedrooms") == "2"
    assert hc_p2[0]["params"].get("min_price") is None and hc_p2[0]["params"].get("price_min") == "5000000"

    # Rental evidence preservation: purpose='rent' is preserved in _evidence and rendered with /month
    rent_prop = NormalizedProperty(
        ref=SourceRef("apish_99acres", RecordKind.PROPERTY, "R-1"),
        inventory=Inventory.LIVE,
        source_label="99acres",
        title="2 BHK Rent Flat",
        purpose="rent",
        price=Decimal("35000"),
        currency="INR",
    )
    rent_multi = MultiOutcome(
        outcomes={"99acres": ProviderOutcome("99acres", "99acres", InventoryOutcome(inventory=Inventory.LIVE, source="apish_99acres", status="ok"))},
        listings=[rent_prop],
    )
    fmt = tool_executor.format_multi_outcome(rent_multi)
    assert fmt["_evidence"][0]["purpose"] == "rent"
    assert fmt["_evidence"][0]["price"] == "35000"


def test_objective_3_cross_batch_duplicate_group_exclusion():
    prop_a = NormalizedProperty(
        ref=SourceRef("apish_99acres", RecordKind.PROPERTY, "99-A"),
        inventory=Inventory.LIVE,
        source_label="99acres",
        title="Prestige Lakefront 2 BHK",
        locality="Whitefield",
        city="Bangalore",
        bedrooms=2,
        carpet_sqft=1050.0,
        price=Decimal("9500000"),
    )
    prop_b = NormalizedProperty(
        ref=SourceRef("apish_magicbricks", RecordKind.PROPERTY, "MB-B"),
        inventory=Inventory.LIVE,
        source_label="Magicbricks",
        title="Prestige Lakefront 2 BHK",
        locality="Whitefield",
        city="Bangalore",
        bedrooms=2,
        carpet_sqft=1050.0,
        price=Decimal("9500000"),
    )
    prop_c = NormalizedProperty(
        ref=SourceRef("apish_nobroker", RecordKind.PROPERTY, "NB-C"),
        inventory=Inventory.LIVE,
        source_label="NoBroker",
        title="Prestige Lakefront Tower 2",
        locality="Whitefield",
        city="Bangalore",
        bedrooms=2,
        carpet_sqft=1080.0,
        price=Decimal("9800000"),
    )
    from backend.services.inventory.dedup import DuplicateGroup
    p1_multi = MultiOutcome(
        outcomes={
            "99acres": ProviderOutcome("99acres", "99acres", InventoryOutcome(inventory=Inventory.LIVE, source="apish_99acres", status="ok")),
            "magicbricks": ProviderOutcome("magicbricks", "Magicbricks", InventoryOutcome(inventory=Inventory.LIVE, source="apish_magicbricks", status="ok")),
        },
        listings=[prop_a],
        duplicates=[DuplicateGroup(primary=prop_a, others=(prop_b,))],
    )
    fmt1 = tool_executor.format_multi_outcome(p1_multi)
    pag1 = build_live_pagination_metadata(
        result=fmt1,
        effective_criteria={"location": "Whitefield", "configuration": "2 BHK"},
        exploratory=False,
        saved_requirements_snapshot={},
        requested_page=1,
    )
    assert ["apish_magicbricks", "property", "MB-B"] in pag1["excluded_duplicate_identities"]

    # Page 2 returns B (duplicate sibling of A) and C (distinct) -> B excluded, C kept!
    exclude_set = {tuple(x) for x in pag1["displayed_identities"]} | {tuple(x) for x in pag1["excluded_duplicate_identities"]}
    p2_multi = MultiOutcome(
        outcomes={
            "magicbricks": ProviderOutcome("magicbricks", "Magicbricks", InventoryOutcome(inventory=Inventory.LIVE, source="apish_magicbricks", status="ok")),
            "nobroker": ProviderOutcome("nobroker", "NoBroker", InventoryOutcome(inventory=Inventory.LIVE, source="apish_nobroker", status="ok")),
        },
        listings=[prop_b, prop_c],
    )
    fmt2 = tool_executor.format_multi_outcome(p2_multi, exclude_identities=exclude_set)
    kept_ids = [it["listing_id"] for it in fmt2["items"]]
    assert kept_ids == ["NB-C"]


def test_objective_4_legacy_recovery_strictness(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=1), credits_limit=10)
    sid = chat.new_session()
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        # Incomplete legacy record: location only, missing configuration/budget/property_type and page evidence
        db.add(MessageModel(
            conversation_id=conv.conversation_id,
            turn_id=1,
            role="tool",
            content="{}",
            tool_name="search_live_properties",
            tool_arguments={"location": "Whitefield"},
            tool_status="success",
            tool_result={"items": [{"listing_id": "LEG-1", "source": "99acres", "title": "Legacy Apt"}]},
        ))
        db.commit()
        st = reconstruct_live_pagination_state(db, conv.conversation_id)
        assert st == {"legacy_missing": True}
        # Legacy property details remain accessible via live_property_memory
        mem = resolve_displayed_live_listings(db, conv.conversation_id)
        assert len(mem.displayed) == 1 and mem.displayed[0]["listing_id"] == "LEG-1"

    r_cont = chat.turn(sid, "Show me more options.")
    assert seen == []  # zero provider requests, zero credits
    assert "fresh search" in r_cont["reply"].lower()


def test_objective_5_cache_ttl_refusals_and_requirement_change(monkeypatch, chat):  # noqa: F811
    now = [1000.0]
    cache = LiveResultCache(ttl_seconds=60.0, clock=lambda: now[0])
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=2), credits_limit=7)
    monkeypatch.setattr(config, "LIVE_CACHE_TTL_SECONDS", 60.0)
    monkeypatch.setattr(tool_executor, "_LIVE_CACHE", cache)
    monkeypatch.setattr(tool_executor, "_LIVE_CACHE_TTL", 60.0)

    sid = chat.new_session()
    _start_five_provider_search(chat, sid)
    p1_calls = len(seen)

    # 5B: Naturally expire cache -> cannot serve expired cached inventory; budget=7 exhausted -> 5C clear refusal
    now[0] += 61.0
    r_exp_cache = chat.turn(sid, "Show me more options.")
    assert len(seen) == p1_calls
    assert "credit" in r_exp_cache["reply"].lower() or "limit" in r_exp_cache["reply"].lower()

    # 5D: Repeated show-more after budget refusal -> 0 duplicate ledger charges, no page advancement
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        used_before = SqlCreditLedger(db).used(str(conv.conversation_id))
    r_rep = chat.turn(sid, "Show me more options.")
    with chat.session_factory() as db:
        conv = db.query(Conversation).filter_by(external_session_id=sid).one()
        assert SqlCreditLedger(db).used(str(conv.conversation_id)) == used_before
        assert reconstruct_live_pagination_state(db, conv.conversation_id)["latest_failed"] is True
    assert len(seen) == p1_calls

    # 5F: Refused continuation followed by property detail question -> clarifies earlier vs failed continuation
    r_det = chat.turn(sid, "Tell me more about the first property.")
    assert "earlier results" in r_det["reply"].lower() or "start a new search" in r_det["reply"].lower()

    # 5E: Permanent requirements changed with exhausted budget -> no unauthorized new search, saved reqs preserved
    sid_e = chat.new_session()
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=1), credits_limit=7)
    _start_five_provider_search(chat, sid_e)
    before_e = len(seen)
    with chat.session_factory() as db:
        c_e = db.query(Conversation).filter_by(external_session_id=sid_e).one()
        c_e.temp_requirements = {**(c_e.temp_requirements or {}), "configuration": "3 BHK"}
        db.commit()
    r_e = chat.turn(sid_e, "Show me more options.")
    assert len(seen) == before_e  # blocked by exhausted budget
    assert r_e["requirements"]["configuration"] == "3 BHK"
    assert "credit" in r_e["reply"].lower() or "limit" in r_e["reply"].lower()


def test_objective_6_actual_overlapping_concurrent_continuation(monkeypatch):
    seen: List[Dict[str, Any]] = []
    base_handler = _multi_listing_handler(seen, per_provider_count=1)

    def slow_handler(req: httpx.Request) -> httpx.Response:
        if req.url.params.get("page") == "2":
            time.sleep(0.05)
        return base_handler(req)

    _enable_all_five(monkeypatch, slow_handler, credits_limit=15)

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    def override_db():
        db = SF()
        try:
            yield db
        finally:
            db.close()

    prov = ScriptedProvider()
    monkeypatch.setattr("backend.orchestrator.services.agent_service.create_llm_provider", lambda: prov)
    app.dependency_overrides[get_db] = override_db

    try:
        with TestClient(app) as client:
            conv_resp = client.post("/api/conversations", json={"channel": "browser_text"})
            assert conv_resp.status_code == 201
            sid = conv_resp.json()["session_id"]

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
            r1 = client.post("/api/agent/turn", json={"session_id": sid, "message": "Find 2 BHK in Whitefield"})
            assert r1.status_code == 200
            p1_calls = len(seen)

            def _hit_more(_idx: int):
                return client.post("/api/agent/turn", json={"session_id": sid, "message": "Show me more options."})

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_hit_more, 1)
                f2 = pool.submit(_hit_more, 2)
                res_a, res_b = f1.result(), f2.result()

            assert res_a.status_code == 200 and res_b.status_code == 200
            j_a, j_b = res_a.json(), res_b.json()
            # Exactly one got page 2 listings, the other got the deterministic page 3+ refusal
            with_listings = [j for j in (j_a, j_b) if j.get("live_listings")]
            without_listings = [j for j in (j_a, j_b) if not j.get("live_listings")]
            assert len(with_listings) == 1 and len(without_listings) == 1
            assert "one extra" in without_listings[0]["reply"].lower() or "allowed" in without_listings[0]["reply"].lower()
            # Only one page-2 wave dispatched (<= 5 searches)
            assert len(seen) - p1_calls <= 5
            with SF() as db:
                conv = db.query(Conversation).filter_by(external_session_id=sid).one()
                st = reconstruct_live_pagination_state(db, conv.conversation_id)
                assert st["batch_index"] == 2
                expected_total = len(r1.json()["live_listings"]) + len(with_listings[0]["live_listings"])
                assert len(st["displayed_identities"]) == expected_total
                assert conv.temp_requirements["configuration"] == "2 BHK"
    finally:
        app.dependency_overrides.pop(get_db, None)
        Base.metadata.drop_all(engine)
        engine.dispose()
