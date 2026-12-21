# -*- coding: utf-8 -*-
"""Phase 6G.1 offline tests: 5-provider registry, Housing Bengaluru map, aggregation & partial failures."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any, Callable, Dict, List

import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config
from backend.database import Base
import backend.models  # noqa: F401
from backend.models import Conversation
from backend.orchestrator.services import tool_executor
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
from backend.services.inventory.provider_registry import (
    ComplianceStatus,
    PROVIDER_SPECS,
    build_providers,
)
from backend.services.inventory.sql_ledger import SqlCreditLedger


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
        conv = Conversation(external_session_id="test-6g1", channel="browser_text")
        db.add(conv)
        db.commit()
        conv_id = conv.conversation_id
    return SF, conv_id


def _five_provider_handler(
    seen: List[Dict[str, Any]],
    *,
    overrides: Dict[str, Callable[[httpx.Request], httpx.Response]] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    overrides = overrides or {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append({"host": req.url.host, "path": req.url.path, "params": dict(req.url.params)})
        host = req.url.host
        if host in overrides:
            return overrides[host](req)

        if host == "api.99.test":
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": "2026-12-16T10:00:01Z",
                "credits_used": 1,
                "results": [{
                    "id": "99-1",
                    "kind": "property",
                    "title": "2 BHK Apt Whitefield A",
                    "url": "https://www.99acres.com/99-1",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "property_type": "Apartment",
                    "bedrooms": 2,
                    "price": 8500000,
                    "carpet_area": 1050,
                    "area_unit": "sqft",
                }],
                "total": 1, "page": 1,
            })
        if host == "api.mb.test":
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": "2026-12-16T10:00:02Z",
                "credits_used": 1,
                "results": [{
                    "id": "MB-1",
                    "title": "2 BHK Flat Whitefield B",
                    "url": "https://www.magicbricks.com/mb-1",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "property_type": "Apartment",
                    "bedrooms": 2,
                    "price": 9000000,
                    "covered_area": 1150,
                    "area_unit": "sqft",
                }],
                "total": 1, "page": 1,
            })
        if host == "api.nb.test":
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": "2026-12-16T10:00:03Z",
                "credits_used": 1,
                "results": [{
                    "id": "NB-1",
                    "title": "2 BHK Apartment Whitefield C",
                    "url": "https://www.nobroker.in/nb-1",
                    "kind": "buy",
                    "type": "2 BHK",
                    "city": "Bangalore",
                    "locality": "Whitefield",
                    "price": 9200000,
                    "size_sqft": 1100,
                }],
                "total": 1, "page": 1,
            })
        if host == "api.sy.test":
            if req.url.path.endswith("/autocomplete"):
                return httpx.Response(200, json={
                    "success": True,
                    "data": {"items": [{"type": "locality", "name": "Whitefield", "city": "Bangalore", "locality_id": 777}]},
                    "meta": {"credits_used": 1},
                })
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": "2026-12-16T10:00:04Z",
                "data": {
                    "items": [{
                        "id": "SY-1",
                        "title": "2 BHK Residence Whitefield D",
                        "url": "https://www.squareyards.com/sy-1",
                        "listing_type": "sale",
                        "city": "Bangalore",
                        "locality": "Whitefield",
                        "property_type": "Apartment",
                        "bedrooms": 2,
                        "price": 9400000,
                        "area": 1180,
                        "area_unit": "sqft",
                    }],
                    "page": 1, "total": 1, "has_more": False,
                },
                "meta": {"credits_used": 1},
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
            return httpx.Response(200, json={
                "success": True,
                "fetched_at": "2026-12-16T10:00:05Z",
                "data": {
                    "city": "Bengaluru",
                    "page": 1, "total_count": 1, "has_more": False,
                    "listings": [{
                        "listing_id": "HC-1",
                        "type": "resale",
                        "title": "2 BHK Apartment Whitefield E",
                        "url": "https://housing.com/in/buy/resale/hc-1",
                        "bedrooms": 2,
                        "price": {"amount": 9600000, "min": 9600000, "max": 9600000, "currency": "INR"},
                        "area": {"built_up": 1220, "unit": "sq.ft"},
                        "location": {"city": {"name": "Bengaluru"}, "locality": {"name": "Whitefield"}},
                        "configurations": [{"property_type": "Apartment"}],
                    }],
                },
                "meta": {"credits_used": 1},
            })
        return httpx.Response(404)

    return handler


def test_five_provider_registry_and_factory_selection(monkeypatch):
    assert config.PROVIDER_NOBROKER_ENABLED is False
    assert config.PROVIDER_SQUAREYARDS_ENABLED is False
    assert config.PROVIDER_HOUSING_ENABLED is False

    assert PROVIDER_SPECS["99acres"].compliance is ComplianceStatus.COMMERCIAL_PERMISSION_PENDING
    for k in ("magicbricks", "nobroker", "squareyards", "housing"):
        assert PROVIDER_SPECS[k].compliance is ComplianceStatus.DOCUMENTATION_VERIFIED
        assert PROVIDER_SPECS[k].adapter_verified is True

    for flag in (
        "PROVIDER_99ACRES_ENABLED", "PROVIDER_MAGICBRICKS_ENABLED",
        "PROVIDER_NOBROKER_ENABLED", "PROVIDER_SQUAREYARDS_ENABLED", "PROVIDER_HOUSING_ENABLED",
    ):
        monkeypatch.setattr(config, flag, True)
    monkeypatch.setattr(config, "APISH_API_KEY", "dummy-apish")
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "dummy-scrappa")

    providers = build_providers({
        "99acres": tool_executor._create_live_provider,
        "magicbricks": tool_executor._create_magicbricks_provider,
        "nobroker": tool_executor._create_nobroker_provider,
        "squareyards": tool_executor._create_squareyards_provider,
        "housing": tool_executor._create_housing_provider,
    })
    assert list(providers) == ["99acres", "magicbricks", "housing", "nobroker", "squareyards"]
    assert isinstance(providers["magicbricks"], MagicbricksProvider)
    assert isinstance(providers["nobroker"], NoBrokerProvider)
    assert isinstance(providers["squareyards"], SquareYardsProvider)
    assert isinstance(providers["housing"], HousingComProvider)


def test_production_housing_city_mapping_and_override_isolation(monkeypatch):
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "dummy-scrappa")
    p = tool_executor._create_housing_provider()
    assert p._outgoing_city("Bangalore") == "Bengaluru"
    assert p._outgoing_city("Bengaluru") == "Bengaluru"
    assert p._outgoing_city("Mumbai") == "Mumbai"

    # Explicit override for Bangalore must not leak to Mumbai
    p_ovr = HousingComProvider("dummy", verified_city="Bengaluru", verified_city_for="Bangalore")
    assert p_ovr._outgoing_city("Bangalore") == "Bengaluru"
    assert p_ovr._outgoing_city("Mumbai") == "Mumbai"


def test_unified_five_providers_all_succeed_and_parameter_translation():
    SF, conv_id = _make_db()
    seen: List[Dict[str, Any]] = []
    transport = httpx.MockTransport(_five_provider_handler(seen))

    async def _run():
        async with httpx.AsyncClient(transport=transport) as client:
            from backend.services.inventory.apish_provider import ApishPropertyProvider

            providers = {
                "99acres": ApishPropertyProvider("k1", base_url="https://api.99.test", client=client),
                "magicbricks": MagicbricksProvider("k1", base_url="https://api.mb.test", client=client),
                "nobroker": NoBrokerProvider("k1", base_url="https://api.nb.test", client=client),
                "squareyards": SquareYardsProvider("k2", base_url="https://api.sy.test", client=client, locality_cache=LocalityCache()),
                "housing": HousingComProvider("k2", base_url="https://api.hc.test", client=client, locality_cache=LocalityCache()),
            }
            with SF() as db:
                mps = MultiProviderSearch(providers, ledger=SqlCreditLedger(db), policy=CreditPolicy(limit_per_conversation=7))
                criteria = SearchCriteria(
                    location="Whitefield, Bangalore",
                    property_type="Apartment",
                    configuration="2 BHK",
                    min_budget=Decimal("5000000"),
                    max_budget=Decimal("15000000"),
                    page=1,
                )
                multi = await mps.search(str(conv_id), criteria, request_id="6g1-all")
                db.commit()
                return multi

    multi = asyncio.run(_run())
    assert len(seen) == 7
    assert multi.credits_used_total == 7
    assert len(multi.listings) == 5
    sources = {x.ref.source for x in multi.listings}
    assert len(sources) == 5
    # Housing.com sent Bengaluru, while others kept Bangalore
    hc_calls = [s for s in seen if s["host"] == "api.hc.test"]
    assert all(c["params"]["city"] == "Bengaluru" for c in hc_calls)
    sy_ac = [s for s in seen if s["host"] == "api.sy.test" and s["path"].endswith("/autocomplete")][0]
    assert sy_ac["params"]["city"] == "Bangalore"


def test_unified_partial_failure_isolation_and_budget_cap():
    SF, conv_id = _make_db()
    seen: List[Dict[str, Any]] = []
    overrides = {
        "api.99.test": lambda req: httpx.Response(404, json={"error": "not found"}),
        "api.mb.test": lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("mb timeout", request=req)),
        "api.nb.test": lambda req: httpx.Response(200, text="{not-json"),
    }
    transport = httpx.MockTransport(_five_provider_handler(seen, overrides=overrides))

    async def _run():
        async with httpx.AsyncClient(transport=transport) as client:
            from backend.services.inventory.apish_provider import ApishPropertyProvider

            providers = {
                "99acres": ApishPropertyProvider("k1", base_url="https://api.99.test", client=client),
                "magicbricks": MagicbricksProvider("k1", base_url="https://api.mb.test", client=client),
                "nobroker": NoBrokerProvider("k1", base_url="https://api.nb.test", client=client),
                "squareyards": SquareYardsProvider("k2", base_url="https://api.sy.test", client=client, locality_cache=LocalityCache()),
                "housing": HousingComProvider("k2", base_url="https://api.hc.test", client=client, locality_cache=LocalityCache()),
            }
            with SF() as db:
                mps = MultiProviderSearch(providers, ledger=SqlCreditLedger(db), policy=CreditPolicy(limit_per_conversation=7))
                criteria = SearchCriteria(location="Whitefield, Bangalore", configuration="2 BHK", min_budget=Decimal("5000000"), max_budget=Decimal("15000000"))
                multi = await mps.search(str(conv_id), criteria, request_id="6g1-partial")
                db.commit()
                return multi

    multi = asyncio.run(_run())
    assert multi.outcomes["99acres"].status == "no_results"
    assert multi.outcomes["magicbricks"].status == "failed"
    assert multi.outcomes["nobroker"].status == "failed"
    assert multi.outcomes["squareyards"].status == "ok"
    assert multi.outcomes["housing"].status == "ok"
    assert len(multi.listings) == 2
