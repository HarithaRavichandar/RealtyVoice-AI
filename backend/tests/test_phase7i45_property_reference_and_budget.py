# -*- coding: utf-8 -*-
"""Deterministic offline tests for Phase 7I.4.5 property reference priority, fallback confirmation, cache reuse, and budget."""

from __future__ import annotations

from decimal import Decimal
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config as app_config
from backend.database import Base, get_db
from backend.main import app
from backend.models import Conversation, Message as MessageModel, Property as PropertyModel
from backend.orchestrator.providers.base import ProviderResponse, ToolCall
from backend.orchestrator.services.location_intent import parse_deterministic_amenity_intent
from backend.orchestrator.services.location_response import render_nearby_amenities_response
from backend.services.location_intelligence import GeoapifyProvider, LocationIntelligenceService
from backend.services.location_intelligence.models import GeocodedLocation, LocationPrecision
from backend.services.property_search import PropertySearchService


@pytest.fixture
def env_client(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with SessionLocal() as db:
        db.add_all([
            PropertyModel(
                property_id=15857,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("3800000"),
                description="2 BHK flat in Whitefield, Bangalore.",
            ),
            PropertyModel(
                property_id=18189,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("3860000"),
                description="2 BHK semi-furnished flat in Ravoos Rainbow, Vinayaka Layout Whitefield, Bangalore.",
            ),
            PropertyModel(
                property_id=4522,
                location="ahmedabad",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("5800000"),
                description="2 BHK flat in Orchid Whitefield, Ahmedabad.",
            ),
        ])
        db.commit()

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(app_config, "LOCATION_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(app_config, "GEOAPIFY_ENABLED", True)
    monkeypatch.setattr(app_config, "PROPERTY_SEARCH_MODE", "demo")

    geo_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        geo_calls.append(request.url.path)
        if "geocode" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "name": "Whitefield",
                            "formatted": "Whitefield, Bengaluru, Karnataka, India",
                            "lat": 12.9696365,
                            "lon": 77.7497448,
                            "city": "Bengaluru",
                            "suburb": "Whitefield",
                            "state": "Karnataka",
                            "country": "India",
                            "result_type": "suburb",
                            "place_id": "wf-1",
                            "rank": {"confidence": 0.98, "match_type": "full_match"},
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "type": "Feature",
                        "properties": {
                            "name": "Pushpa Nursing Home",
                            "address_line2": "284, Whitefield Main Road, Bengaluru",
                            "distance": 86,
                            "lat": 12.97,
                            "lon": 77.75,
                            "place_id": "h1",
                        },
                    }
                ]
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    mock_svc = LocationIntelligenceService(
        geoapify_provider=GeoapifyProvider(api_key="TEST_KEY", client=mock_http),
        enabled=True,
        max_requests_per_conversation=15,
    )
    monkeypatch.setattr("backend.orchestrator.services.tool_executor.get_location_service", lambda: mock_svc)

    class _ScriptedLLM:
        async def chat_completion(self, messages, tools=None, **kwargs):
            last_user = next(
                (
                    m.content
                    for m in reversed(messages)
                    if getattr(m, "role", None) in ("user", "customer")
                    or getattr(getattr(m, "role", None), "value", None) in ("user", "customer")
                ),
                "",
            )
            has_tool = any(
                getattr(m, "role", None) == "tool"
                or getattr(getattr(m, "role", None), "value", None) == "tool"
                for m in messages[-2:]
            )
            if "2nd property" in last_user and not has_tool:
                return ProviderResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="tc-det",
                            function_name="get_property_details",
                            arguments={"property_id": 18189},
                        )
                    ],
                )
            if "2 BHK" in last_user and not has_tool:
                return ProviderResponse(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="tc-search",
                            function_name="search_properties",
                            arguments={
                                "location": "Whitefield",
                                "property_type": "Apartment",
                                "configuration": "2 BHK",
                                "max_budget": "10000000",
                            },
                        )
                    ],
                )
            return ProviderResponse(content="Found 2 matching historical records.", tool_calls=[])

        async def aclose(self):
            pass

    monkeypatch.setattr("backend.orchestrator.services.agent_service.create_llm_provider", lambda: _ScriptedLLM())

    with TestClient(app) as client:
        yield client, SessionLocal, geo_calls, mock_svc

    app.dependency_overrides.clear()
    engine.dispose()


def test_reported_eight_turn_conversation_and_fallback_confirmation(env_client):
    client, SessionLocal, geo_calls, _svc = env_client
    sid = client.post("/api/conversations", json={"channel": "browser_voice"}).json()["session_id"]

    # T1-T3: Whitefield hospitals, schools, metro 5km (all deterministic, 0 LLM calls)
    r1 = client.post("/api/agent/turn", json={"session_id": sid, "message": "What hospitals are near Whitefield, Bengaluru?"})
    r2 = client.post("/api/agent/turn", json={"session_id": sid, "message": "What about schools?"})
    r3 = client.post("/api/agent/turn", json={"session_id": sid, "message": "Are there any metro station within 5 km?"})
    assert r1.status_code == 200 and r2.status_code == 200 and r3.status_code == 200
    assert "Pushpa Nursing Home" in r1.json()["reply"]

    # T4: Whitefield, Bengaluru search preserves city qualifier so Ahmedabad #4522 is excluded!
    r4 = client.post("/api/agent/turn", json={"session_id": sid, "message": "Looking for 2 BHK apartment in Whitefield, Bengaluru under 1 crore."})
    assert r4.status_code == 200
    pids = {p["property_id"] for p in r4.json()["matched_properties"]}
    assert 4522 not in pids
    assert {15857, 18189}.issubset(pids)

    # T5: Furnishing filter persists furnishing requirement without legacy refusal
    r5 = client.post("/api/agent/turn", json={"session_id": sid, "message": "Could you show me furnished apartments only?"})
    assert r5.status_code == 200
    assert r5.json()["requirements"]["furnishing"] == "furnished"
    assert "Furnishing details aren't consistently available" not in r5.json()["reply"]

    # T6: 2nd property details (18189)
    r6 = client.post("/api/agent/turn", json={"session_id": sid, "message": "Tell me about the 2nd property, detailing."})
    assert r6.status_code == 200
    assert "18189" in r6.json()["reply"]

    # T7: "Are there any hospital nearby this property?" must NOT reuse Whitefield coords!
    calls_before_t7 = len(geo_calls)
    r7 = client.post("/api/agent/turn", json={"session_id": sid, "message": "Are there any hospital nearby this property?"})
    assert r7.status_code == 200
    assert len(geo_calls) == calls_before_t7  # 0 external calls for insufficient city-only evidence!
    assert "couldn't verify the exact location of this property" in r7.json()["reply"].lower()
    assert "Whitefield" in r7.json()["reply"]

    # T8: Explicit property ID 18189 also resolves to property 18189, NOT Whitefield coords
    r8 = client.post("/api/agent/turn", json={"session_id": sid, "message": "No, hospitals near this specific property. The property ID is 18189."})
    assert r8.status_code == 200
    assert len(geo_calls) == calls_before_t7
    assert "couldn't verify the exact location of this property" in r8.json()["reply"].lower()

    # T9: User confirms locality fallback ("Yes") -> executes Whitefield hospitals
    r9 = client.post("/api/agent/turn", json={"session_id": sid, "message": "Yes"})
    assert r9.status_code == 200
    assert "Pushpa Nursing Home" in r9.json()["reply"]


def test_property_reference_precedence_and_fallback_rejection(env_client):
    client, _S, geo_calls, _svc = env_client
    sid = client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]

    client.post("/api/agent/turn", json={"session_id": sid, "message": "Looking for 2 BHK apartment in Whitefield, Bengaluru under 1 crore."})
    client.post("/api/agent/turn", json={"session_id": sid, "message": "Tell me about the 2nd property, detailing."})
    r = client.post("/api/agent/turn", json={"session_id": sid, "message": "What hospitals are near this apartment?"})
    assert r.status_code == 200
    assert "couldn't verify the exact location of this property" in r.json()["reply"].lower()

    # Reject locality fallback ("Only this property") -> 0 external calls
    calls_before = len(geo_calls)
    r_rej = client.post("/api/agent/turn", json={"session_id": sid, "message": "Only this property"})
    assert r_rej.status_code == 200
    assert len(geo_calls) == calls_before
    assert "won't use the broader locality" in r_rej.json()["reply"].lower()


@pytest.mark.asyncio
async def test_smaller_radius_reuses_complete_larger_radius_cache_and_friendly_budget():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "type": "Feature",
                        "properties": {"name": "Hospital A", "distance": 400, "lat": 12.97, "lon": 77.75, "place_id": "a"},
                    },
                    {
                        "type": "Feature",
                        "properties": {"name": "Hospital B", "distance": 4200, "lat": 12.99, "lon": 77.78, "place_id": "b"},
                    },
                ]
            },
        )

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    svc = LocationIntelligenceService(
        geoapify_provider=GeoapifyProvider(api_key="K", client=http_client),
        enabled=True,
        max_requests_per_conversation=5,
    )
    origin = GeocodedLocation(name="Whitefield", city="Bengaluru", locality="Whitefield", latitude=12.9696365, longitude=77.7497448, precision=LocationPrecision.LOCALITY)
    try:
        # 5 km query with limit=5 returns 2 (< 5, complete/untruncated)
        r5 = await svc.nearby_facilities(origin, category="hospitals", radius_meters=5000, limit=5, conversation_id="c1")
        assert len(r5.places) == 2
        assert calls == 1

        # 3 km query reuses 5 km cache with 0 HTTP calls and filters out 4200m place
        r3 = await svc.nearby_facilities(origin, category="hospitals", radius_meters=3000, limit=5, conversation_id="c1")
        assert r3.cached is True
        assert [p.name for p in r3.places] == ["Hospital A"]
        assert calls == 1
    finally:
        await svc._geoapify.close()

    # Friendly budget exhaustion message
    budget_msg = render_nearby_amenities_response({"error": "budget_exceeded", "message": "Location request limit (5) reached."})
    assert "I've reached the location lookup limit for this chat" in budget_msg["text"]
    assert "Location request limit (5)" not in budget_msg["text"]
