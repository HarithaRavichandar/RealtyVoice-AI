# -*- coding: utf-8 -*-
"""Offline regression tests for Phase 6F.3B: Housing.com billing & canonical locality resolution."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any, Callable, Dict, List, Tuple

import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base
import backend.models  # noqa: F401
from backend.models import Conversation
from backend.services.inventory.credits import CreditPolicy
from backend.services.inventory.models import Inventory, SearchCriteria
from backend.services.inventory.portal_adapters import (
    HousingComProvider,
    LocalityCache,
    SquareYardsProvider,
)
from backend.services.inventory.service import CREDIT_LIMIT_REACHED, InventorySearchService
from backend.services.inventory.sql_ledger import SqlCreditLedger


VALID_LISTING = {
    "url": "https://housing.com/in/buy/resale/page/999001-2-bhk-flat-in-whitefield",
    "type": "resale",
    "listing_id": "999001",
    "title": "2 BHK Flat in Whitefield",
    "subtitle": "2 BHK Apartment",
    "bedrooms": 2,
    "price": {"amount": 9500000, "display": "₹95 L", "currency": "INR"},
    "area": {"built_up": 1150, "display": "1150 sq.ft", "unit": "sq.ft"},
    "location": {
        "city": {"name": "Bangalore"},
        "locality": {"name": "Whitefield"},
        "address": "Whitefield, Bangalore",
    },
    "is_active": True,
}

AUTOCOMPLETE_WF_OK = {
    "success": True,
    "data": {
        "city": "Bangalore",
        "query": "Whitefield",
        "results": [
            {
                "id": "wf-1",
                "name": "Whitefield, Bangalore",
                "type": "locality",
                "canonical": "/in/buy/bangalore/whitefield-gid/",
                "usable_in_search": True,
            }
        ],
    },
    "meta": {"billable": True, "endpoint_family": "autocomplete", "credits_used": 1},
}


def _make_db():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _fk(dbapi_conn: Any, _: Any) -> None:
        c = dbapi_conn.cursor()
        c.execute("PRAGMA foreign_keys=ON")
        c.close()

    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    with SF() as db:
        conv = Conversation(external_session_id="test-6f3b", channel="browser_text")
        db.add(conv)
        db.commit()
        conv_id = conv.conversation_id
    return SF, conv_id


async def _run_search(
    handler: Callable[[httpx.Request], httpx.Response],
    *,
    location: str = "Bangalore",
    limit: int = 3,
    cache: LocalityCache | None = None,
    pre_used: int = 0,
    provider_cls: Any = HousingComProvider,
) -> Tuple[Any, Dict[str, Any]]:
    SF, conv_id = _make_db()
    dispatches: List[str] = []

    def _wrapped(req: httpx.Request) -> httpx.Response:
        dispatches.append(req.url.path)
        return handler(req)

    transport = httpx.MockTransport(_wrapped)
    async with httpx.AsyncClient(transport=transport) as client:
        kw: Dict[str, Any] = {"client": client}
        if cache is not None:
            kw["locality_cache"] = cache
        provider = provider_cls("dummy-scrappa-key", **kw)
        with SF() as db:
            ledger = SqlCreditLedger(db)
            for i in range(pre_used):
                ledger.reserve(str(conv_id), provider.source_name, f"pre-{i}")
                ledger.settle(str(conv_id), provider.source_name, f"pre-{i}", consumed=1, unconfirmed=0, outcome="ok")
            policy = CreditPolicy(limit_per_conversation=limit)
            svc = InventorySearchService({Inventory.LIVE: provider}, ledger=ledger, policy=policy)
            criteria = SearchCriteria(
                location=location,
                configuration="2 BHK",
                property_type="apartment",
                min_budget=Decimal("5000000"),
                max_budget=Decimal("15000000"),
            )
            outcome = await svc.search(Inventory.LIVE, str(conv_id), criteria, request_id="req-1")
            db.commit()
            entries = [
                {
                    "request_id": e.request_id,
                    "credits_consumed": e.credits_consumed,
                    "credits_unconfirmed": e.credits_unconfirmed,
                    "outcome": e.outcome,
                    "failure_kind": e.failure_kind,
                }
                for e in ledger.entries(str(conv_id))
            ]
            used = ledger.used(str(conv_id))
    return outcome, {
        "dispatches": dispatches,
        "entries": entries,
        "used": used,
        "remaining": max(0, limit - used),
    }


@pytest.mark.parametrize(
    "name,resp_fn,exp_status,exp_fk,exp_conf,exp_unconf,exp_rem",
    [
        (
            "A_404_location_not_found",
            lambda r: httpx.Response(404, json={"meta": {"attempts": 1, "billable": False, "retryable": False}, "error": {"message": "Not found", "failure_type": "location_not_found"}, "success": False}),
            "failed", "provider_error", 0, 0, 3,
        ),
        (
            "B_404_billable_false_missing_failure_type",
            lambda r: httpx.Response(404, json={"meta": {"attempts": 0, "billable": False, "retryable": False}, "error": {"message": "Not found"}, "success": False}),
            "failed", "provider_error", 0, 0, 3,
        ),
        (
            "C_404_html_missing_meta",
            lambda r: httpx.Response(404, text="<html>Not Found</html>"),
            "failed", "provider_error", 0, 1, 2,
        ),
        (
            "D_422_documented_validation",
            lambda r: httpx.Response(422, json={"errors": {"city": ["Required"]}, "message": "The request validation failed"}),
            "failed", "provider_error", 0, 0, 3,
        ),
        (
            "E_503_documented_upstream_timeout",
            lambda r: httpx.Response(503, json={"meta": {"attempts": 3, "billable": False, "retryable": True}, "error": {"message": "Unavailable", "failure_type": "upstream_timeout"}, "success": False}),
            "failed", "provider_error", 0, 0, 3,
        ),
        (
            "F_200_empty_listings",
            lambda r: httpx.Response(200, json={"data": {"city": "Bangalore", "page": 1, "size": 30, "count": 0, "service": "buy", "has_more": False, "total_count": 0, "listings": []}, "meta": {"billable": True}, "success": True}),
            "no_results", None, 0, 1, 2,
        ),
        (
            "G_post_dispatch_timeout",
            lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("timed out", request=r)),
            "failed", "timeout", 0, 1, 2,
        ),
        (
            "H_200_valid_listing",
            lambda r: httpx.Response(200, json={"data": {"city": "Bangalore", "page": 1, "size": 30, "count": 1, "service": "buy", "has_more": False, "total_count": 1, "listings": [VALID_LISTING]}, "meta": {"billable": True}, "success": True}),
            "ok", None, 0, 1, 2,
        ),
        (
            "I_404_billable_string_false",
            lambda r: httpx.Response(404, json={"meta": {"billable": "false"}, "error": {"message": "x"}, "success": False}),
            "failed", "provider_error", 0, 1, 2,
        ),
        (
            "J_404_billable_int_zero",
            lambda r: httpx.Response(404, json={"meta": {"billable": 0}, "error": {"message": "x"}, "success": False}),
            "failed", "provider_error", 0, 1, 2,
        ),
        (
            "K_404_billable_null_or_missing",
            lambda r: httpx.Response(404, json={"meta": {"billable": None}, "error": {"message": "x"}, "success": False}),
            "failed", "provider_error", 0, 1, 2,
        ),
        (
            "L_404_contradictory_meta",
            lambda r: httpx.Response(404, json={"meta": {"billable": False, "credits_used": 1}, "error": {"message": "x"}, "success": False}),
            "failed", "provider_error", 0, 1, 2,
        ),
        (
            "M_200_explicit_credits_used",
            lambda r: httpx.Response(200, json={"data": {"city": "Bangalore", "page": 1, "size": 30, "count": 1, "service": "buy", "has_more": False, "total_count": 1, "listings": [VALID_LISTING]}, "meta": {"billable": True, "credits_used": 1}, "success": True}),
            "ok", None, 1, 0, 2,
        ),
    ],
)
def test_housing_billing_scenarios_a_through_m(
    name: str,
    resp_fn: Callable[[httpx.Request], httpx.Response],
    exp_status: str,
    exp_fk: str | None,
    exp_conf: int,
    exp_unconf: int,
    exp_rem: int,
):
    outcome, info = asyncio.run(_run_search(resp_fn, location="Bangalore"))
    assert len(info["dispatches"]) == 1, name
    assert outcome.status == exp_status, name
    assert (outcome.failure_kind.value if outcome.failure_kind else None) == exp_fk, name
    assert outcome.credits_confirmed == exp_conf, name
    assert outcome.credits_unconfirmed == exp_unconf, name
    assert info["remaining"] == exp_rem, name
    assert info["entries"][0]["credits_consumed"] == exp_conf, name
    assert info["entries"][0]["credits_unconfirmed"] == exp_unconf, name


def test_scenario_n_squareyards_404_billing_unchanged():
    outcome, info = asyncio.run(
        _run_search(
            lambda r: httpx.Response(404, json={"meta": {"billable": False}}),
            location="Bangalore",
            provider_cls=SquareYardsProvider,
        )
    )
    assert len(info["dispatches"]) == 1
    assert outcome.status == "failed"
    assert outcome.failure_kind.value == "provider_error"
    assert outcome.credits_confirmed == 0
    assert outcome.credits_unconfirmed == 1
    assert info["remaining"] == 2


@pytest.mark.parametrize(
    "case_name,results,ac_city",
    [
        (
            "ambiguous_exact",
            [
                {"name": "Whitefield, Bangalore", "type": "locality", "canonical": "/in/buy/bangalore/wf-1/", "usable_in_search": True},
                {"name": "Whitefield, Bangalore", "type": "locality", "canonical": "/in/buy/bangalore/wf-2/", "usable_in_search": True},
            ],
            "Bangalore",
        ),
        (
            "wrong_city",
            [{"name": "Whitefield, Mumbai", "type": "locality", "canonical": "/in/buy/mumbai/whitefield-gid/", "usable_in_search": True}],
            "Bangalore",
        ),
        (
            "similar_nonmatching_locality",
            [{"name": "Whitefield Main Road, Bangalore", "type": "locality", "canonical": "/in/buy/bangalore/wf-road/", "usable_in_search": True}],
            "Bangalore",
        ),
        (
            "city_type_rejected",
            [{"name": "Whitefield, Bangalore", "type": "city", "canonical": "/in/buy/bangalore/whitefield-gid/", "usable_in_search": True}],
            "Bangalore",
        ),
        (
            "project_type_rejected",
            [{"name": "Whitefield, Bangalore", "type": "project", "canonical": "/in/buy/bangalore/whitefield-gid/", "usable_in_search": True}],
            "Bangalore",
        ),
        (
            "usable_in_search_false",
            [{"name": "Whitefield, Bangalore", "type": "locality", "canonical": "/in/buy/bangalore/whitefield-gid/", "usable_in_search": False}],
            "Bangalore",
        ),
        (
            "usable_in_search_missing",
            [{"name": "Whitefield, Bangalore", "type": "locality", "canonical": "/in/buy/bangalore/whitefield-gid/"}],
            "Bangalore",
        ),
        (
            "malformed_canonical",
            [{"name": "Whitefield, Bangalore", "type": "locality", "canonical": "https://evil.test/x", "usable_in_search": True}],
            "Bangalore",
        ),
        (
            "missing_city_evidence",
            [{"name": "Whitefield", "type": "locality", "canonical": "/whitefield-gid/", "usable_in_search": True}],
            "Bangalore",
        ),
        ("empty_results", [], "Bangalore"),
    ],
)
def test_housing_canonical_rejects_invalid_candidates_without_citywide_fallback(
    case_name: str, results: List[Dict[str, Any]], ac_city: str
):
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/autocomplete"):
            return httpx.Response(200, json={"success": True, "data": {"city": ac_city, "results": results}, "meta": {"credits_used": 1}})
        raise AssertionError(f"search must not be dispatched for {case_name}")

    outcome, info = asyncio.run(_run_search(handler, location="Whitefield, Bangalore"))
    assert info["dispatches"] == ["/api/housing-com/autocomplete"], case_name
    assert outcome.status == "failed", case_name
    assert outcome.credits_confirmed == 1, case_name
    assert outcome.credits_unconfirmed == 0, case_name


@pytest.mark.parametrize("status", [404, 422, 503])
def test_housing_autocomplete_non_billable_errors_release_all_reservations(status: int):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith("/autocomplete")
        if status == 422:
            return httpx.Response(422, json={"errors": {"city": ["Invalid"]}, "message": "Validation failed"})
        return httpx.Response(status, json={"meta": {"billable": False}, "error": {"message": "err", "failure_type": "location_not_found"}, "success": False})

    outcome, info = asyncio.run(_run_search(handler, location="Whitefield, Bangalore"))
    assert info["dispatches"] == ["/api/housing-com/autocomplete"]
    assert outcome.status == "failed"
    assert outcome.credits_confirmed == 0
    assert outcome.credits_unconfirmed == 0
    assert info["remaining"] == 3


def test_housing_autocomplete_timeout_not_cached_negative_and_charges_one_unconfirmed():
    cache = LocalityCache()
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("ac timeout", request=req)
        if req.url.path.endswith("/autocomplete"):
            return httpx.Response(200, json=AUTOCOMPLETE_WF_OK)
        return httpx.Response(
            200,
            json={"data": {"listings": [VALID_LISTING], "page": 1, "total_count": 1}, "meta": {"credits_used": 1}, "success": True},
        )

    out1, info1 = asyncio.run(_run_search(handler, location="Whitefield, Bangalore", cache=cache))
    assert info1["dispatches"] == ["/api/housing-com/autocomplete"]
    assert out1.credits_unconfirmed == 1
    assert cache.get(LocalityCache.make_key("Bangalore", "Whitefield", "buy", provider="housing")) == (False, None)

    out2, info2 = asyncio.run(_run_search(handler, location="Whitefield, Bangalore", cache=cache))
    assert out2.status == "ok"
    assert info2["dispatches"] == ["/api/housing-com/autocomplete", "/api/housing-com/search"]


def test_housing_canonical_cache_hit_ttl_and_provider_isolation():
    now = [1000.0]
    cache = LocalityCache(positive_ttl_seconds=86400.0, negative_ttl_seconds=3600.0, clock=lambda: now[0])
    seen_search_params: List[Dict[str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/autocomplete"):
            return httpx.Response(200, json=AUTOCOMPLETE_WF_OK)
        seen_search_params.append(dict(req.url.params))
        return httpx.Response(200, json={"data": {"listings": [VALID_LISTING], "page": 1, "total_count": 1}, "meta": {"credits_used": 1}, "success": True})

    out1, info1 = asyncio.run(_run_search(handler, location="Whitefield, Bangalore", cache=cache))
    assert out1.status == "ok"
    assert info1["dispatches"] == ["/api/housing-com/autocomplete", "/api/housing-com/search"]
    assert "canonical" in seen_search_params[-1] and "location" not in seen_search_params[-1]

    # Cache hit skips autocomplete
    out2, info2 = asyncio.run(_run_search(handler, location="Whitefield, Bangalore", cache=cache))
    assert out2.status == "ok"
    assert info2["dispatches"] == ["/api/housing-com/search"]

    # Shared cache does not cross provider boundaries (SquareYards key != Housing key)
    sy_key = LocalityCache.make_key("Bangalore", "Whitefield", "buy")
    assert cache.get(sy_key) == (False, None)

    # Expiration after 24h triggers autocomplete again
    now[0] += 86401.0
    out3, info3 = asyncio.run(_run_search(handler, location="Whitefield, Bangalore", cache=cache))
    assert out3.status == "ok"
    assert info3["dispatches"] == ["/api/housing-com/autocomplete", "/api/housing-com/search"]


def test_housing_insufficient_credits_blocks_partial_workflow():
    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError("No HTTP requests should be dispatched when only 1 credit remains for uncached locality")

    outcome, info = asyncio.run(
        _run_search(handler, location="Whitefield, Bangalore", limit=3, pre_used=2)
    )
    assert info["dispatches"] == []
    assert outcome.status == CREDIT_LIMIT_REACHED
    assert outcome.credits_charged == 0
    assert info["used"] == 2
    assert info["remaining"] == 1


def test_housing_city_only_search_unchanged():
    seen_params: Dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/housing-com/search"
        seen_params.update(dict(req.url.params))
        return httpx.Response(200, json={"data": {"listings": [VALID_LISTING], "page": 1, "total_count": 1}, "meta": {"credits_used": 1}, "success": True})

    outcome, info = asyncio.run(_run_search(handler, location="Bangalore"))
    assert info["dispatches"] == ["/api/housing-com/search"]
    assert "location" not in seen_params and "canonical" not in seen_params
    assert seen_params["city"] == "Bengaluru"
    assert outcome.status == "ok"


def test_housing_concurrent_singleflight_and_waiter_cancellation():
    async def _run() -> None:
        SF, conv_id = _make_db()
        cache = LocalityCache()
        ac_calls = 0
        started = asyncio.Event()
        release = asyncio.Event()

        async def async_handler(req: httpx.Request) -> httpx.Response:
            nonlocal ac_calls
            if req.url.path.endswith("/autocomplete"):
                ac_calls += 1
                started.set()
                await release.wait()
                return httpx.Response(200, json=AUTOCOMPLETE_WF_OK)
            return httpx.Response(200, json={"data": {"listings": [VALID_LISTING], "page": 1, "total_count": 1}, "meta": {"credits_used": 1}, "success": True})

        transport = httpx.MockTransport(async_handler)
        async with httpx.AsyncClient(transport=transport) as client:
            p = HousingComProvider("dummy", client=client, locality_cache=cache)
            criteria = SearchCriteria(location="Whitefield, Bangalore", configuration="2 BHK", min_budget=Decimal("5000000"), max_budget=Decimal("15000000"))

            with SF() as db1, SF() as db2:
                svc1 = InventorySearchService({Inventory.LIVE: p}, ledger=SqlCreditLedger(db1), policy=CreditPolicy(limit_per_conversation=5))
                svc2 = InventorySearchService({Inventory.LIVE: p}, ledger=SqlCreditLedger(db2), policy=CreditPolicy(limit_per_conversation=5))
                t1 = asyncio.create_task(svc1.search(Inventory.LIVE, str(conv_id), criteria, request_id="r1"))
                await started.wait()
                t2 = asyncio.create_task(svc2.search(Inventory.LIVE, str(conv_id), criteria, request_id="r2"))
                await asyncio.sleep(0)
                t1.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await t1
                release.set()
                out2 = await t2
                assert out2.status == "ok"
                assert ac_calls == 1

    asyncio.run(_run())


def test_housing_canonical_rejects_contradictory_city_evidence():
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path.endswith("/autocomplete"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "city": "Bangalore",
                        "results": [
                            {
                                "name": "Whitefield, Bangalore",
                                "city": "Bangalore",
                                "type": "locality",
                                "canonical": "/in/buy/mumbai/whitefield-gid/",
                                "usable_in_search": True,
                            }
                        ],
                    },
                    "meta": {"credits_used": 1},
                },
            )
        raise AssertionError("search must not be dispatched on contradictory city evidence")

    outcome, info = asyncio.run(_run_search(handler, location="Whitefield, Bangalore"))
    assert info["dispatches"] == ["/api/housing-com/autocomplete"]
    assert outcome.status == "failed"


def test_housing_registry_selection_when_enabled(monkeypatch):
    from backend import config
    from backend.orchestrator.services import tool_executor
    from backend.services.inventory.provider_registry import (
        ComplianceStatus,
        PROVIDER_SPECS,
        build_providers,
    )

    spec = PROVIDER_SPECS["housing"]
    assert spec.compliance is ComplianceStatus.DOCUMENTATION_VERIFIED
    assert spec.adapter_verified is True
    assert config.PROVIDER_HOUSING_ENABLED is False

    monkeypatch.setattr(config, "PROVIDER_HOUSING_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_99ACRES_ENABLED", False)
    monkeypatch.setattr(config, "PROVIDER_MAGICBRICKS_ENABLED", False)
    monkeypatch.setattr(config, "PROVIDER_NOBROKER_ENABLED", False)
    monkeypatch.setattr(config, "PROVIDER_SQUAREYARDS_ENABLED", False)
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "dummy-scrappa")

    providers = build_providers({"housing": tool_executor._create_housing_provider})
    assert list(providers) == ["housing"]
    assert isinstance(providers["housing"], HousingComProvider)


@pytest.mark.parametrize("verified_city", ["Bengaluru", "a0fd32816f73961748cf", "12345"])
def test_housing_verified_city_propagated_verbatim_and_cache_isolated(verified_city: str):
    SF, conv_id = _make_db()
    cache = LocalityCache()
    seen: List[Tuple[str, Dict[str, str]]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, dict(req.url.params)))
        if req.url.path.endswith("/autocomplete"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "city": "Bengaluru",
                        "results": [
                            {
                                "name": "Whitefield, Bengaluru",
                                "type": "locality",
                                "canonical": "/in/buy/bengaluru/whitefield-gid/",
                                "usable_in_search": True,
                            }
                        ],
                    },
                    "meta": {"credits_used": 1},
                },
            )
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {"city": "Bengaluru", "page": 1, "total_count": 1, "listings": [VALID_LISTING]},
                "meta": {"credits_used": 1},
            },
        )

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            p = HousingComProvider("dummy", client=client, locality_cache=cache, verified_city=verified_city)
            with SF() as db:
                svc = InventorySearchService({Inventory.LIVE: p}, ledger=SqlCreditLedger(db), policy=CreditPolicy(limit_per_conversation=3))
                out = await svc.search(
                    Inventory.LIVE,
                    str(conv_id),
                    SearchCriteria(location="Whitefield, Bangalore", configuration="2 BHK"),
                    request_id="req-vc",
                )
                db.commit()
                return out

    out = asyncio.run(_run())
    assert out.status == "ok"
    assert seen[0][1]["city"] == verified_city
    assert seen[1][1]["city"] == verified_city
    assert seen[1][1]["canonical"] == "/in/buy/bengaluru/whitefield-gid/"
    # Cache key for default "Bangalore" must remain isolated from verified_city
    assert cache.get(LocalityCache.make_key("Bangalore", "Whitefield", "buy", provider="housing")) == (False, None)
    assert cache.get(LocalityCache.make_key(verified_city, "Whitefield", "buy", provider="housing"))[0] is True


