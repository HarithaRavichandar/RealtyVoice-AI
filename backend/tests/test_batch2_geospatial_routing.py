# -*- coding: utf-8 -*-
"""Batch 2 tests for geospatial routing, caching, fallback, and commute intelligence."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from backend.main import app
from backend.services.location_intelligence.commute import (
    CommuteDestination,
    evaluate_property_commutes,
)
from backend.services.location_intelligence.routing import (
    NormalizedRoute,
    RoutingProviderError,
    RoutingService,
    validate_coordinates,
)


def test_validate_coordinates_and_routing_cache_and_fallback():
    assert validate_coordinates(12.9716, 77.5946) == (12.9716, 77.5946)
    assert validate_coordinates(0, 0) is None
    assert validate_coordinates(95.0, 77.5) is None
    assert validate_coordinates("bad", 77.5) is None

    calls = {"primary": 0, "fallback": 0}

    class _FailPrimary:
        async def route(self, olat, olon, dlat, dlon, mode="driving", destination_precision="unknown"):
            calls["primary"] += 1
            raise RoutingProviderError("ORS 503", status_code=503, category="provider_error")

    class _OkFallback:
        async def route(self, olat, olon, dlat, dlon, mode="driving", destination_precision="unknown"):
            calls["fallback"] += 1
            return NormalizedRoute(
                origin_lat=olat,
                origin_lon=olon,
                dest_lat=dlat,
                dest_lon=dlon,
                travel_mode=mode,
                distance_meters=4200.0,
                duration_seconds=720.0,
                geometry=[[olat, olon], [dlat, dlon]],
                provider="geoapify",
                attribution="Routing by Geoapify",
                destination_precision=destination_precision,
                external_navigation_url="https://www.openstreetmap.org/directions",
            )

    svc = RoutingService(primary=_FailPrimary(), fallback=_OkFallback(), max_requests_per_conversation=3)
    r1 = asyncio.run(svc.get_route(12.97, 77.59, 12.98, 77.75, mode="driving", conversation_key="c1"))
    assert r1.provider == "geoapify"
    assert r1.cached is False
    assert calls == {"primary": 1, "fallback": 1}

    # Second identical call hits cache without calling providers
    r2 = asyncio.run(svc.get_route(12.97, 77.59, 12.98, 77.75, mode="driving", conversation_key="c1"))
    assert r2.cached is True
    assert calls == {"primary": 1, "fallback": 1}


def test_commute_evaluation_and_unknown_coordinates():
    class _StaticProvider:
        async def route(self, olat, olon, dlat, dlon, mode="driving", destination_precision="unknown"):
            return NormalizedRoute(
                origin_lat=olat,
                origin_lon=olon,
                dest_lat=dlat,
                dest_lon=dlon,
                travel_mode=mode,
                distance_meters=5000.0,
                duration_seconds=900.0,  # 15 min
                geometry=[[olat, olon], [dlat, dlon]],
                provider="openrouteservice",
                attribution="ORS",
            )

    svc = RoutingService(primary=_StaticProvider(), fallback=None)
    props = [
        {"property_id": 1, "latitude": 12.97, "longitude": 77.75},
        {"property_id": 2, "latitude": None, "longitude": None},
    ]
    dests = [
        CommuteDestination(name="Office", latitude=12.98, longitude=77.74, max_duration_minutes=30, weight=2.0),
    ]
    res = asyncio.run(evaluate_property_commutes(props, dests, svc, conversation_key="c2"))
    assert res[0].total_duration_minutes == 15.0
    assert res[0].weighted_duration_minutes == 30.0
    assert res[0].all_meet_limits is True
    assert res[0].unknown_count == 0

    assert res[1].unknown_count == 1
    assert res[1].total_duration_minutes is None
    assert res[1].per_destination[0].is_unknown is True


def test_location_route_and_commute_endpoints(monkeypatch):
    class _MockSvc:
        async def get_route(self, olat, olon, dlat, dlon, **kw):
            return NormalizedRoute(
                origin_lat=olat,
                origin_lon=olon,
                dest_lat=dlat,
                dest_lon=dlon,
                travel_mode=kw.get("mode", "driving"),
                distance_meters=3000.0,
                duration_seconds=600.0,
                geometry=[[olat, olon], [dlat, dlon]],
                provider="openrouteservice",
                attribution="ORS",
                external_navigation_url="https://www.openstreetmap.org/directions",
            )

    monkeypatch.setattr("backend.orchestrator.router._get_routing_service", lambda: _MockSvc())
    with TestClient(app) as client:
        r = client.post(
            "/api/location/route",
            json={"origin_lat": 12.97, "origin_lon": 77.59, "dest_lat": 12.98, "dest_lon": 77.75},
        )
        assert r.status_code == 200
        assert r.json()["route"]["distance_km"] == 3.0

        c = client.post(
            "/api/location/commute",
            json={
                "properties": [{"property_id": 101, "latitude": 12.97, "longitude": 77.75}],
                "destinations": [{"name": "ITPL", "latitude": 12.98, "longitude": 77.74, "max_duration_minutes": 20}],
            },
        )
        assert c.status_code == 200
        assert c.json()["commutes"][0]["all_meet_limits"] is True


def test_check_bedrooms_rejects_explicit_mismatch_in_title():
    from backend.services.inventory.models import Inventory, NormalizedProperty, RecordKind, SourceRef
    from backend.services.inventory.validation import MISMATCH, check_bedrooms

    villa_4bhk = NormalizedProperty(
        ref=SourceRef("nobroker", RecordKind.PROPERTY, "NB-4BHK"),
        inventory=Inventory.LIVE,
        source_label="NoBroker",
        title="4 BHK Villa in Whitefield",
        bedrooms=None,
    )
    assert check_bedrooms(villa_4bhk, "2 BHK") == MISMATCH


def test_check_bedrooms_three_state_and_conflicting_metadata():
    from backend.services.inventory.models import Inventory, NormalizedProperty, RecordKind, SourceRef
    from backend.services.inventory.validation import MATCH, MISMATCH, UNKNOWN, check_bedrooms

    # 1. Explicit bedroom count takes precedence over title
    explicit_2bhk = NormalizedProperty(
        ref=SourceRef("nobroker", RecordKind.PROPERTY, "NB-EXP-2"),
        inventory=Inventory.LIVE,
        source_label="NoBroker",
        title="3 BHK Flat in Whitefield",
        bedrooms=2,
    )
    assert check_bedrooms(explicit_2bhk, "2 BHK") == MATCH
    assert check_bedrooms(explicit_2bhk, "3 BHK") == MISMATCH

    # 2. Missing bedroom metadata with clean matching/mismatching title
    clean_3bhk = NormalizedProperty(
        ref=SourceRef("nobroker", RecordKind.PROPERTY, "NB-3BHK"),
        inventory=Inventory.LIVE,
        source_label="NoBroker",
        title="3 BHK Apartment in Whitefield",
        locality="Whitefield",
        bedrooms=None,
    )
    assert check_bedrooms(clean_3bhk, "3 BHK") == MATCH
    assert check_bedrooms(clean_3bhk, "2 BHK") == MISMATCH

    # 3. Conflicting locality in title vs structured locality -> UNKNOWN (do not trust stale title)
    conflicting = NormalizedProperty(
        ref=SourceRef("nobroker", RecordKind.PROPERTY, "NB-CONF"),
        inventory=Inventory.LIVE,
        source_label="NoBroker",
        title="1 BHK Flat In Raghu Nivas for Rent In Arekere",
        locality="Whitefield",
        bedrooms=None,
        bedrooms_min=None,
    )
    assert check_bedrooms(conflicting, "2 BHK") == UNKNOWN

    # 4. Ambiguous multi-BHK title ("2 & 3 BHK") -> UNKNOWN
    multi_bhk = NormalizedProperty(
        ref=SourceRef("nobroker", RecordKind.PROPERTY, "NB-MULTI"),
        inventory=Inventory.LIVE,
        source_label="NoBroker",
        title="2 & 3 BHK Apartments in Whitefield",
        locality="Whitefield",
        bedrooms=None,
    )
    assert check_bedrooms(multi_bhk, "2 BHK") == UNKNOWN
    assert check_bedrooms(multi_bhk, "3 BHK") == UNKNOWN
    assert check_bedrooms(multi_bhk, "4 BHK") == UNKNOWN

    # 5. "4+ BHK" in title when bedrooms_min is None
    four_plus_title = NormalizedProperty(
        ref=SourceRef("nobroker", RecordKind.PROPERTY, "NB-4P-TITLE"),
        inventory=Inventory.LIVE,
        source_label="NoBroker",
        title="4+ BHK Villa in Whitefield",
        locality="Whitefield",
        bedrooms=None,
        bedrooms_min=None,
    )
    assert check_bedrooms(four_plus_title, "2 BHK") == MISMATCH
    assert check_bedrooms(four_plus_title, "4 BHK") == UNKNOWN
    assert check_bedrooms(four_plus_title, "4+ BHK") == MATCH


def test_conversational_map_intent_returns_show_map_action(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database import Base, get_db
    from backend.models.conversation import Conversation
    from backend.models.message import Message as MessageModel

    db_url = f"sqlite:///{(tmp_path / 'map_intent.db').as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override
    try:
        with SessionLocal() as s:
            conv = Conversation(external_session_id="sess-map-1", channel="browser_text", temp_requirements={})
            s.add(conv)
            s.flush()
            items = [
                {"inventory": "live", "listing_id": "L-1", "title": "First Flat", "latitude": 12.97, "longitude": 77.74},
                {"inventory": "live", "listing_id": "L-2", "title": "Second Flat", "latitude": 12.98, "longitude": 77.75, "location_precision": "project"},
            ]
            s.add(MessageModel(conversation_id=conv.conversation_id, turn_id=1, role="tool", tool_name="search_live_properties", tool_result={"items": items}, content="{}"))
            s.commit()

        with TestClient(app) as client:
            r = client.post("/api/agent/turn", json={"session_id": "sess-map-1", "message": "Show me the second property on the map."})
            assert r.status_code == 200
            d = r.json()
            assert d["next_action"]["action"] == "show_map"
            assert "Second Flat" in d["reply"]
    finally:
        app.dependency_overrides.clear()


        engine.dispose()


def test_geocoder_downgrades_street_fallback_and_rejects_wrong_city():
    from backend.services.location_intelligence.property_geocoder import _classify_geocoded_precision

    street_fallback = {
        "name": "Whitefield Road",
        "formatted": "Whitefield Road, Bengaluru - 560048, KA, India",
        "result_type": "street",
        "suburb": None,
        "city": "Bengaluru",
    }
    assert (
        _classify_geocoded_precision(
            street_fallback,
            requested_project="Incor Carmel Heights",
            requested_locality="Whitefield",
            requested_city="Bengaluru",
        )
        == "locality"
    )

    true_project = {
        "name": "Incor Carmel Heights",
        "formatted": "Incor Carmel Heights, Whitefield, Bengaluru, KA, India",
        "result_type": "building",
        "suburb": "Whitefield",
        "city": "Bengaluru",
    }
    assert (
        _classify_geocoded_precision(
            true_project,
            requested_project="Incor Carmel Heights",
            requested_locality="Whitefield",
            requested_city="Bengaluru",
        )
        == "project"
    )

    wrong_city = {
        "name": "Whitefield",
        "formatted": "Whitefield, Mumbai, MH, India",
        "result_type": "suburb",
        "suburb": "Whitefield",
        "city": "Mumbai",
    }
    assert (
        _classify_geocoded_precision(
            wrong_city,
            requested_project="",
            requested_locality="Whitefield",
            requested_city="Bengaluru",
        )
        is None
    )


def test_map_conversation_state_persistence_across_show_on_map(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database import Base, get_db
    from backend.models.conversation import Conversation
    from backend.models.message import Message as MessageModel

    db_url = f"sqlite:///{(tmp_path / 'map_state_persist.db').as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    async def _fake_geocode(items):
        for it in items:
            if it.get("listing_id") == "L2":
                it["latitude"] = 12.9603892
                it["longitude"] = 77.748192
                it["location_precision"] = "project"
                it["coordinate_source"] = "geoapify_geocoded"
                it["location_verified"] = False
            elif it.get("listing_id") == "L5":
                it["latitude"] = 12.9776677
                it["longitude"] = 77.7072956
                it["location_precision"] = "locality"
                it["coordinate_source"] = "geoapify_geocoded"
                it["location_verified"] = False
        return items

    monkeypatch.setenv("PROPERTY_SEARCH_MODE", "live")
    monkeypatch.setattr("backend.orchestrator.services.agent_service.search_mode", lambda: "live")
    monkeypatch.setattr(
        "backend.services.location_intelligence.property_geocoder.geocode_displayed_properties",
        _fake_geocode,
    )

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as client:
            conv_resp = client.post("/api/conversations", json={"channel": "browser_text"})
            assert conv_resp.status_code == 201
            session_id = conv_resp.json()["session_id"]

            items = [
                {
                    "inventory": "live",
                    "listing_id": f"L{i}",
                    "listing_kind": "property",
                    "canonical_source": "magicbricks",
                    "source": "Magicbricks listing (via the API.SH data service)",
                    "title": f"2 BHK Apartment #{i} in Whitefield",
                    "locality": "Whitefield",
                    "city": "Bengaluru",
                    "price_text": f"₹{80 + i} lakh",
                    "url": f"https://example.com/listing/{i}",
                }
                for i in range(1, 6)
            ]

            with SessionLocal() as db:
                conv = db.query(Conversation).filter(Conversation.external_session_id == session_id).one()
                db.add(
                    MessageModel(
                        conversation_id=conv.conversation_id,
                        turn_id=1,
                        role="tool",
                        content="{}",
                        tool_name="search_live_properties",
                        tool_call_id="call-search-1",
                        tool_arguments={"location": "Whitefield, Bengaluru"},
                        tool_status="success",
                        tool_result={
                            "inventory": "live",
                            "total": 5,
                            "items": items,
                            "more_pages_available": True,
                            "served_from_our_cache": True,
                        },
                    )
                )
                db.commit()

            all_map = client.post(
                "/api/agent/turn",
                json={"session_id": session_id, "message": "Show me all these properties on the map."},
            )
            assert all_map.status_code == 200
            all_data = all_map.json()
            assert all_data["next_action"]["action"] == "show_map"
            assert len(all_data["live_listings"]) == 5

            one_map = client.post(
                "/api/agent/turn",
                json={"session_id": session_id, "message": "Show me the second property on the map."},
            )
            assert one_map.status_code == 200
            one_data = one_map.json()
            assert one_data["next_action"]["action"] == "show_map"
            assert len(one_data["live_listings"]) == 1
            assert one_data["live_listings"][0]["listing_id"] == "L2"

            state_resp = client.get(f"/api/conversations/{session_id}/state")
            assert state_resp.status_code == 200
            state_data = state_resp.json()
            assert state_data["search_outcome"]["status"] == "ok"
            assert state_data["search_outcome"]["inventory"] == "live"
            assert len(state_data["live_listings"]) == 5
            l2 = next(it for it in state_data["live_listings"] if it["listing_id"] == "L2")
            assert l2["latitude"] == 12.9603892
            assert l2["longitude"] == 77.748192
            assert l2["location_precision"] == "project"
            assert l2["coordinate_source"] == "geoapify_geocoded"
            assert state_data["map_state"]["scope"] == "single"
            assert state_data["map_state"]["selected_listing_id"] == "L2"

            details_resp = client.post(
                "/api/agent/turn",
                json={"session_id": session_id, "message": "Tell me more about the third property."},
            )
            assert details_resp.status_code == 200
            assert "L3" in details_resp.json()["next_action"]["message"]
    finally:
        app.dependency_overrides.clear()


def test_post_restart_conversation_recovery_supports_details_compare_map_and_links(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database import Base, get_db
    from backend.models.conversation import Conversation
    from backend.models.message import Message as MessageModel

    db_url = f"sqlite:///{(tmp_path / 'restart_recovery.db').as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setenv("PROPERTY_SEARCH_MODE", "live")
    monkeypatch.setattr("backend.orchestrator.services.agent_service.search_mode", lambda: "live")
    monkeypatch.setattr(
        "backend.services.location_intelligence.property_geocoder.geocode_displayed_properties",
        lambda items: __import__("asyncio").sleep(0, result=items),
    )

    items = [
        {
            "inventory": "live",
            "listing_id": f"L{i}",
            "listing_kind": "property",
            "canonical_source": "magicbricks",
            "source": "Magicbricks listing (via the API.SH data service)",
            "title": f"2 BHK Apartment #{i} in Whitefield",
            "locality": "Whitefield",
            "city": "Bengaluru",
            "price": 9000000 + i * 100000,
            "currency": "INR",
            "price_text": f"₹{90 + i} lakh",
            "url": f"https://example.com/listing/{i}",
            "latitude": 12.96 if i == 2 else None,
            "longitude": 77.74 if i == 2 else None,
            "location_precision": "project" if i == 2 else "unknown",
        }
        for i in range(1, 6)
    ]

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as client1:
            session_id = client1.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]
            with SessionLocal() as db:
                conv = db.query(Conversation).filter(Conversation.external_session_id == session_id).one()
                db.add(
                    MessageModel(
                        conversation_id=conv.conversation_id,
                        turn_id=1,
                        role="tool",
                        content="{}",
                        tool_name="search_live_properties",
                        tool_call_id="call-search-1",
                        tool_arguments={"location": "Whitefield, Bengaluru"},
                        tool_status="success",
                        tool_result={"inventory": "live", "total": 5, "items": items},
                    )
                )
                db.commit()
            assert client1.post("/api/agent/turn", json={"session_id": session_id, "message": "Show me the second property on the map."}).status_code == 200

        # Simulate backend restart with a fresh TestClient against the same persisted DB
        with TestClient(app) as client2:
            restored = client2.get(f"/api/conversations/{session_id}/state")
            assert restored.status_code == 200
            restored_sid = restored.json()["session_id"]
            assert restored_sid == session_id
            assert [it["listing_id"] for it in restored.json()["live_listings"]] == ["L1", "L2", "L3", "L4", "L5"]

            d2 = client2.post("/api/agent/turn", json={"session_id": restored_sid, "message": "Tell me more about the second property."})
            assert d2.status_code == 200
            assert "L2" in d2.json()["next_action"]["message"]

            cmp12 = client2.post("/api/agent/turn", json={"session_id": restored_sid, "message": "Compare the first and second properties."})
            assert cmp12.status_code == 200
            assert "Apartment #1" in cmp12.json()["next_action"]["message"]
            assert "Apartment #2" in cmp12.json()["next_action"]["message"]

            map_all = client2.post("/api/agent/turn", json={"session_id": restored_sid, "message": "Show me all these properties on the map."})
            assert map_all.status_code == 200
            assert [it["listing_id"] for it in map_all.json()["live_listings"]] == ["L1", "L2", "L3", "L4", "L5"]

            map_one = client2.post("/api/agent/turn", json={"session_id": restored_sid, "message": "Show me the second property on the map."})
            assert map_one.status_code == 200
            assert map_one.json()["live_listings"][0]["listing_id"] == "L2"

            link2 = client2.post("/api/agent/turn", json={"session_id": restored_sid, "message": "Open the original listing for the second property."})
            assert link2.status_code == 200
            assert "https://example.com/listing/2" in link2.json()["next_action"]["message"]
    finally:
        app.dependency_overrides.clear()


def test_batch2a5_geocoding_fallback_hierarchy_and_cache(monkeypatch):
    from backend.services.location_intelligence import property_geocoder as pg

    pg._GEOCODE_CACHE.clear()
    calls = []

    class _Resp:
        def __init__(self, results):
            self.status_code = 200
            self._results = results

        def json(self):
            return {"results": self._results}

    class _Client:
        def __init__(self, timeout=4.0):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params=None):
            text = (params or {}).get("text", "")
            calls.append(text)
            if text.startswith("Provident Botanico"):
                # Wrong project & wrong locality -> must be rejected and fall back to locality
                return _Resp([{
                    "lat": 12.862279,
                    "lon": 77.541456,
                    "result_type": "amenity",
                    "name": "Puravankara Provident Park Square",
                    "suburb": "Hemmigepura",
                    "city": "Bangalore",
                    "formatted": "Puravankara Provident Park Square, Hemmigepura, Bangalore, India",
                }])
            if text.startswith("DSR Evoq"):
                return _Resp([{
                    "lat": 12.924688,
                    "lon": 77.672111,
                    "result_type": "amenity",
                    "name": "DSR Crescent",
                    "suburb": "Bellanduru",
                    "city": "Bangalore",
                    "formatted": "DSR Crescent, Bellanduru, Bangalore, India",
                }])
            if text.startswith("Sobha Habitech"):
                return _Resp([{
                    "lat": 12.982578,
                    "lon": 77.754409,
                    "result_type": "amenity",
                    "name": "Shoba Habitech Apartments",
                    "suburb": "Kadugodi",
                    "city": "Bangalore",
                    "formatted": "Shoba Habitech Apartments, Whitefield, Kadugodi, Bangalore, India",
                }])
            if text.startswith("Whitefield"):
                return _Resp([{
                    "lat": 12.9696365,
                    "lon": 77.7497448,
                    "result_type": "suburb",
                    "name": "Whitefield",
                    "suburb": "Whitefield",
                    "city": "Bengaluru",
                    "formatted": "Whitefield, Bengaluru, Karnataka, India",
                }])
            if text.startswith("Sector 1 HSR Layout"):
                return _Resp([{
                    "lat": 12.9191363,
                    "lon": 77.6488536,
                    "result_type": "amenity",
                    "name": "Balaji PG FOR BOYS",
                    "suburb": "HSR Layout",
                    "city": "Bengaluru",
                    "formatted": "Balaji PG FOR BOYS, 8th Cross Road, HSR Layout, Bengaluru, India",
                }])
            if text.startswith("HSR Layout"):
                return _Resp([{
                    "lat": 12.912969,
                    "lon": 77.646766,
                    "result_type": "suburb",
                    "name": "HSR Layout",
                    "suburb": "HSR Layout",
                    "city": "Bangalore",
                    "formatted": "HSR Layout, Bangalore, Bommanahalli, India",
                }])
            return _Resp([])

    monkeypatch.setattr(pg.httpx, "AsyncClient", _Client)

    items = [
        {"listing_id": "P1", "latitude": 12.95, "longitude": 77.73, "title": "Provider Coords"},
        {"listing_id": "P2", "title": "2 BHK Flat In Provident Botanico For Sale  In Whitefield", "locality": "Whitefield", "city": "bangalore"},
        {"listing_id": "P3", "title": "2 BHK Flat in Whitefield, Bangalore", "locality": "Whitefield, Bangalore", "city": "Bangalore East", "url": "https://www.99acres.com/2-bhk-bedroom-apartment-flat-for-sale-in-dsr-evoq-whitefield-bangalore-east-1226-sqft-npspid-V93832692"},
        {"listing_id": "P4", "title": "2BHK Apartment in Sobha Habitech at Whitefield", "locality": "Whitefield", "city": "Bangalore"},
        {"listing_id": "P5", "title": "2BHK Builder Floor in Sector 1st HSR Layout", "locality": "Sector 1st HSR Layout", "city": "Bangalore"},
        {"listing_id": "P6", "title": "Stale PG Fallback", "locality": "Sector 1st HSR Layout", "city": "Bangalore", "latitude": 12.9191363, "longitude": 77.6488536, "coordinate_source": "geoapify_geocoded", "location_precision": "locality"},
    ]

    out = asyncio.run(pg.geocode_displayed_properties(items, api_key="test-key", max_lookups=10))
    assert out[0]["coordinate_source"] == "provider"
    assert out[0]["location_precision"] == "unknown"
    assert out[0]["location_verified"] is False

    # P2 & P3 rejected wrong projects and fell back to validated Whitefield locality (cached on P3)
    assert out[1]["location_precision"] == "locality"
    assert out[1]["latitude"] == 12.9696365
    assert out[2]["location_precision"] == "locality"
    assert out[2]["latitude"] == 12.9696365

    # P4 accepted Shoba Habitech Apartments in Whitefield at project precision
    assert out[3]["location_precision"] == "project"
    assert out[3]["latitude"] == 12.982578

    # P5 rejected Balaji PG FOR BOYS (amenity) and fell back to broader HSR Layout (suburb)
    assert out[4]["location_precision"] == "locality"
    assert out[4]["latitude"] == 12.912969
    assert "HSR Layout, Bangalore" in out[4]["formatted_address"]

    # P6 re-evaluated stale geoapify_geocoded coordinates from older version
    assert out[5]["latitude"] == 12.912969
    assert out[5]["geocoder_version"] == "2a5.1"

    # Whitefield locality queried only once (shared cache across P2 and P3)
    assert sum(1 for c in calls if c.startswith("Whitefield")) == 1
    calls_before = len(calls)

    # Re-running with same items uses persisted coordinates without any new upstream calls
    asyncio.run(pg.geocode_displayed_properties(out, api_key="test-key", max_lookups=10))
    assert len(calls) == calls_before


def test_batch2a52_legacy_persisted_session_recovers_and_avoids_repeat_geocoding(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database import Base, get_db
    from backend.models.conversation import Conversation
    from backend.models.message import Message as MessageModel
    from backend.services.location_intelligence import property_geocoder as pg

    pg._GEOCODE_CACHE.clear()
    db_url = f"sqlite:///{(tmp_path / 'legacy_recovery.db').as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    geocode_calls = 0

    async def _mock_geocode(items):
        nonlocal geocode_calls
        geocode_calls += 1
        for it in items:
            if it.get("listing_id") in {"L1", "L3", "L4"}:
                it.update({
                    "latitude": 12.9696365,
                    "longitude": 77.7497448,
                    "coordinate_source": "geoapify_geocoded",
                    "location_precision": "locality",
                    "location_verified": False,
                    "geocoder_version": pg._GEOCODER_VERSION,
                })
            elif it.get("listing_id") == "L2":
                it.update({
                    "latitude": 12.9603892,
                    "longitude": 77.748192,
                    "coordinate_source": "geoapify_geocoded",
                    "location_precision": "project",
                    "location_verified": False,
                    "geocoder_version": pg._GEOCODER_VERSION,
                })
            elif it.get("listing_id") == "L5":
                it.update({
                    "latitude": 12.982578,
                    "longitude": 77.754409,
                    "coordinate_source": "geoapify_geocoded",
                    "location_precision": "project",
                    "location_verified": False,
                    "geocoder_version": pg._GEOCODER_VERSION,
                })
        return items

    monkeypatch.setattr(pg, "geocode_displayed_properties", _mock_geocode)

    legacy_items = [
        {"inventory": "live", "listing_id": "L1", "title": "Flat 1", "locality": "Whitefield", "city": "Bangalore", "location_precision": "unknown"},
        {"inventory": "live", "listing_id": "L2", "title": "Incor Carmel Heights", "locality": "Whitefield", "city": "Bangalore", "latitude": 12.9603892, "longitude": 77.748192, "coordinate_source": "geoapify_geocoded", "location_precision": "project"},
        {"inventory": "live", "listing_id": "L3", "title": "Provident Botanico", "locality": "Whitefield", "city": "Bangalore", "location_precision": "unknown"},
        {"inventory": "live", "listing_id": "L4", "title": "Anahata", "locality": "Whitefield", "city": "Bangalore", "location_precision": "unknown"},
        {"inventory": "live", "listing_id": "L5", "title": "Sobha Habitech", "locality": "Whitefield", "city": "Bangalore", "latitude": 12.9776677, "longitude": 77.7072956, "coordinate_source": "geoapify_geocoded", "location_precision": "locality"},
    ]

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as client:
            sid = client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]
            with SessionLocal() as db:
                conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
                db.add(
                    MessageModel(
                        conversation_id=conv.conversation_id,
                        turn_id=1,
                        role="tool",
                        content="{}",
                        tool_name="search_live_properties",
                        tool_call_id="legacy-1",
                        tool_arguments={"location": "Whitefield, Bengaluru"},
                        tool_status="success",
                        tool_result={"inventory": "live", "total": 32, "items": legacy_items},
                    )
                )
                db.commit()

            # 1. Restore stale session -> triggers one-time re-evaluation and persists geocoder_version
            st1 = client.get(f"/api/conversations/{sid}/state").json()
            assert geocode_calls == 1
            assert [it["location_precision"] for it in st1["live_listings"]] == ["locality", "project", "locality", "locality", "project"]
            assert all(it["geocoder_version"] == pg._GEOCODER_VERSION for it in st1["live_listings"])

            # 2. Subsequent state restore & show_on_map make ZERO additional geocoder calls
            st2 = client.get(f"/api/conversations/{sid}/state").json()
            assert geocode_calls == 1
            assert [it["listing_id"] for it in st2["live_listings"]] == ["L1", "L2", "L3", "L4", "L5"]
    finally:
        app.dependency_overrides.clear()


def test_batch2a52_concurrent_state_restoration_no_duplicate_geocoding(tmp_path, monkeypatch):
    import httpx
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from backend.database import Base, get_db
    from backend.models.conversation import Conversation
    from backend.models.message import Message as MessageModel
    from backend.services.location_intelligence import property_geocoder as pg

    pg._GEOCODE_CACHE.clear()
    db_url = f"sqlite:///{(tmp_path / 'concurrent_recovery.db').as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    geocode_calls = 0

    async def _slow_mock_geocode(items):
        nonlocal geocode_calls
        geocode_calls += 1
        await asyncio.sleep(0.05)
        for it in items:
            it.update({
                "latitude": 12.9696365,
                "longitude": 77.7497448,
                "coordinate_source": "geoapify_geocoded",
                "location_precision": "locality",
                "location_verified": False,
                "geocoder_version": pg._GEOCODER_VERSION,
            })
        return items

    monkeypatch.setattr(pg, "geocode_displayed_properties", _slow_mock_geocode)

    legacy_items = [
        {"inventory": "live", "listing_id": f"C{i}", "title": f"Flat {i}", "locality": "Whitefield", "city": "Bangalore", "location_precision": "unknown"}
        for i in range(1, 6)
    ]

    app.dependency_overrides[get_db] = _override
    try:
        with TestClient(app) as sync_client:
            sid = sync_client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]
            with SessionLocal() as db:
                conv = db.query(Conversation).filter(Conversation.external_session_id == sid).one()
                db.add(
                    MessageModel(
                        conversation_id=conv.conversation_id,
                        turn_id=1,
                        role="tool",
                        content="{}",
                        tool_name="search_live_properties",
                        tool_call_id="conc-1",
                        tool_arguments={"location": "Whitefield, Bengaluru"},
                        tool_status="success",
                        tool_result={"inventory": "live", "total": 5, "items": legacy_items},
                    )
                )
                db.commit()

        async def _run_concurrent():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
                return await asyncio.gather(
                    ac.get(f"/api/conversations/{sid}/state"),
                    ac.get(f"/api/conversations/{sid}/state"),
                    ac.get(f"/api/conversations/{sid}/state"),
                )

        resps = asyncio.run(_run_concurrent())
        assert all(r.status_code == 200 for r in resps)
        assert geocode_calls == 1
        for r in resps:
            assert all(it["geocoder_version"] == pg._GEOCODER_VERSION for it in r.json()["live_listings"])
    finally:
        app.dependency_overrides.clear()


def test_title_locality_conflict_avoids_project_and_alias_false_positives():
    from backend.services.inventory.models import Inventory, NormalizedProperty, RecordKind, SourceRef
    from backend.services.inventory.validation import MATCH, UNKNOWN, check_bedrooms

    proj_title = NormalizedProperty(
        ref=SourceRef("apish_99acres", RecordKind.PROPERTY, "P-PROJ-1"),
        inventory=Inventory.LIVE,
        source_label="99acres",
        title="2 BHK Flat in Prestige Shantiniketan",
        society="Prestige Shantiniketan",
        locality="Whitefield",
        city="Bangalore",
    )
    assert check_bedrooms(proj_title, "2 BHK") == MATCH

    alias_title = NormalizedProperty(
        ref=SourceRef("apish_99acres", RecordKind.PROPERTY, "P-ALIAS-1"),
        inventory=Inventory.LIVE,
        source_label="99acres",
        title="2 BHK Flat in Bengaluru",
        locality="Bangalore",
        city="Bangalore",
    )
    assert check_bedrooms(alias_title, "2 BHK") == MATCH

    city_title = NormalizedProperty(
        ref=SourceRef("apish_99acres", RecordKind.PROPERTY, "P-CITY-1"),
        inventory=Inventory.LIVE,
        source_label="99acres",
        title="2 BHK Flat in Bengaluru",
        locality="Whitefield",
        city="Bangalore",
    )
    assert check_bedrooms(city_title, "2 BHK") == MATCH

    conflicting_title = NormalizedProperty(
        ref=SourceRef("apish_99acres", RecordKind.PROPERTY, "P-CONF-1"),
        inventory=Inventory.LIVE,
        source_label="99acres",
        title="1 BHK Flat in Arekere",
        locality="Whitefield",
        city="Bangalore",
    )
    assert check_bedrooms(conflicting_title, "2 BHK") == UNKNOWN
