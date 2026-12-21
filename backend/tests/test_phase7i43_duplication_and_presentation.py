# -*- coding: utf-8 -*-
"""Deterministic offline tests for Phase 7I.4.3 message lifecycle, idempotency, and amenity presentation."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import config as app_config
from backend.database import Base, get_db
from backend.main import app
from backend.models import Conversation, Message as MessageModel
from backend.orchestrator.services.location_response import (
    build_structured_nearby_payload,
    format_distance_display,
    render_nearby_amenities_response,
)
from backend.services.location_intelligence import (
    GeoapifyProvider,
    LocationIntelligenceService,
    close_location_service,
    reset_location_service,
)


@pytest.fixture
def isolated_client(monkeypatch):
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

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

    class _NoCallLLM:
        async def chat_completion(self, *args, **kwargs):
            raise AssertionError("LLM should not be called on deterministic amenity turns")

        async def aclose(self):
            pass

    monkeypatch.setattr(
        "backend.orchestrator.services.agent_service.create_llm_provider",
        lambda: _NoCallLLM(),
    )

    def handler(request: httpx.Request) -> httpx.Response:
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
        cat = request.url.params.get("categories", "")
        if "education.school" in cat:
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "type": "Feature",
                            "properties": {
                                "name": "Sisa Indo-Swiss Academy",
                                "address_line2": "Sisa Indo-Swiss Academy, Whitefield Main Road, Bengaluru",
                                "distance": 119,
                                "lat": 12.97,
                                "lon": 77.75,
                                "place_id": "s1",
                            },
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
                            "address_line2": "Pushpa Nursing Home, 284, Whitefield Main Road, Bengaluru",
                            "distance": 86,
                            "lat": 12.97,
                            "lon": 77.75,
                            "place_id": "h1",
                        },
                    },
                    {
                        "type": "Feature",
                        "properties": {
                            "name": "Dr. Agarwal's Eye Hospital",
                            "address_line2": "Whitefield Main Road, Bengaluru",
                            "distance": 198,
                            "lat": 12.971,
                            "lon": 77.751,
                            "place_id": "h2",
                        },
                    },
                ]
            },
        )

    mock_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    mock_svc = LocationIntelligenceService(
        geoapify_provider=GeoapifyProvider(api_key="TEST_KEY", client=mock_http),
        enabled=True,
        max_requests_per_conversation=5,
    )
    monkeypatch.setattr("backend.orchestrator.services.tool_executor.get_location_service", lambda: mock_svc)

    with TestClient(app) as client:
        yield client, SessionLocal

    app.dependency_overrides.clear()
    engine.dispose()


def test_two_turn_amenity_flow_persists_exact_counts_without_duplication(isolated_client):
    client, SessionLocal = isolated_client
    sid = client.post("/api/conversations", json={"channel": "browser_voice"}).json()["session_id"]

    r1 = client.post(
        "/api/agent/turn",
        json={
            "session_id": sid,
            "message": "What hospitals are near Whitefield, Bengaluru?",
            "client_request_id": "req-1",
        },
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert "Nearby amenities around Whitefield (within 3 km):" in d1["reply"]
    assert "284, Whitefield Main Road, Bengaluru" in d1["reply"]
    assert "Pushpa Nursing Home, 284" not in d1["reply"]
    assert "I found two hospitals" in d1["spoken_reply"]

    r2 = client.post(
        "/api/agent/turn",
        json={
            "session_id": sid,
            "message": "What about schools?",
            "client_request_id": "req-2",
        },
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert "Nearby amenities around Whitefield (within 3 km):" in d2["reply"]

    # Retry of req-2 must be idempotent (no duplicate DB rows!)
    r2_retry = client.post(
        "/api/agent/turn",
        json={
            "session_id": sid,
            "message": "What about schools?",
            "client_request_id": "req-2",
        },
    )
    assert r2_retry.status_code == 200
    assert r2_retry.json()["turn_id"] == d2["turn_id"]

    # History endpoint returns exact 4 visible messages (2 customer, 2 assistant) plus 2 internal tool rows
    hist = client.get(f"/api/conversations/{sid}/messages").json()
    visible = [m for m in hist if m["role"] in {"customer", "assistant"}]
    assert len(visible) == 4
    assert [m["role"] for m in visible] == ["customer", "assistant", "customer", "assistant"]
    assert visible[1]["nearby_amenities"]["title"] == "Hospitals near Whitefield"
    assert visible[3]["nearby_amenities"]["title"] == "Schools near Whitefield"

    # DB verification: 2 customer, 2 assistant, 2 internal tool rows
    with SessionLocal() as db:
        conv = db.query(Conversation).filter(Conversation.external_session_id == sid).first()
        rows = db.query(MessageModel).filter(MessageModel.conversation_id == conv.conversation_id).all()
        assert sum(1 for m in rows if m.role == "customer") == 2
        assert sum(1 for m in rows if m.role == "assistant") == 2
        assert sum(1 for m in rows if m.role == "tool") == 2


def test_two_intentional_identical_questions_with_distinct_ids_both_persist(isolated_client):
    client, SessionLocal = isolated_client
    sid = client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]

    r1 = client.post(
        "/api/agent/turn",
        json={"session_id": sid, "message": "What hospitals are near Whitefield, Bengaluru?", "client_request_id": "a1"},
    )
    r2 = client.post(
        "/api/agent/turn",
        json={"session_id": sid, "message": "What hospitals are near Whitefield, Bengaluru?", "client_request_id": "a2"},
    )
    assert r1.status_code == 200 and r2.status_code == 200
    hist2 = client.get(f"/api/conversations/{sid}/messages").json()
    visible2 = [m for m in hist2 if m["role"] in {"customer", "assistant"}]
    assert len(visible2) == 4
    assert [m["role"] for m in visible2] == ["customer", "assistant", "customer", "assistant"]


def test_friendly_unresolved_message_and_clean_km_formatting():
    assert format_distance_display(3000) == "3 km"
    assert format_distance_display(1240) == "1.2 km"
    err = render_nearby_amenities_response({"error": "unresolved_location", "message": "internal"})
    assert "No candidate met geographical precision" not in err["text"]
    assert "nearby landmark" in err["text"].lower()
