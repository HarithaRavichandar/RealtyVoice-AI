# -*- coding: utf-8 -*-
"""Deterministic offline tests for Phase 7I.4 Conversational Location Intelligence."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend import config as app_config
from backend.database import Base
from backend.models import Conversation, Message as MessageModel, Property as PropertyModel
from backend.orchestrator.schemas import CustomerRequirements
from backend.orchestrator.services.agent_service import (
    _build_grounded_fallback,
    _get_current_requirements,
    _render_grounded_demo_response,
)
from backend.orchestrator.services.context_builder import _safe_requirements
from backend.orchestrator.services.conversation import update_temp_requirements
from backend.orchestrator.services.location_context import (
    LOCATION_CONTEXT_KEY,
    get_location_context,
    resolve_property_location_evidence,
    strip_internal_requirement_keys,
)
from backend.orchestrator.services.location_intent import parse_deterministic_amenity_intent
from backend.orchestrator.services.location_response import (
    format_distance_display,
    format_distance_spoken,
    render_nearby_amenities_response,
)
from backend.orchestrator.services.provider_tools import TOOL_DESCRIPTIONS
from backend.orchestrator.services.tool_executor import execute_nearby_amenities
from backend.orchestrator.tools.schemas import NearbyAmenitiesRequest, UpdateCustomerRequirementsRequest
from backend.services.location_intelligence import (
    GeoapifyProvider,
    LocationIntelligenceService,
    ResolutionStatus,
    close_location_service,
    get_location_service,
    reset_location_service,
)
from backend.services.location_intelligence.address_normalizer import normalize_indian_location_query


@pytest.fixture
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _create_conversation(db_session, *, temp_requirements=None) -> Conversation:
    conv = Conversation(
        channel="browser_text",
        external_session_id=uuid.uuid4().hex,
        temp_requirements=temp_requirements or {},
    )
    db_session.add(conv)
    db_session.commit()
    db_session.refresh(conv)
    return conv


def _add_tool_message(db_session, conversation_id: int, tool_name: str, tool_result: dict[str, Any]) -> None:
    msg = MessageModel(
        conversation_id=conversation_id,
        turn_id=1,
        role="tool",
        content=json.dumps(tool_result),
        tool_name=tool_name,
        tool_result=tool_result,
    )
    db_session.add(msg)
    db_session.commit()


def _geoapify_geocode_item(
    *,
    name: str,
    formatted: str,
    lat: float,
    lon: float,
    city: str = "Bengaluru",
    suburb: str = "Whitefield",
    result_type: str = "suburb",
    match_type: str = "full_match",
    confidence: float = 0.95,
    place_id: str = "place-1",
) -> dict[str, Any]:
    return {
        "name": name,
        "formatted": formatted,
        "lat": lat,
        "lon": lon,
        "city": city,
        "suburb": suburb,
        "state": "Karnataka",
        "country": "India",
        "result_type": result_type,
        "place_id": place_id,
        "rank": {"confidence": confidence, "match_type": match_type},
    }


def _geoapify_feature(
    *,
    name: str,
    formatted: str,
    lat: float,
    lon: float,
    city: str = "Bengaluru",
    suburb: str = "Whitefield",
    result_type: str = "suburb",
    match_type: str = "full_match",
    confidence: float = 0.95,
    place_id: str = "place-1",
    distance: float | None = None,
    address_line2: str = "",
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "name": name,
        "formatted": formatted,
        "lat": lat,
        "lon": lon,
        "city": city,
        "suburb": suburb,
        "state": "Karnataka",
        "country": "India",
        "result_type": result_type,
        "place_id": place_id,
        "rank": {"confidence": confidence, "match_type": match_type},
    }
    if distance is not None:
        props["distance"] = distance
    if address_line2:
        props["address_line2"] = address_line2
    return {"type": "Feature", "properties": props, "geometry": {"type": "Point", "coordinates": [lon, lat]}}


def _make_mock_service(handler, *, enabled: bool = True, max_budget: int = 5) -> LocationIntelligenceService:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = GeoapifyProvider(
        api_key="TEST_SECRET_KEY_123",
        client=client,
    )
    return LocationIntelligenceService(
        geoapify_provider=provider,
        enabled=enabled,
        max_requests_per_conversation=max_budget,
    )


class TestSchemasAndFormatting:
    def test_nearby_amenities_schema_supports_contextual_and_reference_fields(self):
        req_ctx = NearbyAmenitiesRequest(categories=["schools"], radius=1500)
        assert req_ctx.location is None
        assert req_ctx.use_context is True

        req_proj = NearbyAmenitiesRequest(project_name="Prestige Shantiniketan", limit=3)
        assert req_proj.project_name == "Prestige Shantiniketan"
        assert req_proj.limit == 3

        with pytest.raises(ValidationError):
            NearbyAmenitiesRequest(use_context=False)

        with pytest.raises(ValidationError):
            NearbyAmenitiesRequest(location="Whitefield", unknown_field="x")

    def test_tool_description_includes_intent_disambiguation(self):
        desc = TOOL_DESCRIPTIONS["nearby_amenities"]
        assert "project_name" in desc
        assert "property_reference" in desc
        assert "swimming pool" in desc.lower()

    def test_distance_formatting_and_missing_distance_safety(self):
        assert format_distance_display(86.4) == "86 m"
        assert format_distance_display(1240) == "1.2 km"
        assert format_distance_display(None) == "distance unavailable"
        assert format_distance_display(True) == "distance unavailable"

        assert format_distance_spoken(450) == "about 450 metres away"
        assert format_distance_spoken(1240) == "approximately 1.2 kilometres away"
        assert format_distance_spoken(None) == "with distance unavailable"

    def test_render_deduplicates_sorts_caps_and_includes_attribution(self):
        raw = {
            "tool": "nearby_amenities",
            "location": "Whitefield, Bengaluru",
            "origin": {"name": "Whitefield", "precision": "locality"},
            "origin_precision": "locality",
            "distance_type": "straight_line_proximity",
            "provider": "geoapify",
            "radius_meters": 2000,
            "limit": 5,
            "amenities": {
                "hospitals": {
                    "display_label": "Hospitals",
                    "places": [
                        {"name": "Far Hospital", "address": "Road B", "distance_meters": 1850},
                        {"name": "Unknown Dist Hospital", "address": "Road Z", "distance_meters": None},
                        {"name": "Manipal Hospital", "address": "ITPL Main Rd", "distance_meters": 450},
                        {"name": "Manipal Hospital", "address": "ITPL Main Rd", "distance_meters": 450},
                        {"name": "Cloudnine", "address": "Whitefield", "distance_meters": 900},
                        {"name": "Extra 5", "address": "Rd 5", "distance_meters": 1100},
                        {"name": "Extra 6", "address": "Rd 6", "distance_meters": 1500},
                    ],
                }
            },
        }
        out = render_nearby_amenities_response(raw)
        assert "Manipal Hospital — 450 m" in out["text"]
        assert out["text"].count("Manipal Hospital") == 1
        assert "Unknown Dist Hospital" not in out["text"]
        assert "Straight-line distances from the Whitefield reference point" in out["text"]
        assert "Geoapify & OpenStreetMap contributors" in out["text"]
        assert "minute" not in out["text"].lower()
        assert "about 450 metres away" in out["spoken_text"]


class TestConversationalExecutionAndContext:
    @pytest.mark.asyncio
    async def test_standalone_query_and_contextual_followup_reuse_coordinates(self, db_session):
        conv = _create_conversation(db_session, temp_requirements={"location": "Bengaluru", "configuration": "2 BHK"})
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            if "geocode" in request.url.path:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            _geoapify_geocode_item(
                                name="Whitefield",
                                formatted="Whitefield, Bengaluru, Karnataka, India",
                                lat=12.9698,
                                lon=77.7500,
                                suburb="Whitefield",
                                result_type="suburb",
                            )
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "features": [
                        _geoapify_feature(
                            name="Manipal Hospital Whitefield",
                            formatted="ITPL Main Road, Whitefield",
                            lat=12.971,
                            lon=77.751,
                            result_type="amenity",
                            distance=450,
                            address_line2="ITPL Main Road, Whitefield",
                        )
                    ]
                },
            )

        svc = _make_mock_service(handler)
        try:
            res1 = await execute_nearby_amenities(
                location="Whitefield, Bengaluru",
                categories=["hospitals"],
                radius=2000,
                session=db_session,
                conversation_id=conv.conversation_id,
                session_id=conv.external_session_id,
                location_service=svc,
            )
            assert res1.get("error") is None
            assert res1["origin_precision"] == "locality"
            assert len(calls) == 2  # 1 geocode + 1 places

            # Verify customer requirements are intact and _location_context is stripped cleanly
            reqs = _get_current_requirements(db_session, conv.conversation_id)
            assert reqs.location == "Bengaluru"
            assert reqs.configuration == "2 BHK"
            assert _safe_requirements(conv.temp_requirements).location == "Bengaluru"
            assert LOCATION_CONTEXT_KEY in (conv.temp_requirements or {})

            # Updating customer requirements must preserve _location_context
            update_temp_requirements(db_session, conv.conversation_id, {"location": "Bengaluru", "configuration": "3 BHK"})
            db_session.commit()
            assert get_location_context(db_session, conv.conversation_id) is not None

            # Follow-up: "What about schools within 1 km?" without repeating location
            res2 = await execute_nearby_amenities(
                categories=["schools"],
                radius=1000,
                use_context=True,
                session=db_session,
                conversation_id=conv.conversation_id,
                session_id=conv.external_session_id,
                location_service=svc,
            )
            assert res2.get("error") is None
            assert res2["radius_meters"] == 1000
            # No second geocode call needed!
            assert sum(1 for p in calls if "geocode" in p) == 1
        finally:
            await svc._geoapify.close()

    @pytest.mark.asyncio
    async def test_project_name_resolution_and_city_only_rejection(self, db_session):
        conv = _create_conversation(db_session)

        def handler(request: httpx.Request) -> httpx.Response:
            q = request.url.params.get("text", "")
            if "Prestige Shantiniketan" in q:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            _geoapify_geocode_item(
                                name="Prestige Shantiniketan",
                                formatted="Prestige Shantiniketan, Whitefield, Bengaluru",
                                lat=12.990,
                                lon=77.728,
                                result_type="building",
                            )
                        ]
                    },
                )
            return httpx.Response(
                200,
                json={
                    "results": [
                        _geoapify_geocode_item(
                            name="Bengaluru",
                            formatted="Bengaluru, Karnataka, India",
                            lat=12.9716,
                            lon=77.5946,
                            suburb="",
                            result_type="city",
                        )
                    ]
                },
            )

        svc = _make_mock_service(handler)
        try:
            res_proj = await execute_nearby_amenities(
                project_name="Prestige Shantiniketan",
                location="Whitefield, Bengaluru",
                categories=["metro"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_proj.get("error") is None
            assert res_proj["origin_precision"] in {"property", "project"}

            res_city = await execute_nearby_amenities(
                location="Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_city["error"] == "city_only_location"
        finally:
            await svc._geoapify.close()

    @pytest.mark.asyncio
    async def test_property_reference_resolution_live_and_insufficient_evidence(self, db_session):
        conv = _create_conversation(db_session)
        _add_tool_message(
            db_session,
            conv.conversation_id,
            "search_live_properties",
            {
                "items": [
                    {
                        "provider": "99acres",
                        "external_id": "A1",
                        "title": "2 BHK in Brigade Lakefront",
                        "project_name": "Brigade Lakefront",
                        "locality": "Whitefield",
                        "city": "Bengaluru",
                    },
                    {
                        "provider": "magicbricks",
                        "external_id": "M2",
                        "title": "City-only Apartment",
                        "city": "Bengaluru",
                    },
                ],
                "_evidence": [
                    {
                        "provider": "99acres",
                        "external_id": "A1",
                        "latitude": 12.991,
                        "longitude": 77.715,
                        "location_precision": "project",
                    }
                ],
            },
        )

        # First listing has verified coords -> 0 geocode calls, 1 places call
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            return httpx.Response(200, json={"features": []})

        svc = _make_mock_service(handler)
        try:
            res_first = await execute_nearby_amenities(
                property_reference="first",
                categories=["parks"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_first.get("error") is None
            assert res_first["property"]["title"] == "2 BHK in Brigade Lakefront"
            assert all("places" in c for c in calls)

            # Second listing has city-only evidence -> rejected with 0 upstream calls
            before = len(calls)
            res_second = await execute_nearby_amenities(
                property_reference="second",
                categories=["parks"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_second["error"] == "insufficient_evidence"
            assert len(calls) == before

            # Ambiguous "this property" when 2 listings are shown
            res_ambig = await execute_nearby_amenities(
                property_reference="this property",
                categories=["parks"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_ambig["error"] == "ambiguous_reference"

            # Out of range "property 5"
            res_oor = await execute_nearby_amenities(
                property_reference="property 5",
                categories=["parks"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_oor["error"] == "out_of_range"
        finally:
            await svc._geoapify.close()


class TestSafeguardsAndErrors:
    @pytest.mark.asyncio
    async def test_unsupported_category_ambiguous_location_budget_and_secret_redaction(self, db_session):
        conv = _create_conversation(db_session)
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            q = request.url.params.get("text", "")
            if "Electronic City" in q:
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            _geoapify_geocode_item(
                                name="Electronic City Phase 1",
                                formatted="Electronic City Phase 1, Bengaluru",
                                lat=12.845,
                                lon=77.660,
                                suburb="Electronic City Phase 1",
                                place_id="p1",
                            ),
                            _geoapify_geocode_item(
                                name="Electronic City Phase 2",
                                formatted="Electronic City Phase 2, Bengaluru",
                                lat=12.840,
                                lon=77.675,
                                suburb="Electronic City Phase 2",
                                place_id="p2",
                            ),
                        ]
                    },
                )
            if "SecretLeak" in q:
                return httpx.Response(401, json={"message": "Invalid apiKey=TEST_SECRET_KEY_123"})
            return httpx.Response(200, json={"results": []})

        svc = _make_mock_service(handler, max_budget=2)
        try:
            # Unsupported category fails fast without HTTP calls
            res_unsup = await execute_nearby_amenities(
                location="Whitefield, Bengaluru",
                categories=["helipads"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_unsup["error"] == "unsupported_category"
            assert calls == 0

            # Ambiguous location returns candidates
            res_ambig = await execute_nearby_amenities(
                location="Electronic City, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                session_id="budget-s1",
                location_service=svc,
            )
            assert res_ambig["error"] == "ambiguous_location"
            rendered_ambig = render_nearby_amenities_response(res_ambig)
            assert "Electronic City Phase 1" in rendered_ambig["text"]

            # Secret redaction on auth error
            res_auth = await execute_nearby_amenities(
                location="SecretLeak, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                session_id="budget-s1",
                location_service=svc,
            )
            assert res_auth["error"] == "auth_error"
            assert "TEST_SECRET_KEY_123" not in json.dumps(res_auth)

            # Budget exhausted on 3rd request in same session
            res_budget = await execute_nearby_amenities(
                location="Koramangala, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                session_id="budget-s1",
                location_service=svc,
            )
            assert res_budget["error"] == "budget_exceeded"
        finally:
            await svc._geoapify.close()

    def test_grounded_rendering_and_fallback_for_nearby_amenities(self, db_session):
        conv = _create_conversation(db_session)
        tool_results = [
            {
                "tool_name": "nearby_amenities",
                "arguments": {"location": "Whitefield, Bengaluru"},
                "result": {
                    "tool": "nearby_amenities",
                    "location": "Whitefield, Bengaluru",
                    "origin": {"name": "Whitefield", "precision": "locality"},
                    "origin_precision": "locality",
                    "distance_type": "straight_line_proximity",
                    "provider": "geoapify",
                    "radius_meters": 2000,
                    "amenities": {
                        "schools": {
                            "display_label": "Schools",
                            "places": [
                                {"name": "Deens Academy", "address": "ECC Rd", "distance_meters": 620}
                            ],
                        }
                    },
                },
            }
        ]
        demo_rendered = _render_grounded_demo_response(db_session, conv.conversation_id, tool_results)
        assert demo_rendered is not None
        assert "Deens Academy — 620 m" in demo_rendered[0]

        fallback = _build_grounded_fallback(
            session=db_session,
            session_id=conv.external_session_id,
            conversation_id=conv.conversation_id,
            turn_id=1,
            tool_results=tool_results,
            tool_iterations=1,
            exc=RuntimeError("Groq unavailable"),
        )
        assert fallback is not None
        assert "Deens Academy — 620 m" in fallback.reply
        assert "620 metres away" in (fallback.spoken_reply or "")

    @pytest.mark.asyncio
    async def test_runtime_singleton_and_disabled_flag(self, monkeypatch):
        await close_location_service()
        reset_location_service()
        monkeypatch.setattr(app_config, "LOCATION_INTELLIGENCE_ENABLED", False)
        svc = get_location_service()
        assert svc._enabled is False
        res = await execute_nearby_amenities(location="Whitefield, Bengaluru", location_service=svc)
        assert res["error"] == "disabled"
        await close_location_service()
        reset_location_service()


class TestPhase7I41CorrectnessAudit:
    @pytest.mark.asyncio
    async def test_failed_new_location_does_not_reuse_old_coords_and_conversations_isolated(self, db_session):
        conv1 = _create_conversation(db_session)
        conv2 = _create_conversation(db_session)

        def handler(request: httpx.Request) -> httpx.Response:
            q = request.url.params.get("text", "")
            if "geocode" in request.url.path:
                if "Whitefield" in q:
                    return httpx.Response(
                        200,
                        json={
                            "results": [
                                _geoapify_geocode_item(
                                    name="Whitefield",
                                    formatted="Whitefield, Bengaluru",
                                    lat=12.9698,
                                    lon=77.7500,
                                    suburb="Whitefield",
                                    result_type="suburb",
                                )
                            ]
                        },
                    )
                return httpx.Response(200, json={"results": []})
            return httpx.Response(200, json={"features": []})

        svc = _make_mock_service(handler)
        try:
            ok1 = await execute_nearby_amenities(
                location="Whitefield, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv1.conversation_id,
                location_service=svc,
            )
            assert ok1.get("error") is None

            # Failed new location in conv1 must NOT fall back to Whitefield coords
            fail_new = await execute_nearby_amenities(
                location="NonexistentPlaceXYZ, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv1.conversation_id,
                location_service=svc,
            )
            assert fail_new["error"] == "unresolved_location"

            # Separate conversation conv2 must NOT inherit conv1's Whitefield context
            ctx_isolated = await execute_nearby_amenities(
                categories=["schools"],
                use_context=True,
                session=db_session,
                conversation_id=conv2.conversation_id,
                location_service=svc,
            )
            assert ctx_isolated["error"] == "missing_location"
        finally:
            await svc._geoapify.close()

    @pytest.mark.asyncio
    async def test_explicit_property_id_restricted_to_same_conversation(self, db_session):
        conv_a = _create_conversation(db_session)
        conv_b = _create_conversation(db_session)
        _add_tool_message(
            db_session,
            conv_a.conversation_id,
            "get_property_details",
            {
                "property_id": 9991,
                "title": "Private ConvA Villa",
                "locality": "Whitefield",
                "city": "Bengaluru",
            },
        )

        # conv_a can reference "this property" or "9991"
        ev_a = resolve_property_location_evidence(
            db_session, conv_a.conversation_id, property_reference="this property"
        )
        assert ev_a["status"] == "locality_fallback"

        # conv_b CANNOT access property 9991 even by explicit ID
        ev_b = resolve_property_location_evidence(
            db_session, conv_b.conversation_id, property_reference="9991"
        )
        assert ev_b["status"] == "property_not_in_conversation"

    @pytest.mark.asyncio
    async def test_provider_isolation_and_security_guards(self, monkeypatch):
        # Disabling location intelligence + empty MAPPLS_API_KEY makes 0 external requests
        monkeypatch.setattr(app_config, "LOCATION_INTELLIGENCE_ENABLED", False)
        monkeypatch.setattr(app_config, "GEOAPIFY_ENABLED", True)
        monkeypatch.setattr(app_config, "MAPPLS_API_KEY", "")
        res = await execute_nearby_amenities(location="Whitefield, Bengaluru")
        assert res["error"] == "mappls_not_configured"

        # Client cannot inject _location_context via UpdateCustomerRequirementsRequest
        with pytest.raises(ValidationError):
            UpdateCustomerRequirementsRequest(_location_context={"latitude": 12.9, "longitude": 77.7})

        # Public requirement stripping excludes _location_context
        stripped = strip_internal_requirement_keys(
            {"location": "Bengaluru", "_location_context": {"latitude": 12.9, "longitude": 77.7}}
        )
        assert stripped == {"location": "Bengaluru"}

        # httpx.URL objects in LogRecord args must have apiKey redacted
        import logging
        from backend.services.location_intelligence.geoapify_provider import _CredentialRedactionFilter

        rec = logging.LogRecord(
            name="httpx",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="HTTP Request: %s %s %s",
            args=("GET", httpx.URL("https://api.geoapify.com/v1/geocode/search?text=Whitefield&apiKey=TOP_SECRET_999"), "200 OK"),
            exc_info=None,
        )
        assert _CredentialRedactionFilter().filter(rec) is True
        assert "TOP_SECRET_999" not in rec.getMessage()
        assert "[REDACTED]" in rec.getMessage()


class TestPhase7I42NormalizationAndDeterministicIntent:
    def test_indian_address_normalization_and_no_silent_city_assumption(self):
        q1 = normalize_indian_location_query("Whitefield, Bangalore")
        q2 = normalize_indian_location_query("Whitefield, Bengaluru")
        q3 = normalize_indian_location_query("Whitefield Bengaluru Karnataka")
        assert q1.normalized_query == "Whitefield, Bengaluru, Karnataka, India"
        assert q2.normalized_query == "Whitefield, Bengaluru, Karnataka, India"
        assert q3.normalized_query == "Whitefield, Bengaluru, Karnataka, India"

        # Bare locality without city context must NOT silently assume Bengaluru
        q_bare = normalize_indian_location_query("Indiranagar")
        assert q_bare.city is None
        assert "Bengaluru" not in q_bare.normalized_query

    @pytest.mark.asyncio
    async def test_project_cache_separation_and_no_silent_locality_downgrade(self, db_session):
        conv = _create_conversation(db_session)
        geocode_calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if "geocode" in request.url.path:
                geocode_calls.append(request.url.params.get("text", ""))
                # Return ONLY a suburb/locality candidate (no building/project match)
                return httpx.Response(
                    200,
                    json={
                        "results": [
                            _geoapify_geocode_item(
                                name="Whitefield",
                                formatted="Whitefield, Bengaluru, Karnataka, India",
                                lat=12.9698,
                                lon=77.7500,
                                suburb="Whitefield",
                                result_type="suburb",
                            )
                        ]
                    },
                )
            return httpx.Response(200, json={"features": []})

        svc = _make_mock_service(handler)
        try:
            # Project query must NOT silently downgrade to LOCALITY
            res_proj = await execute_nearby_amenities(
                project_name="Prestige Shantiniketan",
                location="Whitefield",
                city="Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_proj["error"] == "project_downgrade_requires_confirmation"

            # Locality query for Whitefield, Bengaluru still resolves as LOCALITY
            res_loc = await execute_nearby_amenities(
                location="Whitefield, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert res_loc.get("error") is None
            assert res_loc["origin_precision"] == "locality"
            assert len(geocode_calls) == 2
        finally:
            await svc._geoapify.close()

    def test_deterministic_amenity_intent_and_safeguard_exclusions(self):
        # Positive unambiguous cases
        p1 = parse_deterministic_amenity_intent("What hospitals are near Whitefield, Bengaluru?")
        assert p1 is not None and p1.location == "Whitefield, Bengaluru" and p1.categories == ("hospitals",)

        p2 = parse_deterministic_amenity_intent(
            "What about schools?",
            prior_location_context={"status": "resolved", "radius": 3000, "categories": ["hospitals"]},
        )
        assert p2 is not None and p2.use_context is True and p2.categories == ("schools",)

        p3 = parse_deterministic_amenity_intent(
            "Within 500 metres?",
            prior_location_context={"status": "resolved", "radius": 3000, "categories": ["schools"]},
        )
        assert p3 is not None and p3.use_context is True and p3.radius == 500 and p3.categories == ("schools",)

        p4 = parse_deterministic_amenity_intent("Show the nearest three schools near Whitefield, Bengaluru")
        assert p4 is not None and p4.limit == 3 and p4.categories == ("schools",)

        p5 = parse_deterministic_amenity_intent("What hospitals are near Prestige Shantiniketan, Whitefield, Bengaluru?")
        assert p5 is not None and p5.project_name == "Prestige Shantiniketan" and p5.location == "Whitefield" and p5.city == "Bengaluru"

        # Safeguard exclusions: must NEVER intercept
        excluded = [
            "Show apartments near hospitals.",
            "Find houses within 2 km of a school.",
            "Does this apartment have a gym?",
            "Compare the first two properties.",
            "Save this property.",
            "Schedule a callback.",
            "Change my preferred location.",
            "I don't want properties near hospitals.",
        ]
        for msg in excluded:
            assert parse_deterministic_amenity_intent(
                msg,
                prior_location_context={"status": "resolved", "radius": 3000, "categories": ["hospitals"]},
                has_displayed_properties=True,
            ) is None

    @pytest.mark.asyncio
    async def test_failed_new_location_marks_pending_and_blocks_followup_reuse(self, db_session):
        conv = _create_conversation(db_session)

        def handler(request: httpx.Request) -> httpx.Response:
            q = request.url.params.get("text", "")
            if "geocode" in request.url.path:
                if "Whitefield" in q:
                    return httpx.Response(
                        200,
                        json={
                            "results": [
                                _geoapify_geocode_item(
                                    name="Whitefield",
                                    formatted="Whitefield, Bengaluru, Karnataka, India",
                                    lat=12.9698,
                                    lon=77.7500,
                                    suburb="Whitefield",
                                    result_type="suburb",
                                )
                            ]
                        },
                    )
                return httpx.Response(200, json={"results": []})
            return httpx.Response(200, json={"features": []})

        svc = _make_mock_service(handler)
        try:
            t1 = await execute_nearby_amenities(
                location="Whitefield, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert t1.get("error") is None

            t2 = await execute_nearby_amenities(
                location="Electronic City, Bengaluru",
                categories=["hospitals"],
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert t2["error"] == "unresolved_location"

            # T3: category-only follow-up must NOT silently reuse T1 Whitefield!
            t3 = await execute_nearby_amenities(
                categories=["schools"],
                use_context=True,
                session=db_session,
                conversation_id=conv.conversation_id,
                location_service=svc,
            )
            assert t3["error"] == "pending_clarification"
        finally:
            await svc._geoapify.close()

    def test_spoken_metro_followup_variants_preserve_context(self):
        ctx = {"status": "resolved", "radius": 3000, "categories": ["schools"]}
        variants = [
            ("What about metro station? Are there any near within 5 kilometer?", "metro_stations", 5000),
            ("What about metro station?", "metro_stations", 3000),
            ("Are there any near within 5 kilometer?", "schools", 5000),
            ("Any metro around here?", "metro_stations", 3000),
            ("What about metro stations nearby?", "metro_stations", 3000),
            ("Is there a metro within five kilometres?", "metro_stations", 5000),
            ("Any metro stations within 5 kms?", "metro_stations", 5000),
        ]
        for query, expected_cat, expected_rad in variants:
            parsed = parse_deterministic_amenity_intent(query, prior_location_context=ctx)
            assert parsed is not None, query
            assert parsed.use_context is True, query
            assert parsed.location is None, query
            assert expected_cat in parsed.categories, query
            assert parsed.radius == expected_rad, query
