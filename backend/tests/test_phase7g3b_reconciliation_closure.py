# -*- coding: utf-8 -*-
"""Phase 7G.3B regression closure tests (Scenarios A-R)."""

from __future__ import annotations

from decimal import Decimal
import uuid

from fastapi.testclient import TestClient
import pytest

from backend import config
from backend.database import get_db
from backend.main import app
from backend.models import Conversation, Message, Property
from backend.orchestrator.providers.base import BaseLLMProvider, ProviderResponse, ToolCall
from backend.orchestrator.schemas import (
    AgentResponse,
    CustomerConversionState,
    CustomerRequirements,
    NextAction,
    ProviderCoverageSummary,
    SearchOutcomeInfo,
)
from backend.orchestrator.services.agent_service import (
    _extract_explicit_personal_requirements,
    run_agent_loop,
)
from backend.orchestrator.services.conversation import create_conversation
from backend.tests.test_multi_turn_conversations import chat, say, tool


class _ScriptedLLMProvider(BaseLLMProvider):
    def __init__(self, responses: list[ProviderResponse]) -> None:
        self._responses = list(responses)
        self.calls = 0

    async def chat_completion(self, messages, tools=None) -> ProviderResponse:  # type: ignore[override]
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]


def _new_conv(dbsession) -> tuple[str, int]:
    conv = create_conversation(dbsession, channel="browser_text")
    dbsession.flush()
    return conv.external_session_id, conv.conversation_id


@pytest.mark.asyncio
async def test_scenario_a_rv7g001_exact_t2_reproduction(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [ProviderResponse(content="Great! What configuration and budget are you looking for?")]
    )

    res = await run_agent_loop(
        dbsession, sid, "I'm looking to buy an apartment in Bangalore.", provider=provider
    )
    assert res.requirements.location == "Bangalore"
    assert res.requirements.property_type == "apartment"
    conv = dbsession.get(Conversation, conv_id)
    assert conv is not None
    assert conv.temp_requirements["location"] == "Bangalore"
    assert conv.temp_requirements["property_type"] == "apartment"


@pytest.mark.asyncio
async def test_scenario_b_complete_model_update_no_redundant_deterministic_mutation(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_complete",
                        function_name="update_customer_requirements",
                        arguments={
                            "location": "Bangalore",
                            "property_type": "apartment",
                            "configuration": "2 BHK",
                            "budget_max": "8000000",
                        },
                    )
                ],
            ),
            ProviderResponse(content="Saved all four criteria."),
        ]
    )

    res = await run_agent_loop(
        dbsession, sid, "I want a 2 BHK apartment in Bangalore under 80 lakh.", provider=provider
    )
    assert res.requirements.location == "Bangalore"
    assert res.requirements.property_type == "apartment"
    assert res.requirements.configuration == "2 BHK"
    assert res.requirements.budget_max == Decimal("8000000")

    audit_rows = (
        dbsession.query(Message)
        .filter(
            Message.conversation_id == conv_id,
            Message.role == "tool",
            Message.tool_name == "update_customer_requirements",
        )
        .all()
    )
    assert len(audit_rows) == 1
    assert audit_rows[0].tool_call_id == "call_complete"


@pytest.mark.asyncio
async def test_scenario_c_reproduces_partial_successful_model_update_scope_guard(dbsession, monkeypatch):
    """Documents Section 3 reproduction: when model calls update_customer_requirements
    with only location, the successful-tool scope guard preserves the model's update
    and does not inject additional fields (which preserves test_multi_turn_conversations contracts).
    """
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_partial",
                        function_name="update_customer_requirements",
                        arguments={"location": "Bangalore"},
                    )
                ],
            ),
            ProviderResponse(content="Saved Bangalore."),
        ]
    )

    res = await run_agent_loop(
        dbsession, sid, "I want a 2 BHK apartment in Bangalore under 80 lakh.", provider=provider
    )
    assert res.requirements.location == "Bangalore"
    assert res.requirements.property_type is None
    assert res.requirements.configuration is None
    assert res.requirements.budget_max is None

    audit_rows = (
        dbsession.query(Message)
        .filter(
            Message.conversation_id == conv_id,
            Message.role == "tool",
            Message.tool_name == "update_customer_requirements",
        )
        .all()
    )
    assert len(audit_rows) == 1
    assert audit_rows[0].tool_call_id == "call_partial"


@pytest.mark.asyncio
async def test_scenario_d_and_e_partial_update_preserves_unrelated_and_allows_correction(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, _ = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(content="Saved Bangalore apartment."),
            ProviderResponse(content="Added 2 BHK."),
            ProviderResponse(content="Updated to 3 BHK."),
        ]
    )

    await run_agent_loop(dbsession, sid, "I want an apartment in Bangalore.", provider=provider)
    r2 = await run_agent_loop(dbsession, sid, "I need a 2 BHK.", provider=provider)
    assert r2.requirements.location == "Bangalore"
    assert r2.requirements.property_type == "apartment"
    assert r2.requirements.configuration == "2 BHK"

    r3 = await run_agent_loop(dbsession, sid, "Actually make it 3 BHK.", provider=provider)
    assert r3.requirements.location == "Bangalore"
    assert r3.requirements.property_type == "apartment"
    assert r3.requirements.configuration == "3 BHK"


@pytest.mark.asyncio
async def test_scenario_f_conflicting_budget_does_not_overwrite_existing(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, _ = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_min",
                        function_name="update_customer_requirements",
                        arguments={"budget_min": "9000000"},
                    )
                ],
            ),
            ProviderResponse(content="Saved min 90L."),
            ProviderResponse(content="Cannot set max below min."),
        ]
    )

    r1 = await run_agent_loop(dbsession, sid, "Minimum 90 lakh.", provider=provider)
    assert r1.requirements.budget_min == Decimal("9000000")

    r2 = await run_agent_loop(dbsession, sid, "My budget is under 60 lakh.", provider=provider)
    assert r2.requirements.budget_min == Decimal("9000000")
    assert r2.requirements.budget_max is None


def test_scenario_g_ambiguous_alternatives_remain_unresolved():
    assert _extract_explicit_personal_requirements("Looking for an apartment or villa in Bangalore or Pune.") == {}
    assert _extract_explicit_personal_requirements("I want a 2 or 3 BHK flat.") == {
        "property_type": "apartment"
    }


def test_scenario_h_successful_demo_search_with_incomplete_criteria_no_duplicate_search(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    with chat.session_factory() as db:
        db.add(
            Property(
                project_name="Skyline Residency",
                location="Whitefield",
                property_type="apartment",
                configuration="2 BHK",
                listing_price=Decimal("7500000"),
                source_name="kaggle_house_price_india",
            )
        )
        db.commit()

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find a 2 BHK apartment in Whitefield under 80 lakh",
        tool("search_properties", {"location": "Whitefield"}),
        say("Here is a property in Whitefield."),
    )
    assert r1["requirements"]["location"] == "Whitefield"
    assert r1["requirements"]["configuration"] is None
    assert len(r1["matched_properties"]) == 1
    assert len(chat.last_calls) == 2


@pytest.mark.asyncio
async def test_scenario_i_live_search_incomplete_criteria_no_duplicate_dispatch(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "live")
    sid, conv_id = _new_conv(dbsession)
    dispatch_count = 0

    async def _fake_live_search(**kwargs):
        nonlocal dispatch_count
        dispatch_count += 1
        return {
            "tool": "search_live_properties",
            "mode": "live",
            "items": [],
            "total": 0,
            "credits": {"used_this_search": 0, "remaining": 3},
            "providers": {"requested": ["99acres"], "active": ["99acres"]},
        }

    monkeypatch.setattr(
        "backend.orchestrator.services.agent_service.execute_search_live_properties",
        _fake_live_search,
    )
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_live_1",
                        function_name="search_live_properties",
                        arguments={"location": "Whitefield"},
                    )
                ],
            ),
            ProviderResponse(content="Searched Whitefield."),
        ]
    )

    res = await run_agent_loop(
        dbsession, sid, "Search 2 BHK apartment in Whitefield under 80 lakh", provider=provider
    )
    assert dispatch_count == 1
    assert res.requirements.location == "Whitefield"
    assert res.requirements.configuration is None


@pytest.mark.asyncio
async def test_scenario_j_k_l_m_n_guards(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, _ = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(content="Saved Bangalore apartment."),
            ProviderResponse(content="Exploratory only."),
            ProviderResponse(content="Not saved."),
            ProviderResponse(content="Saved 2 BHK Whitefield without searching."),
            ProviderResponse(content="Noted exclusions and third party."),
            ProviderResponse(content="Showing details."),
        ]
    )

    await run_agent_loop(dbsession, sid, "I want an apartment in Bangalore.", provider=provider)
    r_exp = await run_agent_loop(
        dbsession,
        sid,
        "Just for comparison, don't change my saved preferences, villas in Pune.",
        provider=provider,
    )
    assert r_exp.requirements.location == "Bangalore"
    assert r_exp.requirements.property_type == "apartment"

    r_nosave = await run_agent_loop(
        dbsession, sid, "Don't save my preferences, 3 BHK villa in Mumbai.", provider=provider
    )
    assert r_nosave.requirements.location == "Bangalore"
    assert r_nosave.requirements.configuration is None

    r_nosearch = await run_agent_loop(
        dbsession, sid, "I want a 2 BHK in Whitefield, don't search yet.", provider=provider
    )
    assert r_nosearch.requirements.location == "Whitefield"
    assert r_nosearch.requirements.configuration == "2 BHK"

    r_third = await run_agent_loop(
        dbsession, sid, "My friend wants a 4 BHK villa in Chennai.", provider=provider
    )
    assert r_third.requirements.location == "Whitefield"
    assert r_third.requirements.configuration == "2 BHK"

    r_ref = await run_agent_loop(dbsession, sid, "Tell me about property 12", provider=provider)
    assert r_ref.requirements.location == "Whitefield"


def test_scenario_o_agent_response_and_state_endpoint_match_persisted(monkeypatch, chat):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "I'm looking to buy an apartment in Bangalore.",
        say("What BHK and budget do you prefer?"),
    )
    assert r1["requirements"]["location"] == "Bangalore"
    assert r1["requirements"]["property_type"] == "apartment"

    with TestClient(app) as client:
        def _override():
            with chat.session_factory() as db:
                yield db

        app.dependency_overrides[get_db] = _override
        try:
            state_resp = client.get(f"/api/conversations/{sid}/state")
            assert state_resp.status_code == 200
            state_data = state_resp.json()
            assert state_data["requirements"]["location"] == "Bangalore"
            assert state_data["requirements"]["property_type"] == "apartment"
        finally:
            app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_scenario_p_requirement_update_rollback_remains_safe(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    dbsession.commit()

    provider = _ScriptedLLMProvider([ProviderResponse(content="Noted!")])
    await run_agent_loop(dbsession, sid, "I'm looking to buy an apartment in Bangalore.", provider=provider)
    dbsession.rollback()

    conv = dbsession.get(Conversation, conv_id)
    assert conv is not None
    assert conv.temp_requirements is None


def test_scenario_q_and_r_agent_response_schema_contract_and_types():
    resp = AgentResponse(
        session_id="s-1",
        turn_id=1,
        reply="Hi",
        intent="general_question",
        next_action=NextAction(action="await_user"),
    )
    assert isinstance(resp.requirements, CustomerRequirements)
    assert isinstance(resp.search_outcome, SearchOutcomeInfo)
    assert resp.provider_coverage is None
    assert resp.conversion_state is None
    cov = ProviderCoverageSummary(partial=False)
    conv_state = CustomerConversionState()
    assert isinstance(cov, ProviderCoverageSummary)
    assert isinstance(conv_state, CustomerConversionState)
