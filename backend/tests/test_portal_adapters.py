# -*- coding: utf-8 -*-
"""Tests for the Magicbricks, NoBroker and Square Yards adapters.

The sample records are the ones printed on the providers' own pages (trimmed).
No test touches the network: HTTP is simulated with ``httpx.MockTransport``.
These tests prove the adapters read those documented shapes and refuse to
guess; they do not prove the real services behave this way.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal

import httpx
import pytest

from backend import config
from backend.services.inventory import (
    InventoryAPIError,
    InventoryAuthError,
    InventoryConfigError,
    InventoryRequestError,
    InventoryResponseError,
    SearchCriteria,
)
from backend.services.inventory.portal_adapters import (
    EXCLUDED_LOCALITY_NOT_MATCHED,
    EXCLUDED_WRONG_PURPOSE,
    MagicbricksProvider,
    NoBrokerProvider,
    SquareYardsProvider,
    locality_matches,
    possession_from_magicbricks,
)
from backend.services.inventory.provider_registry import (
    PROVIDER_SPECS,
    ComplianceStatus,
    build_providers,
)

KEY = "sk-test-secret-123"


def run(coro):
    return asyncio.run(coro)


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


MB_RECORD = {
    "id": "87092177",
    "url": "https://www.magicbricks.com/propertyDetails/x",
    "title": "3BHK Multistorey Apartment for New Property in Shelton Elite at Juhu",
    "purpose": "Sale", "type": "Apartment", "price": 81351000, "price_text": "8.13 Cr",
    "currency": "INR", "price_per_sqft": None, "bedrooms": 3, "bathrooms": 3,
    "carpet_area": 1356, "carpet_area_unit": "Sq-ft", "furnishing": "Unfurnished",
    "transaction": "New Property", "possession": "Mar '27", "locality": "Juhu",
    "city": "Mumbai", "city_id": "4320", "latitude": 19.1136376, "longitude": 72.8309159,
    "project": {"id": "5336113", "name": "Shelton Elite"},
    "advertiser": {"type": "Agent", "name": "Desai Rakesh", "company": "Tejasvi Realty"},
}


def mb_body(*records, **extra):
    body = {"city": "Mumbai", "purpose": "sale", "page": 1, "total": 61638,
            "count": len(records), "next_page": 2, "results": list(records),
            "cached": False, "credits_used": 1}
    body.update(extra)
    return body


# --------------------------------------------------------------- Magicbricks

def test_magicbricks_reads_the_documented_record():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json=mb_body(MB_RECORD))

    p = MagicbricksProvider(KEY, client=client(handler))
    r = run(p.search(SearchCriteria(location="Juhu, Mumbai", configuration="3 BHK",
                                    max_budget=Decimal("90000000"))))
    assert seen["key"] == KEY and KEY not in seen["url"]
    assert seen["url"].startswith("https://api.api.sh/magicbricks/v1/search?")
    assert dict(httpx.URL(seen["url"]).params) == {
        "city": "Mumbai", "purpose": "sale", "locality": "Juhu",
        "bedrooms": "3", "budget_max": "90000000",
    }
    (item,) = r.listings
    assert item.ref.key == "apish_magicbricks:property:87092177"
    assert item.price == Decimal(81351000) and item.bedrooms == 3
    assert item.carpet_sqft == 1356.0 and item.locality == "Juhu"
    assert item.possession_month == (2027, 3) and item.project_id == "5336113"
    assert item.source_label.startswith("Magicbricks")
    assert r.credits_used == 1 and r.upstream_total == 61638 and r.upstream_next_page == 2


def test_magicbricks_needs_a_city_and_never_guesses_one():
    p = MagicbricksProvider(KEY, client=client(lambda r: httpx.Response(500)))
    with pytest.raises(InventoryRequestError):
        p.build_params(SearchCriteria(location="Whitefield"))


def test_magicbricks_page_two_only_when_asked():
    p = MagicbricksProvider(KEY, client=client(lambda r: httpx.Response(200, json=mb_body())))
    assert "page" not in p.build_params(SearchCriteria(location="Mumbai"))
    assert p.build_params(SearchCriteria(location="Mumbai", page=2))["page"] == "2"


def test_magicbricks_drops_other_localities_and_rent_records():
    other = dict(MB_RECORD, id="2", locality="Bandra West")
    rent = dict(MB_RECORD, id="3", purpose="Rent")
    p = MagicbricksProvider(
        KEY, client=client(lambda r: httpx.Response(200, json=mb_body(MB_RECORD, other, rent)))
    )
    r = run(p.search(SearchCriteria(location="Juhu, Mumbai")))
    assert [l.ref.external_id for l in r.listings] == ["87092177"]
    assert r.excluded == {EXCLUDED_LOCALITY_NOT_MATCHED: 1, EXCLUDED_WRONG_PURPOSE: 1}


def test_magicbricks_404_is_a_no_match_not_an_error():
    p = MagicbricksProvider(KEY, client=client(lambda r: httpx.Response(404, json={"success": False})))
    r = run(p.search(SearchCriteria(location="Mumbai")))
    assert r.listings == () and r.notes


def test_missing_key_is_a_config_error_and_nothing_is_sent():
    calls = []
    p = MagicbricksProvider("", client=client(lambda r: calls.append(r) or httpx.Response(200)))
    with pytest.raises(InventoryConfigError):
        run(p.search(SearchCriteria(location="Mumbai")))
    assert calls == []


def test_bad_records_and_shapes_do_not_crash_or_invent():
    p = MagicbricksProvider(
        KEY, client=client(lambda r: httpx.Response(200, json=mb_body({"title": "no id"}, "junk")))
    )
    r = run(p.search(SearchCriteria(location="Mumbai")))
    assert r.listings == () and r.excluded["unparseable_records"] == 2
    bad = MagicbricksProvider(KEY, client=client(lambda r: httpx.Response(200, json={"x": 1})))
    with pytest.raises(InventoryResponseError):
        run(bad.search(SearchCriteria(location="Mumbai")))
    notjson = MagicbricksProvider(KEY, client=client(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(InventoryResponseError):
        run(notjson.search(SearchCriteria(location="Mumbai")))


def test_auth_failure_maps_and_the_key_is_not_in_the_error():
    p = MagicbricksProvider(KEY, client=client(lambda r: httpx.Response(401, json={"error": KEY})))
    with pytest.raises(InventoryAuthError) as exc:
        run(p.search(SearchCriteria(location="Mumbai")))
    assert KEY not in str(exc.value)
    p500 = MagicbricksProvider(
        KEY, client=client(lambda r: httpx.Response(500, json={"error": f"bad {KEY}"}))
    )
    with pytest.raises(InventoryAPIError) as exc2:
        run(p500.search(SearchCriteria(location="Mumbai")))
    assert KEY not in str(exc2.value)
    assert KEY not in repr(p)


def test_possession_parser_reads_only_the_documented_pattern():
    assert possession_from_magicbricks("Mar '27") == (2027, 3)
    assert possession_from_magicbricks("Ready to move") is None
    assert possession_from_magicbricks("Mar 2027") is None
    assert possession_from_magicbricks(None) is None


def test_magicbricks_preserves_missing_optional_fields_as_none_and_keeps_provenance():
    from datetime import datetime, timezone

    sparse = {
        "id": "99001122",
        "url": "https://www.magicbricks.com/propertyDetails/sparse&id=99001122",
        "title": "2 BHK Flat in Whitefield",
        "purpose": "Sale",
        "type": "Apartment",
        "price": 9500000,
        "price_text": "95 Lac",
        "currency": "INR",
        "bedrooms": 2,
        "bathrooms": None,
        "carpet_area": None,
        "carpet_area_unit": None,
        "covered_area": None,
        "covered_area_unit": None,
        "plot_area": None,
        "plot_area_unit": None,
        "floor": None,
        "total_floors": None,
        "furnishing": None,
        "possession": None,
        "locality": "Whitefield",
        "city": "Bangalore",
    }
    body = mb_body(sparse, fetched_at="2026-12-03T07:10:00Z")
    p = MagicbricksProvider(KEY, client=client(lambda r: httpx.Response(200, json=body)))
    r = run(p.search(SearchCriteria(location="Whitefield, Bangalore", configuration="2 BHK")))
    assert r.excluded == {}
    (item,) = r.listings
    assert item.ref.key == "apish_magicbricks:property:99001122"
    assert item.url == sparse["url"]
    assert item.source_label == "Magicbricks listing (via the API.SH data service)"
    expected_ts = datetime(2026, 12, 3, 7, 10, tzinfo=timezone.utc)
    assert r.fetched_at == expected_ts and item.fetched_at == expected_ts
    assert item.bathrooms is None and item.area_text is None and item.carpet_sqft is None
    assert item.floor is None and item.total_floors is None


def test_magicbricks_reads_covered_area_plot_area_and_unit_variants():
    carpet_dot = dict(MB_RECORD, id="1", carpet_area=1200, carpet_area_unit="Sq.Ft.", locality="Whitefield")
    covered = dict(
        MB_RECORD, id="2", carpet_area=None, carpet_area_unit=None,
        covered_area=1450, covered_area_unit="Sq-ft", locality="Whitefield",
        bathrooms=None, floor=None, total_floors=None, verified=True,
    )
    plot = dict(
        MB_RECORD, id="3", carpet_area=None, carpet_area_unit=None,
        covered_area=None, covered_area_unit=None,
        plot_area=2400, plot_area_unit="sqft", locality="Whitefield",
        verified=False,
    )
    missing_unit = dict(
        MB_RECORD, id="4", carpet_area=None, carpet_area_unit=None,
        covered_area=1450, covered_area_unit=None,
        plot_area=None, plot_area_unit="sqft", locality="Whitefield",
        verified="yes",  # wrong type: ignored
    )
    p = MagicbricksProvider(
        KEY,
        client=client(lambda r: httpx.Response(200, json=mb_body(carpet_dot, covered, plot, missing_unit))),
    )
    r = run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    by_id = {item.ref.external_id: item for item in r.listings}
    assert by_id["1"].area_text == "1200 sq ft carpet" and by_id["1"].carpet_sqft == 1200.0
    assert by_id["2"].area_text == "1450 sq ft covered" and by_id["2"].carpet_sqft is None
    assert by_id["2"].covered_area == 1450.0 and by_id["2"].covered_area_unit == "Sq-ft"
    assert by_id["2"].bathrooms is None and by_id["2"].floor is None and by_id["2"].total_floors is None
    assert by_id["2"].verified is True
    assert by_id["3"].area_text == "2400 sq ft plot" and by_id["3"].carpet_sqft is None
    assert by_id["3"].plot_area == 2400.0 and by_id["3"].plot_area_unit == "sqft"
    assert by_id["3"].verified is False
    assert by_id["4"].area_text is None and by_id["4"].carpet_sqft is None
    assert by_id["4"].covered_area == 1450.0 and by_id["4"].covered_area_unit is None
    assert by_id["4"].plot_area is None and by_id["4"].plot_area_unit is None
    assert by_id["4"].verified is None


def test_magicbricks_locality_matching_preserves_conservative_rules():
    kept = [
        dict(MB_RECORD, id="k1", locality="Whitefield"),
        dict(MB_RECORD, id="k2", locality="Whitefield, Bangalore"),
        dict(MB_RECORD, id="k3", locality="White Field"),
        dict(MB_RECORD, id="k4", locality="Whitefield Phase 2"),
        dict(MB_RECORD, id="k5", locality="ITPL, Whitefield"),
    ]
    dropped = [
        dict(MB_RECORD, id="d1", locality="Kadugodi"),
        dict(MB_RECORD, id="d2", locality="Varthur"),
        dict(MB_RECORD, id="d3", locality="Hagadur"),
        dict(MB_RECORD, id="d4", locality="Hoodi"),
        dict(MB_RECORD, id="d5", locality=None),
    ]
    p = MagicbricksProvider(
        KEY, client=client(lambda r: httpx.Response(200, json=mb_body(*(kept + dropped))))
    )
    r = run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert [l.ref.external_id for l in r.listings] == ["k1", "k2", "k3", "k4", "k5"]
    assert r.excluded == {EXCLUDED_LOCALITY_NOT_MATCHED: 5}


def test_magicbricks_page_two_sends_page_param_and_reports_paging():
    seen = {}

    def handler(request):
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=mb_body(MB_RECORD, page=2, total=1633, next_page=3))

    p = MagicbricksProvider(KEY, client=client(handler))
    r = run(p.search(SearchCriteria(location="Juhu, Mumbai", page=2)))
    assert seen["params"]["page"] == "2"
    assert r.upstream_page == 2 and r.upstream_total == 1633 and r.upstream_next_page == 3


# ------------------------------------------------------------------ NoBroker

NB_RENT = {
    "id": "8aa9b8499ca4c64b019ca739be6651a5",
    "url": "https://www.nobroker.in/property/x/detail",
    "title": "1 BHK Flat In Raghu Nivas for Rent In Arekere",
    "kind": "RENT", "type": "1 BHK", "rent": 16000, "price": None, "bathrooms": 1,
    "balconies": 0, "floor": 1, "total_floors": 4, "furnishing": "Semi",
    "society": "Raghu Nivas", "locality": "Arekere", "city": "bangalore",
    "latitude": 12.9716, "longitude": 77.5946, "size_sqft": 450,
}


def nb_body(*records):
    return {"total": 506, "page": 1, "count": len(records), "next_page": 2,
            "results": list(records), "cached": False, "credits_used": 1}


def test_nobroker_sale_search_sends_kind_buy_and_city_locality_params():
    sale = dict(NB_RENT, id="s1", kind="SELL", rent=None, price=9500000,
                title="2 BHK Flat for Sale", type="2 BHK", locality="Whitefield")
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-api-key")
        seen["params"] = dict(request.url.params)
        return httpx.Response(200, json=nb_body(sale))

    p = NoBrokerProvider(KEY, client=client(handler))
    r = run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert seen["key"] == KEY and KEY not in seen["url"]
    assert seen["url"].startswith("https://api.api.sh/nobroker/v1/search?")
    assert seen["params"] == {
        "city": "bangalore", "location": "Whitefield", "kind": "buy",
    }
    (item,) = r.listings
    assert item.ref.external_id == "s1" and item.price == Decimal(9500000)
    assert item.bedrooms == 2 and item.area_text == "450 sq ft"


def test_nobroker_city_only_omits_location_and_page_sent_only_after_page_one():
    p = NoBrokerProvider(KEY, client=client(lambda r: httpx.Response(200, json=nb_body())))
    assert p.build_params(SearchCriteria(location="Bangalore")) == {
        "city": "bangalore", "kind": "buy",
    }
    assert p.build_params(SearchCriteria(location="Bangalore", page=2)) == {
        "city": "bangalore", "kind": "buy", "page": "2",
    }
    with pytest.raises(InventoryRequestError):
        p.build_params(SearchCriteria(location="Whitefield"))


def test_nobroker_retains_sale_and_excludes_rent_missing_and_unexpected_purposes():
    sale_sell = dict(NB_RENT, id="s1", kind="SELL", rent=None, price=9500000,
                     title="2 BHK Flat for Sale", type="2 BHK", locality="Whitefield")
    sale_buy = dict(sale_sell, id="s2", kind="buy")
    missing_kind = dict(sale_sell, id="u1", kind=None)
    unexpected_kind = dict(sale_sell, id="u2", kind="COMMERCIAL_RENT")
    p = NoBrokerProvider(
        KEY,
        client=client(lambda r: httpx.Response(
            200, json=nb_body(NB_RENT, sale_sell, sale_buy, missing_kind, unexpected_kind)
        )),
    )
    r = run(p.search(SearchCriteria(location="Bangalore")))
    assert [l.ref.external_id for l in r.listings] == ["s1", "s2"]
    assert r.excluded == {EXCLUDED_WRONG_PURPOSE: 3}


def test_nobroker_filters_the_place_locally_as_a_defensive_check():
    sale = dict(NB_RENT, id="s1", kind="SELL", price=9500000, locality="Whitefield")
    away = dict(sale, id="s2", locality="Arekere")
    p = NoBrokerProvider(
        KEY, client=client(lambda r: httpx.Response(200, json=nb_body(sale, away)))
    )
    r = run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert [l.ref.external_id for l in r.listings] == ["s1"]
    assert r.excluded == {EXCLUDED_LOCALITY_NOT_MATCHED: 1}


def test_nobroker_four_plus_bhk_excluded_from_2bhk_and_3bhk_but_unknown_for_4bhk():
    from backend.services.inventory.service import InventorySearchService
    from backend.services.inventory.validation import MISMATCH, UNKNOWN, check_bedrooms

    two_bhk = dict(NB_RENT, id="n2", kind="SELL", price=9000000, type="2 BHK", locality="Whitefield")
    four_plus = dict(NB_RENT, id="n4p", kind="SELL", price=36200000, type="4+ BHK", locality="Whitefield")
    missing_type = dict(NB_RENT, id="n_none", kind="SELL", price=8000000, type=None, locality="Whitefield")

    p = NoBrokerProvider(
        KEY, client=client(lambda r: httpx.Response(200, json=nb_body(two_bhk, four_plus, missing_type)))
    )
    raw = run(p.search(SearchCriteria(location="Whitefield, Bangalore", configuration="2 BHK")))
    by_id = {item.ref.external_id: item for item in raw.listings}

    assert by_id["n2"].bedrooms == 2 and by_id["n2"].bedrooms_min is None
    assert by_id["n4p"].bedrooms is None and by_id["n4p"].bedrooms_min == 4
    assert by_id["n_none"].bedrooms is None and by_id["n_none"].bedrooms_min is None

    assert check_bedrooms(by_id["n4p"], "2 BHK") == MISMATCH
    assert check_bedrooms(by_id["n4p"], "3 BHK") == MISMATCH
    assert check_bedrooms(by_id["n4p"], "4 BHK") == UNKNOWN
    assert check_bedrooms(by_id["n_none"], "2 BHK") == UNKNOWN

    filtered_2 = InventorySearchService._postprocess(
        raw, SearchCriteria(location="Whitefield, Bangalore", configuration="2 BHK"), True
    )
    assert [l.ref.external_id for l in filtered_2.listings] == ["n2", "n_none"]
    assert filtered_2.excluded == {"bedrooms_mismatch": 1}

    filtered_3 = InventorySearchService._postprocess(
        raw, SearchCriteria(location="Whitefield, Bangalore", configuration="3 BHK"), True
    )
    assert [l.ref.external_id for l in filtered_3.listings] == ["n_none"]
    assert filtered_3.excluded == {"bedrooms_mismatch": 2}


# ---------------------------------------------------------------- Square Yards

SY_ITEM = {
    "id": 9306882, "url": "https://www.squareyards.com/x/9306882",
    "title": "2 BHK Apartment For Sale in Ashford Royale", "listing_type": "sale",
    "price": 18200000, "price_display": "₹ 1.82 Cr", "currency": "INR",
    "unit_type": "2 BHK", "bedrooms": 2, "bathrooms": 2, "area": 650,
    "area_unit": "sqft", "property_type": "Apartment", "city": "Mumbai",
    "locality": "Nahur", "locality_id": 2823,
}


def sy_body(*items, has_more=True):
    return {"success": True,
            "data": {"items": list(items), "page": 1, "per_page": 25, "total": 7838,
                     "has_more": has_more},
            "meta": {"endpoint_family": "search", "billable": True}}


def test_squareyards_uses_its_own_header_and_documented_params():
    seen = {}

    def handler(request):
        seen["key"] = request.headers.get("x-api-key")
        seen["params"] = dict(request.url.params)
        seen["url"] = str(request.url)
        return httpx.Response(200, json=sy_body(SY_ITEM))

    p = SquareYardsProvider(KEY, client=client(handler))
    r = run(p.search(SearchCriteria(location="Nahur, Mumbai", configuration="2 BHK",
                                    min_budget=Decimal(10000000), max_budget=Decimal(20000000))))
    assert seen["key"] == KEY and KEY not in seen["url"]
    assert seen["url"].startswith("https://scrappa.co/api/squareyards/v1/search?")
    assert seen["params"] == {"city": "Mumbai", "category": "buy", "bedrooms": "2",
                              "min_price": "10000000", "max_price": "20000000"}
    (item,) = r.listings
    assert item.ref.key == "scrappa_squareyards:property:9306882"
    assert item.price == Decimal(18200000) and item.area_text == "650 sqft"
    assert r.upstream_total == 7838 and r.upstream_next_page == 2
    assert r.credits_used is None  # the page states no per-call credit


def test_squareyards_no_more_pages_and_rent_records():
    rent = dict(SY_ITEM, id=2, listing_type="rent")
    p = SquareYardsProvider(
        KEY, client=client(lambda r: httpx.Response(200, json=sy_body(SY_ITEM, rent, has_more=False)))
    )
    r = run(p.search(SearchCriteria(location="Mumbai")))
    assert r.upstream_next_page is None and len(r.listings) == 1
    assert r.excluded == {EXCLUDED_WRONG_PURPOSE: 1}


def test_squareyards_404_is_an_error_not_a_no_match():
    p = SquareYardsProvider(KEY, client=client(lambda r: httpx.Response(404, json={"error": "x"})))
    with pytest.raises(InventoryAPIError):
        run(p.search(SearchCriteria(location="Mumbai")))


def test_squareyards_bad_shape_is_a_response_error():
    p = SquareYardsProvider(KEY, client=client(lambda r: httpx.Response(200, json={"success": True})))
    with pytest.raises(InventoryResponseError):
        run(p.search(SearchCriteria(location="Mumbai")))


def test_squareyards_bedroom_normalization_preserves_numeric_and_parses_four_plus():
    numeric_no_unit = dict(SY_ITEM, id=101, bedrooms=3, unit_type=None)
    numeric_conflicting = dict(SY_ITEM, id=102, bedrooms=3, unit_type="2 BHK")
    four_plus = dict(SY_ITEM, id=103, bedrooms=None, unit_type="4+ BHK")
    missing_both = dict(SY_ITEM, id=104, bedrooms=None, unit_type=None)
    p = SquareYardsProvider(
        KEY,
        client=client(
            lambda r: httpx.Response(
                200, json=sy_body(numeric_no_unit, numeric_conflicting, four_plus, missing_both)
            )
        ),
    )
    r = run(p.search(SearchCriteria(location="Nahur, Mumbai")))
    by_id = {l.ref.external_id: l for l in r.listings}
    assert by_id["101"].bedrooms == 3 and by_id["101"].bedrooms_min is None
    assert by_id["102"].bedrooms == 3 and by_id["102"].bedrooms_min is None
    assert by_id["103"].bedrooms is None and by_id["103"].bedrooms_min == 4
    assert by_id["104"].bedrooms is None and by_id["104"].bedrooms_min is None


# ------------------------------------------------------------------- shared

def test_locality_match_uses_squashed_names_and_unknown_never_matches():
    assert locality_matches("Whitefield", "Whitefield, Bangalore")
    assert locality_matches(None, None)
    assert not locality_matches("Whitefield", "Arekere")
    assert not locality_matches("Whitefield", None)


def test_registry_marks_documentation_verified_but_not_approved():
    for key in ("magicbricks", "nobroker", "squareyards"):
        spec = PROVIDER_SPECS[key]
        assert spec.adapter_verified and spec.compliance is ComplianceStatus.DOCUMENTATION_VERIFIED
    assert not PROVIDER_SPECS["housing"].adapter_verified


def test_all_new_providers_are_off_by_default():
    assert not config.PROVIDER_MAGICBRICKS_ENABLED
    assert not config.PROVIDER_NOBROKER_ENABLED
    assert not config.PROVIDER_SQUAREYARDS_ENABLED


def test_building_the_real_adapters_through_the_executor_factories(monkeypatch):
    from backend.orchestrator.services import tool_executor as te

    monkeypatch.setattr(config, "PROVIDER_MAGICBRICKS_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_NOBROKER_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_SQUAREYARDS_ENABLED", True)
    monkeypatch.setattr(config, "APISH_API_KEY", KEY)
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "")
    providers = build_providers({
        "99acres": te._create_live_provider,
        "magicbricks": te._create_magicbricks_provider,
        "nobroker": te._create_nobroker_provider,
        "squareyards": te._create_squareyards_provider,
    })
    assert isinstance(providers["magicbricks"], MagicbricksProvider)
    assert isinstance(providers["nobroker"], NoBrokerProvider)
    assert isinstance(providers["squareyards"], SquareYardsProvider)
    assert KEY not in repr(providers["magicbricks"])
    # No Scrappa key: it reports not configured instead of calling out.
    with pytest.raises(InventoryConfigError):
        run(providers["squareyards"].search(SearchCriteria(location="Mumbai")))
