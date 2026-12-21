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
from backend.services.inventory.models import EXCLUDED_PROJECT_RECORDS
from backend.services.inventory.portal_adapters import (
    EXCLUDED_LOCALITY_NOT_MATCHED,
    EXCLUDED_WRONG_PURPOSE,
    HOUSING_LABEL,
    HOUSING_SOURCE,
    HousingComProvider,
    MagicbricksProvider,
    NoBrokerProvider,
    SquareYardsProvider,
    locality_matches,
    possession_from_magicbricks,
)
from backend.services.inventory.provider_registry import (
    PROVIDER_SPECS,
    ComplianceStatus,
    StubProvider,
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


def test_housing_uses_scrappa_headers_and_excludes_projects_rent_pg_commercial():
    seen = {}

    def handler(request):
        if request.url.path.endswith("/autocomplete"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "city": "Bangalore",
                        "query": "Whitefield",
                        "results": [
                            {
                                "id": "loc-wf",
                                "name": "Whitefield, Bangalore",
                                "type": "locality",
                                "canonical": "/in/buy/bangalore/whitefield-gid/",
                                "usable_in_search": True,
                            }
                        ],
                    },
                    "meta": {"billable": True, "endpoint_family": "autocomplete"},
                },
            )
        seen["key"] = request.headers.get("x-api-key")
        seen["accept"] = request.headers.get("accept")
        seen["params"] = dict(request.url.params)
        seen["url"] = str(request.url)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "listings": [
                        {
                            "listing_id": "hc-1",
                            "title": "2 BHK Apartment in Whitefield",
                            "url": "https://housing.com/in/buy/resale/hc-1",
                            "listing_type": "buy",
                            "property_type": "apartment",
                            "price": {"amount": 12500000, "currency": "INR", "display": "₹1.25 Cr"},
                            "bedrooms": "2",
                            "area": {"built_up": 1150, "unit": "sqft", "display": "1,150 sq ft"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                            "bathrooms": 2,
                            "furnishing": "Unfurnished",
                        },
                        {
                            "listing_id": "hc-2",
                            "title": "4+ BHK Villa in Whitefield",
                            "url": "https://housing.com/in/buy/resale/hc-2",
                            "listing_type": "resale",
                            "property_type": "villa",
                            "price": {"amount": 32000000, "currency": "INR", "display": "₹3.2 Cr"},
                            "bedrooms": "5+",
                            "area": {"built_up": 3200, "unit": "sqft", "display": "3,200 sq ft"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                        {
                            "listing_id": "hc-3",
                            "title": "1 RK Studio in Whitefield",
                            "url": "https://housing.com/in/buy/resale/hc-3",
                            "listing_type": "buy",
                            "property_type": "studio",
                            "price": {"amount": 4500000, "currency": "INR", "display": "₹45 Lac"},
                            "bedrooms": "1rk",
                            "area": {"built_up": 350, "unit": "sqft", "display": "350 sq ft"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                        {
                            "listing_id": "hc-proj-1",
                            "title": "Prestige New Project",
                            "listing_kind": "project",
                            "is_project": True,
                            "price": {"min": 8000000, "max": 18000000, "currency": "INR"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                        {
                            "listing_id": "hc-proj-2",
                            "title": "Brigade Range Project",
                            "listing_type": "buy",
                            "price": {"min": 9000000, "max": 15000000, "currency": "INR"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                        {
                            "listing_id": "hc-rent",
                            "title": "2 BHK for Rent",
                            "listing_type": "rent",
                            "price": {"amount": 45000, "currency": "INR", "display": "₹45,000/mo"},
                            "bedrooms": "2",
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                        {
                            "listing_id": "hc-pg",
                            "title": "PG Accommodation",
                            "listing_type": "buy",
                            "property_type": "PG / Co-living",
                            "price": {"amount": 12000, "currency": "INR", "display": "₹12,000/mo"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                        {
                            "listing_id": "hc-comm",
                            "title": "Commercial Office",
                            "listing_type": "buy",
                            "property_type": "Commercial Office",
                            "price": {"amount": 20000000, "currency": "INR", "display": "₹2 Cr"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                        {
                            "listing_id": "hc-missing-purpose",
                            "title": "Unlabelled Listing",
                            "price": {"amount": 9000000, "currency": "INR", "display": "₹90 Lac"},
                            "location": {"city": {"name": "Bangalore"}, "locality": {"name": "Whitefield"}},
                        },
                    ],
                    "page": 1,
                    "size": 25,
                    "count": 9,
                    "has_more": True,
                    "total_count": 50,
                },
                "meta": {"rows_removed_by_guard": 2},
            },
        )

    p = HousingComProvider(KEY, client=client(handler), require_credit_scope=False)
    r = run(
        p.search(
            SearchCriteria(
                location="Whitefield, Bangalore",
                configuration="2 BHK",
                min_budget=Decimal(10000000),
                max_budget=Decimal(20000000),
            )
        )
    )
    assert seen["key"] == KEY and KEY not in seen["url"]
    assert seen["accept"] == "application/json"
    assert seen["url"].startswith("https://scrappa.co/api/housing-com/search?")
    assert seen["params"] == {
        "service": "buy",
        "city": "Bengaluru",
        "canonical": "/in/buy/bangalore/whitefield-gid/",
        "bedrooms": "2",
        "price_min": "10000000",
        "price_max": "20000000",
    }
    assert r.excluded == {
        EXCLUDED_PROJECT_RECORDS: 2,
        EXCLUDED_WRONG_PURPOSE: 4,  # rent, pg, commercial, missing-purpose
    }
    assert r.upstream_total == 50 and r.upstream_next_page == 2
    assert r.credits_used is None
    by_id = {item.ref.external_id: item for item in r.listings}
    # Provider returns all non-excluded records; budget filtering happens in service layer
    assert set(by_id) == {"hc-1", "hc-2", "hc-3"}
    assert by_id["hc-1"].ref.key == f"{HOUSING_SOURCE}:property:hc-1"
    assert by_id["hc-1"].source_label == HOUSING_LABEL
    assert by_id["hc-1"].price == Decimal(12500000)
    assert by_id["hc-1"].currency == "INR"
    assert by_id["hc-1"].price_text == "₹1.25 Cr"
    assert by_id["hc-1"].bedrooms == 2
    assert by_id["hc-1"].bedrooms_min is None
    assert by_id["hc-1"].area_text == "1,150 sq ft"
    assert by_id["hc-1"].builtup_sqft == 1150.0
    assert by_id["hc-1"].carpet_sqft is None  # built-up not mapped to carpet
    assert by_id["hc-1"].bathrooms == 2
    assert by_id["hc-1"].furnishing == "Unfurnished"
    assert by_id["hc-1"].locality == "Whitefield"
    assert by_id["hc-1"].city == "Bangalore"
    assert by_id["hc-2"].bedrooms is None and by_id["hc-2"].bedrooms_min == 5
    assert by_id["hc-2"].price == Decimal(32000000)
    assert by_id["hc-2"].property_type_text == "villa"
    assert KEY not in repr(p)


# ------------------------------------------------------------------- shared

def test_locality_match_uses_squashed_names_and_unknown_never_matches():
    assert locality_matches("Whitefield", "Whitefield, Bangalore")
    assert locality_matches(None, None)
    assert not locality_matches("Whitefield", "Arekere")
    assert not locality_matches("Whitefield", None)


def test_registry_marks_documentation_verified_but_not_approved():
    for key in ("magicbricks", "nobroker", "squareyards", "housing"):
        spec = PROVIDER_SPECS[key]
        assert spec.adapter_verified and spec.compliance is ComplianceStatus.DOCUMENTATION_VERIFIED
        assert spec.compliance is not ComplianceStatus.APPROVED_FOR_PRODUCTION


def test_all_new_providers_are_off_by_default():
    assert not config.PROVIDER_MAGICBRICKS_ENABLED
    assert not config.PROVIDER_NOBROKER_ENABLED
    assert not config.PROVIDER_SQUAREYARDS_ENABLED
    assert not config.PROVIDER_HOUSING_ENABLED


def test_building_the_real_adapters_through_the_executor_factories(monkeypatch):
    from backend.orchestrator.services import tool_executor as te

    monkeypatch.setattr(config, "PROVIDER_MAGICBRICKS_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_NOBROKER_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_SQUAREYARDS_ENABLED", True)
    monkeypatch.setattr(config, "PROVIDER_HOUSING_ENABLED", True)
    monkeypatch.setattr(config, "APISH_API_KEY", KEY)
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "")
    providers = build_providers({
        "99acres": te._create_live_provider,
        "magicbricks": te._create_magicbricks_provider,
        "nobroker": te._create_nobroker_provider,
        "squareyards": te._create_squareyards_provider,
        "housing": te._create_housing_provider,
    })
    assert isinstance(providers["magicbricks"], MagicbricksProvider)
    assert isinstance(providers["nobroker"], NoBrokerProvider)
    assert isinstance(providers["squareyards"], SquareYardsProvider)
    assert isinstance(providers["housing"], HousingComProvider)
    assert KEY not in repr(providers["magicbricks"])
    # No Scrappa key: both Scrappa adapters report not configured instead of calling out.
    with pytest.raises(InventoryConfigError):
        run(providers["squareyards"].search(SearchCriteria(location="Mumbai")))
    with pytest.raises(InventoryConfigError):
        run(providers["housing"].search(SearchCriteria(location="Mumbai")))


def test_squareyards_autocomplete_forwards_locality_id_and_excludes_non_locality_types():
    from backend.services.inventory.portal_adapters import LocalityCache

    requests_seen: list[tuple[str, dict, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append((request.url.path, dict(request.url.params), dict(request.headers)))
        if request.url.path.endswith("/autocomplete"):
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "items": [
                            {"type": "project", "name": "Whitefield", "locality_id": 111, "city": "Bangalore"},
                            {"type": "builder", "name": "Whitefield", "locality_id": 222, "city": "Bangalore"},
                            {"type": "locality", "name": "Whitefield", "locality_id": 333, "city": "Mumbai"},  # city mismatch
                            {"type": "locality", "name": "Whitefield", "locality_id": "bad", "city": "Bangalore"},  # invalid id
                            {"type": "locality", "name": "Whitefield", "locality_id": True, "city": "Bangalore"},  # bool id
                            {"type": "locality", "name": "H.S.R. Layout", "locality_id": 444, "city": "Bangalore"},
                            {"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"},
                        ]
                    },
                },
            )
        return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

    cache = LocalityCache()
    p = SquareYardsProvider(KEY, client=client(handler), locality_cache=cache, require_credit_scope=False)
    r = run(
        p.search(
            SearchCriteria(
                location="Whitefield, Bangalore",
                configuration="2 BHK",
                min_budget=Decimal(10000000),
                max_budget=Decimal(20000000),
                page=2,
            )
        )
    )
    assert len(r.listings) == 1
    assert len(requests_seen) == 2
    ac_path, ac_params, ac_headers = requests_seen[0]
    assert ac_path == "/api/squareyards/v1/autocomplete"
    assert ac_headers["x-api-key"] == KEY
    assert ac_headers["accept"] == "application/json"
    assert ac_params == {"q": "Whitefield", "city": "Bangalore", "category": "buy"}

    search_path, search_params, _ = requests_seen[1]
    assert search_path == "/api/squareyards/v1/search"
    assert search_params["locality"] == "555"
    assert "locality_id" not in search_params
    assert search_params["city"] == "Bangalore"
    assert search_params["category"] == "buy"
    assert search_params["bedrooms"] == "2"
    assert search_params["min_price"] == "10000000"
    assert search_params["max_price"] == "20000000"
    assert search_params["page"] == "2"


def test_squareyards_autocomplete_normalized_match_cache_hit_isolation_and_ttl():
    from backend.services.inventory.portal_adapters import LocalityCache

    now = [1000.0]
    ac_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ac_calls
        if request.url.path.endswith("/autocomplete"):
            ac_calls += 1
            q = request.url.params.get("q", "")
            city = request.url.params.get("city", "")
            if city == "Bangalore" and "hsr" in q.lower():
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "items": [
                                {"type": "locality", "name": "H.S.R. Layout", "locality_id": 777, "city": "Bangalore"}
                            ]
                        },
                    },
                )
            if city == "Pune":
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "items": [
                                {"type": "locality", "name": "Kothrud", "locality_id": 888, "city": "Pune"}
                            ]
                        },
                    },
                )
            return httpx.Response(200, json={"success": True, "data": {"items": []}})
        loc = request.url.params.get("locality")
        name = "HSR Layout" if loc == "777" else "Kothrud"
        city = request.url.params.get("city", "Bangalore")
        return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality=name, city=city)))

    cache = LocalityCache(positive_ttl_seconds=100.0, negative_ttl_seconds=10.0, clock=lambda: now[0])
    p = SquareYardsProvider(KEY, client=client(handler), locality_cache=cache, require_credit_scope=False)

    # First call resolves H.S.R. Layout -> 777
    run(p.search(SearchCriteria(location="HSR Layout, Bangalore")))
    assert ac_calls == 1
    # Second call hits cache -> no autocomplete request
    run(p.search(SearchCriteria(location="HSR Layout, Bangalore")))
    assert ac_calls == 1
    # Different city/locality does not collide -> triggers new autocomplete
    run(p.search(SearchCriteria(location="Kothrud, Pune")))
    assert ac_calls == 2
    # After TTL expiry, re-fetches autocomplete
    now[0] += 101.0
    run(p.search(SearchCriteria(location="HSR Layout, Bangalore")))
    assert ac_calls == 3


@pytest.mark.parametrize(
    "ac_response",
    [
        # Empty match
        httpx.Response(200, json={"success": True, "data": {"items": []}}),
        # Ambiguous conflicting exact matches
        httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "items": [
                        {"type": "locality", "name": "Whitefield", "locality_id": 10, "city": "Bangalore"},
                        {"type": "locality", "name": "Whitefield", "locality_id": 11, "city": "Bangalore"},
                    ]
                },
            },
        ),
        # Documented non-billable errors and 500
        httpx.Response(404, json={"error": "not found"}),
        httpx.Response(422, json={"error": "validation"}),
        httpx.Response(503, json={"error": "unavailable"}),
        httpx.Response(500, json={"error": "server"}),
    ],
)
def test_squareyards_autocomplete_fallbacks_to_city_wide_search(ac_response):
    from backend.services.inventory.portal_adapters import LocalityCache

    seen_search_params: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/autocomplete"):
            return ac_response
        seen_search_params.append(dict(request.url.params))
        return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

    p = SquareYardsProvider(KEY, client=client(handler), locality_cache=LocalityCache(), require_credit_scope=False)
    r = run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert len(r.listings) == 1
    assert "locality" not in seen_search_params[0]
    assert seen_search_params[0]["city"] == "Bangalore"


def test_squareyards_autocomplete_timeout_and_concurrent_coalescing():
    from backend.services.inventory.portal_adapters import LocalityCache

    # 1) Timeout on autocomplete falls back safely to city-wide search
    seen_search: list[dict] = []

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/autocomplete"):
            raise httpx.ReadTimeout("slow autocomplete")
        seen_search.append(dict(request.url.params))
        return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

    p_to = SquareYardsProvider(KEY, client=client(timeout_handler), locality_cache=LocalityCache(), require_credit_scope=False)
    r_to = run(p_to.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert len(r_to.listings) == 1
    assert "locality" not in seen_search[0]

    # 2) Concurrent identical cache misses coalesce into 1 autocomplete call
    ac_calls = 0

    class _SlowAcTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal ac_calls
            if request.url.path.endswith("/autocomplete"):
                ac_calls += 1
                await asyncio.sleep(0.02)
                return httpx.Response(
                    200,
                    json={
                        "success": True,
                        "data": {
                            "items": [
                                {"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}
                            ]
                        },
                    },
                )
            assert request.url.params.get("locality") == "555"
            return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

    async def _concurrent():
        p = SquareYardsProvider(
            KEY,
            client=httpx.AsyncClient(transport=_SlowAcTransport()),
            locality_cache=LocalityCache(),
            require_credit_scope=False,
        )
        return await asyncio.gather(
            p.search(SearchCriteria(location="Whitefield, Bangalore")),
            p.search(SearchCriteria(location="Whitefield, Bangalore")),
        )

    r1, r2 = run(_concurrent())
    assert ac_calls == 1
    assert len(r1.listings) == 1 and len(r2.listings) == 1


def test_audit_singleflight_owner_cancellation_and_waiters():
    from backend.services.inventory.portal_adapters import LocalityCache

    async def _owner_cancelled_while_b_arrives():
        ac_started = asyncio.Event()
        release_ac = asyncio.Event()
        ac_calls = 0

        class _BlockingAcTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal ac_calls
                if request.url.path.endswith("/autocomplete"):
                    ac_calls += 1
                    ac_started.set()
                    await release_ac.wait()
                    return httpx.Response(
                        200,
                        json={
                            "success": True,
                            "data": {
                                "items": [
                                    {
                                        "type": "locality",
                                        "name": "Whitefield",
                                        "locality_id": 555,
                                        "city": "Bangalore",
                                    }
                                ]
                            },
                        },
                    )
                return httpx.Response(
                    200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore"))
                )

        cache = LocalityCache()
        p = SquareYardsProvider(
            KEY,
            client=httpx.AsyncClient(transport=_BlockingAcTransport()),
            locality_cache=cache,
            require_credit_scope=False,
        )
        task_a = asyncio.create_task(p.search(SearchCriteria(location="Whitefield, Bangalore")))
        await ac_started.wait()
        # Conversation B arrives while A's autocomplete is still blocked.
        task_b = asyncio.create_task(p.search(SearchCriteria(location="Whitefield, Bangalore")))
        await asyncio.sleep(0)  # allow task_b to enter coalesce()
        task_a.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task_a
        release_ac.set()
        res_b = await task_b
        # Clean up any leftover inflight tasks before asserting.
        pending = [t for t in cache._inflight.values() if not t.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        assert len(res_b.listings) == 1
        assert ac_calls == 1  # Exposes defect: owner popped inflight while task was still running!

    run(_owner_cancelled_while_b_arrives())


def test_audit_singleflight_non_owner_cancellation_and_exception_recovery():
    from backend.services.inventory.portal_adapters import LocalityCache

    async def _non_owner_and_exception():
        ac_started = asyncio.Event()
        release_ac = asyncio.Event()
        mode = "block_ok"
        ac_calls = 0

        class _Transport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal ac_calls
                if request.url.path.endswith("/autocomplete"):
                    ac_calls += 1
                    if mode == "block_ok":
                        ac_started.set()
                        await release_ac.wait()
                        return httpx.Response(
                            200,
                            json={
                                "success": True,
                                "data": {
                                    "items": [
                                        {
                                            "type": "locality",
                                            "name": "Whitefield",
                                            "locality_id": 555,
                                            "city": "Bangalore",
                                        }
                                    ]
                                },
                            },
                        )
                    if mode == "boom":
                        raise RuntimeError("unexpected transport boom")
                    return httpx.Response(
                        200,
                        json={
                            "success": True,
                            "data": {
                                "items": [
                                    {
                                        "type": "locality",
                                        "name": "Indiranagar",
                                        "locality_id": 666,
                                        "city": "Bangalore",
                                    }
                                ]
                            },
                        },
                    )
                return httpx.Response(
                    200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore"))
                )

        cache = LocalityCache()
        p = SquareYardsProvider(KEY, client=httpx.AsyncClient(transport=_Transport()), locality_cache=cache, require_credit_scope=False)
        owner = asyncio.create_task(p.search(SearchCriteria(location="Whitefield, Bangalore")))
        await ac_started.wait()
        waiter = asyncio.create_task(p.search(SearchCriteria(location="Whitefield, Bangalore")))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release_ac.set()
        res_owner = await owner
        assert len(res_owner.listings) == 1
        assert ac_calls == 1
        assert cache._inflight == {}

        # Exception in shared task cleans inflight and allows subsequent lookup.
        mode = "boom"
        with pytest.raises(RuntimeError):
            await p.search(SearchCriteria(location="Indiranagar, Bangalore"))
        assert cache._inflight == {}
        mode = "ok"
        res_after = await p.search(SearchCriteria(location="Indiranagar, Bangalore"))
        assert res_after.sent_params.get("locality") == "666"

    run(_non_owner_and_exception())


@pytest.mark.parametrize(
    "bad_body,expected_locality_param",
    [
        ({"success": True, "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}]}}, "555"),
        ({"success": False, "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}]}}, None),
        ({"data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}]}}, None),
        ({"success": None, "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}]}}, None),
        ({"success": "true", "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}]}}, None),
        ({"success": 1, "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}]}}, None),
        ({"success": True}, None),
        ({"success": True, "data": {}}, None),
        ({"success": True, "data": {"items": None}}, None),
        ({"success": True, "data": {"items": {"0": {}}}}, None),
        ({"success": True, "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 555.0, "city": "Bangalore"}]}}, None),
        ({"success": True, "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": 0, "city": "Bangalore"}]}}, None),
        ({"success": True, "data": {"items": [{"type": "locality", "name": "Whitefield", "locality_id": -5, "city": "Bangalore"}]}}, None),
    ],
)
def test_audit_strict_autocomplete_envelope_requires_boolean_success_true(
    bad_body, expected_locality_param
):
    from backend.services.inventory.portal_adapters import LocalityCache

    seen_search_params: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/autocomplete"):
            return httpx.Response(200, json=bad_body)
        seen_search_params.append(dict(request.url.params))
        return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

    p = SquareYardsProvider(KEY, client=client(handler), locality_cache=LocalityCache(), require_credit_scope=False)
    run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert seen_search_params[0].get("locality") == expected_locality_param


def test_audit_malformed_json_not_negatively_cached_and_lru_eviction():
    from backend.services.inventory.portal_adapters import LocalityCache

    now = [100.0]
    mode = ["malformed"]
    ac_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ac_calls
        if request.url.path.endswith("/autocomplete"):
            ac_calls += 1
            if mode[0] == "malformed":
                return httpx.Response(200, content=b"{bad json")
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "type": "locality",
                                "name": request.url.params["q"],
                                "locality_id": 555 + ac_calls,
                                "city": request.url.params["city"],
                            }
                        ]
                    },
                },
            )
        return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

    cache = LocalityCache(positive_ttl_seconds=86400.0, negative_ttl_seconds=3600.0, max_entries=2, clock=lambda: now[0])
    p = SquareYardsProvider(KEY, client=client(handler), locality_cache=cache, require_credit_scope=False)
    r1 = run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert "locality" not in r1.sent_params
    mode[0] = "ok"
    r2 = run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert r2.sent_params.get("locality") == str(555 + 2)  # malformed was NOT cached negatively

    # LRU max_entries=2 eviction
    run(p.search(SearchCriteria(location="Indiranagar, Bangalore")))
    run(p.search(SearchCriteria(location="Koramangala, Bangalore")))
    hit_wf, _ = cache.get(LocalityCache.make_key("Bangalore", "Whitefield", "buy"))
    assert not hit_wf  # evicted!


def test_audit_singleflight_all_waiters_cancelled_and_third_caller_and_close_safety():
    from backend.services.inventory.portal_adapters import LocalityCache

    async def _run():
        # 1) All waiters cancelled cancels underlying task and cleans inflight.
        ac_started = asyncio.Event()
        ac_cancelled = False

        class _WaitTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal ac_cancelled
                if request.url.path.endswith("/autocomplete"):
                    ac_started.set()
                    try:
                        await asyncio.sleep(5.0)
                    except asyncio.CancelledError:
                        ac_cancelled = True
                        raise
                return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

        cache1 = LocalityCache()
        p1 = SquareYardsProvider(
            KEY, client=httpx.AsyncClient(transport=_WaitTransport()),
            locality_cache=cache1, require_credit_scope=False,
        )
        t1 = asyncio.create_task(p1.search(SearchCriteria(location="Whitefield, Bangalore")))
        await ac_started.wait()
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1
        assert ac_cancelled is True
        assert cache1._inflight == {}

        # 2) Third caller arrives after owner cancellation while B is still waiting -> still 1 call.
        ac2_started = asyncio.Event()
        release2 = asyncio.Event()
        ac2_calls = 0

        class _ThirdTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal ac2_calls
                if request.url.path.endswith("/autocomplete"):
                    ac2_calls += 1
                    ac2_started.set()
                    await release2.wait()
                    return httpx.Response(
                        200,
                        json={
                            "success": True,
                            "data": {
                                "items": [
                                    {"type": "locality", "name": "Whitefield", "locality_id": 555, "city": "Bangalore"}
                                ]
                            },
                        },
                    )
                return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

        cache2 = LocalityCache()
        p2 = SquareYardsProvider(
            KEY, client=httpx.AsyncClient(transport=_ThirdTransport()),
            locality_cache=cache2, require_credit_scope=False,
        )
        ta = asyncio.create_task(p2.search(SearchCriteria(location="Whitefield, Bangalore")))
        await ac2_started.wait()
        tb = asyncio.create_task(p2.search(SearchCriteria(location="Whitefield, Bangalore")))
        await asyncio.sleep(0)
        ta.cancel()
        with pytest.raises(asyncio.CancelledError):
            await ta
        tc = asyncio.create_task(p2.search(SearchCriteria(location="Whitefield, Bangalore")))
        await asyncio.sleep(0)
        release2.set()
        rb, rc = await asyncio.gather(tb, tc)
        assert ac2_calls == 1
        assert rb.sent_params.get("locality") == "555"
        assert rc.sent_params.get("locality") == "555"
        assert cache2._inflight == {}

    run(_run())


def test_audit_default_require_credit_scope_blocks_unscoped_autocomplete_but_allows_cache():
    from backend.services.inventory.portal_adapters import LocalityCache

    ac_calls = 0
    seen_search: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal ac_calls
        if request.url.path.endswith("/autocomplete"):
            ac_calls += 1
            return httpx.Response(200, json={"success": True, "data": {"items": []}})
        seen_search.append(dict(request.url.params))
        return httpx.Response(200, json=sy_body(dict(SY_ITEM, locality="Whitefield", city="Bangalore")))

    cache = LocalityCache()
    # Default require_credit_scope=True (fail-closed!)
    p_default = SquareYardsProvider(KEY, client=client(handler), locality_cache=cache)
    assert p_default._require_credit_scope is True
    r1 = run(p_default.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert ac_calls == 0
    assert "locality" not in seen_search[0]
    assert len(r1.listings) == 1

    # Cache hit is still usable without an active credit scope
    cache.put(LocalityCache.make_key("Bangalore", "Whitefield", "buy"), 555)
    r2 = run(p_default.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert ac_calls == 0
    assert r2.sent_params.get("locality") == "555"
