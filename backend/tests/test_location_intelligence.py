# -*- coding: utf-8 -*-
"""Deterministic offline tests for Geoapify location intelligence foundation."""

from __future__ import annotations

import asyncio
import json
import math
import time

import httpx
import pytest

from backend.orchestrator.providers.mappls_provider import (
    GeocodedLocation as MapplsGeocodedLocation,
    MappslsProvider,
    NearbyPlace as MapplsNearbyPlace,
    NearbyResult as MapplsNearbyResult,
)
from backend.services.location_intelligence import (
    CANONICAL_AMENITY_CATEGORIES,
    BoundedTTLCache,
    DistanceType,
    GeoapifyProvider,
    GeocodedLocation,
    LocationAuthError,
    LocationBudgetExceededError,
    LocationIntelligenceService,
    LocationNetworkError,
    LocationPrecision,
    LocationRateLimitError,
    LocationResponseError,
    LocationTimeoutError,
    ResolutionStatus,
    UnsupportedAmenityCategoryError,
    normalize_amenity_category,
    redact_secrets,
    validate_coordinates,
    validate_distance,
)


WHITEFIELD_FIXTURE = {
    "results": [
        {
            "place_id": "gf_wf_1",
            "name": "Whitefield",
            "suburb": "Whitefield",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "postcode": "560066",
            "formatted": "Whitefield, Bengaluru, Karnataka 560066, India",
            "lat": 12.9698,
            "lon": 77.7500,
            "result_type": "suburb",
            "rank": {"match_type": "full_match", "confidence": 1},
        }
    ]
}

ELECTRONIC_CITY_FIXTURE = {
    "results": [
        {
            "place_id": "gf_ec_1",
            "name": "Electronic City",
            "suburb": "Electronic City",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "formatted": "Electronic City, Bengaluru, Karnataka, India",
            "lat": 12.8452,
            "lon": 77.6602,
            "result_type": "amenity",
            "rank": {"match_type": "inner_part", "confidence": 1},
        }
    ]
}

KANAKAPURA_FIXTURE = {
    "results": [
        {
            "place_id": "gf_kr_1",
            "name": "Kanakapura Road",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "formatted": "Kanakapura Road, Bengaluru, Karnataka, India",
            "lat": 12.8901,
            "lon": 77.5605,
            "result_type": "street",
            "rank": {"match_type": "full_match", "confidence": 1},
        }
    ]
}

PRESTIGE_FIXTURE = {
    "results": [
        {
            "place_id": "gf_ps_1",
            "name": "Prestige Shantiniketan",
            "suburb": "Whitefield",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "formatted": "Prestige Shantiniketan, Whitefield, Bengaluru, Karnataka, India",
            "lat": 12.9896,
            "lon": 77.7279,
            "result_type": "amenity",
            "rank": {"match_type": "full_match", "confidence": 1},
        }
    ]
}

PLACES_FIXTURE = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "properties": {
                "place_id": "gf_hosp_1",
                "name": "Manipal Hospital Whitefield",
                "formatted": "ITPL Main Rd, Whitefield, Bengaluru",
                "distance": 420,
            },
            "geometry": {"type": "Point", "coordinates": [77.7491, 12.9845]},
        },
        {
            "type": "Feature",
            "properties": {
                "place_id": "gf_hosp_2",
                "name": "On-site Clinic",
                "formatted": "Whitefield, Bengaluru",
                "distance": 0,
            },
            "geometry": {"type": "Point", "coordinates": [77.7500, 12.9698]},
        },
        {
            "type": "Feature",
            "properties": {
                "place_id": "gf_hosp_3",
                "name": "No Distance Clinic",
                "formatted": "Whitefield, Bengaluru",
            },
            "geometry": {"type": "Point", "coordinates": [77.7510, 12.9710]},
        },
    ],
}


def _mock_client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_geocode_success_and_india_country_filter():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["params"] = dict(request.url.params)
        return httpx.Response(200, json=WHITEFIELD_FIXTURE)

    async with GeoapifyProvider("test-secret-key", client=_mock_client(handler)) as provider:
        svc = LocationIntelligenceService(
            enabled=True, geoapify_enabled=True, geoapify_provider=provider
        )
        res = await svc.resolve_location("Whitefield, Bangalore", expected_city="Bangalore")

    assert captured["params"]["filter"] == "countrycode:in"
    assert captured["params"]["format"] == "json"
    assert res.status == ResolutionStatus.RESOLVED
    assert res.precision == LocationPrecision.LOCALITY
    assert res.selected is not None
    assert res.selected.city == "Bengaluru"
    assert res.selected.latitude == 12.9698
    assert res.selected.longitude == 77.7500


@pytest.mark.asyncio
async def test_nearby_lon_lat_ordering_and_distance_semantics():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["params"] = dict(request.url.params)
        return httpx.Response(200, json=PLACES_FIXTURE)

    async with GeoapifyProvider("test-secret-key", client=_mock_client(handler)) as provider:
        svc = LocationIntelligenceService(
            enabled=True, geoapify_enabled=True, geoapify_provider=provider
        )
        origin = GeocodedLocation(
            formatted_address="Whitefield, Bengaluru",
            latitude=12.9698,
            longitude=77.75,
            precision=LocationPrecision.LOCALITY,
        )
        res = await svc.nearby_facilities(origin, category="hospital", radius_meters=2500, limit=5)

    # Geoapify expects longitude before latitude in filter and bias
    assert captured["params"]["filter"] == "circle:77.75,12.9698,2500"
    assert captured["params"]["bias"] == "proximity:77.75,12.9698"
    assert captured["params"]["categories"] == "healthcare.hospital"
    assert res.origin_precision == LocationPrecision.LOCALITY
    assert res.distance_type == DistanceType.STRAIGHT_LINE_PROXIMITY
    assert len(res.places) == 3
    assert res.places[0].distance_meters == 420.0
    assert res.places[1].distance_meters == 0.0  # zero-distance preserved
    assert res.places[2].distance_meters is None  # missing distance stays None


@pytest.mark.asyncio
async def test_precision_rules_electronic_city_street_project_and_city_rejection():
    async def run_fixture(fixture, query, expected_city=None, project_name=None):
        def handler(_req):
            return httpx.Response(200, json=fixture)

        async with GeoapifyProvider("test-secret-key", client=_mock_client(handler)) as provider:
            svc = LocationIntelligenceService(
                enabled=True, geoapify_enabled=True, geoapify_provider=provider
            )
            if project_name:
                return await svc.resolve_project_address(project_name, city=expected_city)
            return await svc.resolve_location(query, expected_city=expected_city)

    # Electronic City (amenity + inner_part) must NOT auto-accept as locality center
    ec = await run_fixture(ELECTRONIC_CITY_FIXTURE, "Electronic City, Bengaluru", expected_city="Bengaluru")
    assert ec.status == ResolutionStatus.UNRESOLVED
    assert ec.precision == LocationPrecision.UNKNOWN

    # Kanakapura Road (street + full_match) -> STREET
    kr = await run_fixture(KANAKAPURA_FIXTURE, "Kanakapura Road, Bengaluru", expected_city="Bangalore")
    assert kr.status == ResolutionStatus.RESOLVED
    assert kr.precision == LocationPrecision.STREET

    # Prestige Shantiniketan (amenity + full_match + matching name) -> PROJECT
    ps = await run_fixture(PRESTIGE_FIXTURE, "Prestige Shantiniketan", expected_city="Bangalore", project_name="Prestige Shantiniketan")
    assert ps.status == ResolutionStatus.RESOLVED
    assert ps.precision == LocationPrecision.PROJECT

    # Incorrect city rejected
    wrong_city = await run_fixture(WHITEFIELD_FIXTURE, "Whitefield, Mumbai", expected_city="Mumbai")
    assert wrong_city.status == ResolutionStatus.UNRESOLVED


@pytest.mark.asyncio
async def test_ambiguous_candidates_detection():
    ambig_fixture = {
        "results": [
            {
                "place_id": "a1",
                "name": "MG Road",
                "city": "Bengaluru",
                "formatted": "MG Road, Bengaluru",
                "lat": 12.9756,
                "lon": 77.6066,
                "result_type": "street",
                "rank": {"match_type": "full_match", "confidence": 0.95},
            },
            {
                "place_id": "a2",
                "name": "MG Road",
                "city": "Bengaluru",
                "formatted": "MG Road Extension, Bengaluru",
                "lat": 13.0200,
                "lon": 77.6500,
                "result_type": "street",
                "rank": {"match_type": "full_match", "confidence": 0.93},
            },
        ]
    }

    async with GeoapifyProvider("k", client=_mock_client(lambda _r: httpx.Response(200, json=ambig_fixture))) as p:
        svc = LocationIntelligenceService(enabled=True, geoapify_enabled=True, geoapify_provider=p)
        res = await svc.resolve_location("MG Road, Bengaluru", expected_city="Bengaluru")
    assert res.status == ResolutionStatus.AMBIGUOUS
    assert res.selected is None
    assert len(res.candidates) == 2


def test_coordinate_and_distance_validation_and_categories():
    assert validate_coordinates(0.0, 0.0) == (0.0, 0.0)
    assert validate_coordinates(None, 77.5) == (None, None)
    assert validate_coordinates(True, 77.5) == (None, None)
    assert validate_coordinates(91.0, 77.5) == (None, None)
    assert validate_coordinates(12.9, 181.0) == (None, None)
    assert validate_coordinates(math.nan, 77.5) == (None, None)
    assert validate_coordinates(math.inf, 77.5) == (None, None)

    assert validate_distance(0) == 0.0
    assert validate_distance(None) is None
    assert validate_distance(-5) is None
    assert validate_distance(True) is None

    assert len(CANONICAL_AMENITY_CATEGORIES) == 16
    assert normalize_amenity_category("metro station").geoapify_category == "public_transport.subway"
    assert normalize_amenity_category("gym").geoapify_category == "sport.fitness"
    with pytest.raises(UnsupportedAmenityCategoryError):
        normalize_amenity_category("helipad")


@pytest.mark.asyncio
async def test_error_handling_and_api_key_redaction():
    secret = "super-secret-geoapify-key-123"
    for code, exc_cls in [
        (401, LocationAuthError),
        (403, LocationAuthError),
        (429, LocationRateLimitError),
        (400, LocationResponseError),
        (503, LocationResponseError),
    ]:
        async with GeoapifyProvider(secret, client=_mock_client(lambda _r, c=code: httpx.Response(c, json={}))) as p:
            with pytest.raises(exc_cls) as exc_info:
                await p.geocode("Whitefield")
            assert secret not in str(exc_info.value)

    def raise_timeout(_req):
        raise httpx.ReadTimeout("timed out")

    async with GeoapifyProvider(secret, client=_mock_client(raise_timeout)) as p:
        with pytest.raises(LocationTimeoutError):
            await p.geocode("Whitefield")

    def raise_net(_req):
        raise httpx.ConnectError(f"failed url https://api.geoapify.com/v1/geocode/search?apiKey={secret}")

    async with GeoapifyProvider(secret, client=_mock_client(raise_net)) as p:
        with pytest.raises(LocationNetworkError) as exc_info:
            await p.geocode("Whitefield")
        assert secret not in str(exc_info.value)

    async with GeoapifyProvider(secret, client=_mock_client(lambda _r: httpx.Response(200, content=b"{bad json"))) as p:
        with pytest.raises(LocationResponseError):
            await p.geocode("Whitefield")

    assert secret not in redact_secrets(f"https://api.geoapify.com/v2/places?apiKey={secret}&limit=5", secret)


@pytest.mark.asyncio
async def test_cache_coalescing_budget_and_disabled_behavior():
    calls = {"n": 0}

    def handler(_req):
        calls["n"] += 1
        return httpx.Response(200, json=WHITEFIELD_FIXTURE)

    async with GeoapifyProvider("k", client=_mock_client(handler)) as p:
        svc = LocationIntelligenceService(
            enabled=True,
            geoapify_enabled=True,
            geoapify_provider=p,
            cache_enabled=True,
            cache_ttl_seconds=60,
            max_requests_per_conversation=2,
        )
        # 5 concurrent identical requests coalesce to 1 upstream call
        results = await asyncio.gather(*[
            svc.resolve_location("Whitefield, Bengaluru", expected_city="Bengaluru", conversation_id="conv-1")
            for _ in range(5)
        ])
        assert calls["n"] == 1
        assert svc.budget.used_for("conv-1") == 1
        assert any(r.cached for r in results)

        # Second distinct query uses 2nd budget slot
        await svc.resolve_location("Whitefield Phase 2, Bengaluru", expected_city="Bengaluru", conversation_id="conv-1")
        assert svc.budget.used_for("conv-1") == 2

        # Third distinct query exceeds conversation budget
        with pytest.raises(LocationBudgetExceededError):
            await svc.resolve_location("Brookefield, Bengaluru", expected_city="Bengaluru", conversation_id="conv-1")

    # Cache TTL expiration
    cache = BoundedTTLCache(max_entries=2, ttl_seconds=1)
    cache.set(("k1",), "v1")
    assert cache.get(("k1",)) == "v1"
    time.sleep(1.05)
    assert cache.get(("k1",)) is None

    # Disabled service makes zero HTTP calls
    disabled_svc = LocationIntelligenceService(enabled=False, geoapify_enabled=False)
    dres = await disabled_svc.resolve_location("Whitefield, Bengaluru")
    assert dres.status == ResolutionStatus.DISABLED


@pytest.mark.asyncio
async def test_mappls_compatibility_when_explicitly_selected():
    class StubMappls(MappslsProvider):
        def __init__(self):
            pass

        async def geocode(self, query: str):
            return MapplsGeocodedLocation(
                latitude=12.9716,
                longitude=77.5946,
                formatted_address="Whitefield, Bengaluru",
                eloc="ELOC1",
                locality="Whitefield",
                city="Bengaluru",
            )

        async def nearby_amenities(self, latitude: float, longitude: float, keyword: str, *, radius: int = 3000, limit: int = 10):
            return MapplsNearbyResult(
                places=[MapplsNearbyPlace(name="Mappls Hospital", distance=300, latitude=12.972, longitude=77.595, eloc="H1")],
                keyword=keyword,
            )

    svc = LocationIntelligenceService(
        enabled=True,
        primary_provider="mappls",
        mappls_provider=StubMappls(),
    )
    res = await svc.resolve_location("Whitefield, Bengaluru", expected_city="Bengaluru")
    assert res.status == ResolutionStatus.RESOLVED
    assert res.provider == "mappls"
    assert res.precision == LocationPrecision.LOCALITY
    nres = await svc.nearby_facilities(res.selected, category="hospital")
    assert nres.provider == "mappls"
    assert nres.places[0].distance_meters == 300.0


@pytest.mark.asyncio
async def test_similar_project_rejection_cancellation_isolation_and_log_redaction():
    # 1. Similar project name ("Prestige Lakeside Habitat" != "Prestige Shantiniketan")
    similar_fixture = {
        "results": [
            {
                "place_id": "gf_plh_1",
                "name": "Prestige Lakeside Habitat",
                "suburb": "Varthur",
                "city": "Bengaluru",
                "formatted": "Prestige Lakeside Habitat, Varthur, Bengaluru, Karnataka, India",
                "lat": 12.9369,
                "lon": 77.7438,
                "result_type": "amenity",
                "rank": {"match_type": "full_match", "confidence": 1},
            }
        ]
    }
    async with GeoapifyProvider("k", client=_mock_client(lambda _r: httpx.Response(200, json=similar_fixture))) as p:
        svc = LocationIntelligenceService(enabled=True, geoapify_enabled=True, geoapify_provider=p)
        res = await svc.resolve_project_address("Prestige Shantiniketan", city="Bengaluru")
        assert res.status == ResolutionStatus.UNRESOLVED

    # 2. Cancellation clears _inflight cleanly so subsequent requests succeed
    calls = {"n": 0}

    class SlowTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                await asyncio.sleep(0.5)
            return httpx.Response(200, json=WHITEFIELD_FIXTURE)

    async with httpx.AsyncClient(transport=SlowTransport()) as raw_client:
        p = GeoapifyProvider("k", client=raw_client)
        svc = LocationIntelligenceService(enabled=True, geoapify_enabled=True, geoapify_provider=p, max_requests_per_conversation=5)
        t1 = asyncio.create_task(svc.resolve_location("Whitefield, Bengaluru", expected_city="Bengaluru", conversation_id="conv-cancel"))
        await asyncio.sleep(0.02)
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(t1, timeout=2.0)
        assert len(svc._inflight) == 0
        res2 = await asyncio.wait_for(
            svc.resolve_location("Whitefield, Bengaluru", expected_city="Bengaluru", conversation_id="conv-cancel"),
            timeout=2.0,
        )
        assert res2.status == ResolutionStatus.RESOLVED

    # 3. Conversation budget isolation (conv-1 exhausted != conv-2 exhausted)
    async with GeoapifyProvider("k", client=_mock_client(lambda _r: httpx.Response(200, json=WHITEFIELD_FIXTURE))) as p:
        svc = LocationIntelligenceService(enabled=True, geoapify_enabled=True, geoapify_provider=p, max_requests_per_conversation=1)
        await svc.resolve_location("Whitefield, Bengaluru", conversation_id="conv-a")
        with pytest.raises(LocationBudgetExceededError):
            await svc.resolve_location("Indiranagar, Bengaluru", conversation_id="conv-a")
        res_b = await svc.resolve_location("Indiranagar, Bengaluru", conversation_id="conv-b")
        assert res_b.provider == "geoapify"

    # 4. httpx logger filter redacts apiKey
    import logging
    rec = logging.LogRecord("httpx", logging.INFO, "", 0, "HTTP Request: GET https://api.geoapify.com/v1/geocode/search?text=x&apiKey=secret999", (), None)
    httpx_logger = logging.getLogger("httpx")
    for flt in httpx_logger.filters:
        flt.filter(rec)
    assert "secret999" not in rec.getMessage()
    assert "[REDACTED]" in rec.getMessage()
