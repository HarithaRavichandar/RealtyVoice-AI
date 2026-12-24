# -*- coding: utf-8 -*-
"""End-to-end API integration tests for Batch 1 unified property discovery."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base, get_db
from backend.main import app
from backend.models.property import Property
from backend.orchestrator.providers.base import BaseLLMProvider, ProviderResponse, ToolCall
from backend.services.property_enrichment import run_property_enrichment


class _ScriptedLLMProvider(BaseLLMProvider):
    """Controlled mocked LLM provider double exercising the production agent loop."""

    def __init__(self, steps: list[list[ProviderResponse]]) -> None:
        self._steps = list(steps)
        self.calls: list[dict[str, Any]] = []

    async def chat_completion(self, messages: Any, tools: Any = None, **kwargs: Any) -> ProviderResponse:
        self.calls.append({"messages": messages, "tools": tools, **kwargs})
        if not self._steps:
            return ProviderResponse(content="Done.", tool_calls=[])
        turn_responses = self._steps[0]
        if len(turn_responses) > 1:
            return turn_responses.pop(0)
        self._steps.pop(0)
        return turn_responses[0]


def _seed_batch1_db(tmp_path: Path):
    db_path = tmp_path / "batch1_e2e.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    with SessionLocal() as s:
        s.add_all([
            Property(
                property_id=18189,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=3860000,
                description=(
                    "This exquisite 2 BHK Flat is offered for sale in Vinayaka Layout Whitefield, Bangalore. "
                    "Strategically situated in the Ravoos Rainbow site. Call for price."
                ),
                source_name="kaggle_house_price_india",
                raw_source_metadata={
                    "Title": "2 BHK Ready to Occupy Flat for sale in Ravoos Rainbow Vinayaka Layout-Whitefield, Whitefield",
                    "Furnishing": "Semi-Furnished",
                    "Bathroom": "2",
                    "Super Area": "1110 sqft",
                    "Transaction": "Resale",
                    "Status": "Ready to Move",
                },
            ),
            Property(
                property_id=16589,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=4880000,
                description=(
                    "This lovely 2 BHK Flat in whitefield, Bangalore is up for sale. "
                    "Opposite icon school."
                ),
                source_name="kaggle_house_price_india",
                raw_source_metadata={
                    "Title": "2 BHK Ready to Occupy Flat for sale Whitefield",
                    "Furnishing": "Unfurnished",
                    "Bathroom": "2",
                    "Balcony": "1",
                    "Carpet Area": "921 sqft",
                    "Floor": "2 out of 3",
                    "facing": "East",
                    "Ownership": "Freehold",
                    "Overlooking": "Main Road",
                    "Transaction": "New Property",
                    "Status": "Ready to Move",
                },
            ),
            Property(
                property_id=19001,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=6500000,
                description="2 BHK flat in Whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={
                    "Title": "2 BHK Flat for sale in Alpine Fiesta, Whitefield",
                    "Furnishing": "Semi-Furnished",
                    "Bathroom": "2",
                    "Carpet Area": "950 sqft",
                    "Status": "Ready to Move",
                },
            ),
            Property(
                property_id=19002,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=11500000,
                description="2 BHK flat in Whitefield, Bangalore at Prestige Shantiniketan complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={
                    "Title": "2 BHK Flat for sale in Prestige Shantiniketan, Whitefield",
                    "Furnishing": "Semi-Furnished",
                    "Bathroom": "2",
                    "Carpet Area": "1050 sqft",
                    "Status": "Ready to Move",
                },
            ),
        ])
        s.commit()

    run_property_enrichment(db_url, execute=True)
    return engine, SessionLocal


def test_batch1_e2e_turn_and_state_api(tmp_path: Path, monkeypatch):
    engine, SessionLocal = _seed_batch1_db(tmp_path)
    monkeypatch.setattr("backend.config.PROPERTY_SEARCH_MODE", "demo")

    provider = _ScriptedLLMProvider([
        # Turn 1: Initial search
        [
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-1",
                        function_name="search_properties",
                        arguments={
                            "location": "Whitefield, Bangalore",
                            "property_type": "Apartment",
                            "configuration": "2 BHK",
                            "max_budget": 10000000,
                        },
                    )
                ],
            ),
            ProviderResponse(content="Found properties.", tool_calls=[]),
        ],
        # Turn 2: Semi-furnished only (deterministic)
        # Turn 3: Property details for 16589
        [
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="tc-3",
                        function_name="get_property_details",
                        arguments={"property_id": 16589},
                    )
                ],
            ),
            ProviderResponse(content="Details for 16589.", tool_calls=[]),
        ],
        # Turn 4: Ambiguous area ("a carpet area of 900") handled deterministically
        # Turn 5: Minimum carpet area 900 sqft + 2 bathrooms (deterministic)
        # Turn 6: Increase budget to 1.2 crore (deterministic)
        # Turn 7: Remove furnishing restriction (deterministic)
    ])

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr("backend.orchestrator.services.agent_service.create_llm_provider", lambda: provider)

    try:
        with TestClient(app) as client:
            r_conv = client.post("/api/conversations", json={"channel": "browser_text"})
            assert r_conv.status_code in (200, 201)
            sid = r_conv.json()["session_id"]

            # Turn 1: 2 BHK under 1 Cr -> 3 matching properties (18189, 16589, 19001)
            r1 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Show me 2 BHK apartments in Whitefield, Bangalore under ₹1 crore."},
            )
            assert r1.status_code == 200
            d1 = r1.json()
            assert len(d1["matched_properties"]) == 3
            p18189 = next(p for p in d1["matched_properties"] if p["property_id"] == 18189)
            assert p18189["project_name_normalized"] == "Ravoos Rainbow"
            assert p18189["sub_locality"] == "Vinayaka Layout"
            assert p18189["locality"] == "Whitefield"
            assert p18189["furnishing"] == "semi_furnished"
            assert p18189["bathrooms"] == 2
            assert p18189["super_area_sqft"] == 1110.0
            assert p18189["price_conflict_status"] == "CALL_FOR_PRICE_CONFLICT"

            # Turn 2: Semi-furnished only -> must NOT return legacy refusal; returns 2 items (18189, 19001)
            r2 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Show me semi-furnished apartments only."},
            )
            assert r2.status_code == 200
            d2 = r2.json()
            assert "can't reliably filter" not in d2["reply"].lower()
            assert d2["requirements"]["furnishing"] == "semi_furnished"
            assert {p["property_id"] for p in d2["matched_properties"]} == {18189, 19001}

            # Turn 3: Property details for 16589 -> exposes 7i53.v3 enrichment
            r3 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Can you tell me more about property 16589?"},
            )
            assert r3.status_code == 200
            d3 = r3.json()
            assert "Unfurnished" in d3["reply"]
            assert "921" in d3["reply"]
            assert "Floor 2 out of 3" in d3["reply"]
            assert "East" in d3["reply"]
            assert "Freehold" in d3["reply"]
            assert "whitefield" in d3["reply"].lower()

            # Turn 4: Ambiguous area request -> asks honestly without guessing
            r4 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Show me apartments that have at least 2 bathrooms and a carpet area of 900."},
            )
            assert r4.status_code == 200
            d4 = r4.json()
            assert "minimum carpet area" in d4["reply"].lower()
            assert "exact" in d4["reply"].lower()

            # Turn 5: Unambiguous minimum carpet area 900 sqft + 2 bathrooms -> returns 19001 (semi + 2 bath + 950 carpet)
            r5 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Show me apartments with at least 2 bathrooms and a minimum carpet area of 900 sqft."},
            )
            assert r5.status_code == 200
            d5 = r5.json()
            assert [p["property_id"] for p in d5["matched_properties"]] == [19001]
            assert d5["requirements"]["min_bathrooms"] == 2
            assert d5["requirements"]["min_carpet_area_sqft"] == 900.0
            assert "Min 900" in (d5["requirements"]["area"] or "")

            # Turn 6: Increase budget to 1.2 Cr -> monotonic increase to {19001, 19002}, preserving all filters
            r6 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Increase my budget to 1.2 crore."},
            )
            assert r6.status_code == 200
            d6 = r6.json()
            assert {p["property_id"] for p in d6["matched_properties"]} == {19001, 19002}
            assert d6["requirements"]["furnishing"] == "semi_furnished"
            assert d6["requirements"]["min_bathrooms"] == 2

            # Turn 7: Remove furnishing restriction -> clears furnishing in state & effective search (now includes 16589 too)
            r7 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Remove the furnishing restriction."},
            )
            assert r7.status_code == 200
            d7 = r7.json()
            assert d7["requirements"]["furnishing"] is None
            assert {p["property_id"] for p in d7["matched_properties"]} == {16589, 19001, 19002}

            # Verify GET /api/conversations/{session_id}/state reflects latest requirements & enriched properties
            st = client.get(f"/api/conversations/{sid}/state")
            assert st.status_code == 200
            st_json = st.json()
            assert st_json["requirements"]["furnishing"] is None
            assert st_json["requirements"]["min_bathrooms"] == 2
            assert st_json["requirements"]["min_carpet_area_sqft"] == 900.0
            assert len(st_json["matched_properties"]) == 3

            # Turn 8: Open original listing for 2nd property -> actual identity, never "Property #2 (Property #2)"
            r8 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Open the original listing for the 2nd property."},
            )
            assert r8.status_code == 200
            d8 = r8.json()
            assert "Property #2 (Property #2)" not in d8["reply"]
            assert "19001" in d8["reply"] or "Alpine Fiesta" in d8["reply"]
            assert "historical dataset record" in d8["reply"].lower()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_batch1_ordinal_resolution_and_429_resilience(tmp_path: Path, monkeypatch):
    from backend.models.message import Message as MessageModel

    engine, SessionLocal = _seed_batch1_db(tmp_path)
    monkeypatch.setattr("backend.config.PROPERTY_SEARCH_MODE", "demo")

    class _RateLimitedOnTurn2Provider(BaseLLMProvider):
        def __init__(self) -> None:
            self.calls = 0

        async def chat_completion(self, messages: Any, tools: Any = None, **kwargs: Any) -> ProviderResponse:
            self.calls += 1
            if self.calls == 1:
                return ProviderResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc-init",
                            function_name="search_properties",
                            arguments={
                                "location": "Whitefield, Bangalore",
                                "property_type": "Apartment",
                                "configuration": "2 BHK",
                                "max_budget": 10000000,
                            },
                        )
                    ],
                )
            if self.calls == 2:
                return ProviderResponse(content="Initial results.", tool_calls=[])
            if self.calls == 3:
                return ProviderResponse(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc-det",
                            function_name="get_property_details",
                            arguments={"property_id": 16589},
                        )
                    ],
                )
            if self.calls == 4:
                return ProviderResponse(content="Details for 16589.", tool_calls=[])
            raise RuntimeError("429 Too Many Requests")

    provider = _RateLimitedOnTurn2Provider()

    def _override_get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr("backend.orchestrator.services.agent_service.create_llm_provider", lambda: provider)

    try:
        with TestClient(app) as client:
            sid = client.post("/api/conversations", json={"channel": "browser_text"}).json()["session_id"]

            # 1. Initial search -> [18189, 16589, 19001]
            r1 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Show me 2 BHK apartments in Whitefield, Bangalore under ₹1 crore."},
            )
            assert r1.status_code == 200
            second_pid = r1.json()["matched_properties"][1]["property_id"]
            assert second_pid == 16589

            # Inject a failed search tool message to verify failed searches do NOT replace the snapshot
            with SessionLocal() as s:
                from backend.orchestrator.services.conversation import get_conversation_by_session_id
                conv = get_conversation_by_session_id(s, sid)
                s.add(
                    MessageModel(
                        conversation_id=conv.conversation_id,
                        turn_id=99,
                        role="tool",
                        tool_name="search_properties",
                        tool_result={"error": "simulated_failure", "items": []},
                        content='{"error": "simulated_failure", "items": []}',
                    )
                )
                s.commit()

            # 2. Details of 2nd property (16589) followed by source navigation for 2nd property (and repeat!)
            r_det = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Tell me more about property 16589."},
            )
            assert r_det.status_code == 200
            assert "16589" in r_det.json()["reply"]

            # Source navigation for "the second property" resolves 16589 (same as index 1), ignoring failed search & details
            r_nav = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Open the original listing for the second property."},
            )
            assert r_nav.status_code == 200
            assert str(second_pid) in r_nav.json()["reply"]

            # Repeat original listing request produces the same resolved property ID
            r_nav2 = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Open the original listing for the second property."},
            )
            assert r_nav2.status_code == 200
            assert str(second_pid) in r_nav2.json()["reply"]

            # 3. Explicit property ID retains precedence over ordinal
            r_exp = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Open the original listing for property 18189."},
            )
            assert r_exp.status_code == 200
            assert "18189" in r_exp.json()["reply"]

            # 4. Budget refinement succeeds deterministically even when Groq would return 429!
            r_bud = client.post(
                "/api/agent/turn",
                json={"session_id": sid, "message": "Increase my budget to 1.2 crore."},
            )
            assert r_bud.status_code == 200
            assert r_bud.json()["requirements"]["budget_max"] == "12000000"
            assert len(r_bud.json()["matched_properties"]) == 4

            # 5. No duplicate assistant messages for the budget refinement turn
            with SessionLocal() as s:
                from backend.orchestrator.services.conversation import get_conversation_by_session_id
                conv = get_conversation_by_session_id(s, sid)
                cust_msgs = s.query(MessageModel).filter(
                    MessageModel.conversation_id == conv.conversation_id,
                    MessageModel.role == "customer",
                ).all()
                assert len(cust_msgs) == 6
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
