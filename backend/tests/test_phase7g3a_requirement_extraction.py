# -*- coding: utf-8 -*-
"""Phase 7G.3A regression tests for RV-7G-001: Reliable structured requirement extraction."""

from __future__ import annotations

from decimal import Decimal
import uuid

import pytest

from backend import config
from backend.models import Conversation, Message
from backend.orchestrator.providers.base import BaseLLMProvider, ProviderResponse, ToolCall
from backend.orchestrator.services.agent_service import (
    LIVE_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    _extract_explicit_personal_requirements,
    run_agent_loop,
)
from backend.orchestrator.services.conversation import create_conversation
from backend.orchestrator.services.provider_tools import TOOL_DESCRIPTIONS


class _ScriptedLLMProvider(BaseLLMProvider):
    """Deterministic offline LLM provider returning scripted responses."""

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


def test_prompts_and_tool_description_instruct_immediate_partial_save():
    assert "partial" in SYSTEM_PROMPT.lower()
    assert "update_customer_requirements" in SYSTEM_PROMPT
    assert "partial" in LIVE_SYSTEM_PROMPT.lower()
    assert "update_customer_requirements" in TOOL_DESCRIPTIONS
    desc = TOOL_DESCRIPTIONS["update_customer_requirements"].lower()
    assert "immediately" in desc
    assert "partial" in desc
    assert "2025-06-01" not in SYSTEM_PROMPT
    assert "2025-06-01" not in LIVE_SYSTEM_PROMPT
    assert "2025-06-01" not in desc


@pytest.mark.asyncio
async def test_t1_greeting_does_not_persist_requirements(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider([ProviderResponse(content="Hello! How can I help you?")])

    res = await run_agent_loop(dbsession, sid, "Hi", provider=provider)

    assert res.requirements.location is None
    assert res.requirements.property_type is None
    assert res.tool_results == []
    audit_rows = (
        dbsession.query(Message)
        .filter(Message.conversation_id == conv_id, Message.role == "tool")
        .all()
    )
    assert audit_rows == []


@pytest.mark.asyncio
async def test_t2_repro_apartment_in_bangalore_persisted_when_model_omits_tool(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(
                content="Great, what is your preferred configuration and budget for an apartment in Bangalore?"
            )
        ]
    )

    res = await run_agent_loop(
        dbsession,
        sid,
        "I'm looking to buy an apartment in Bangalore.",
        provider=provider,
    )

    assert res.requirements.location == "Bangalore"
    assert res.requirements.property_type == "apartment"

    conv = dbsession.get(Conversation, conv_id)
    assert conv is not None
    assert conv.temp_requirements["location"] == "Bangalore"
    assert conv.temp_requirements["property_type"] == "apartment"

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
    assert audit_rows[0].tool_call_id.startswith("det-req-")
    assert audit_rows[0].tool_arguments.get("deterministic") is True
    assert audit_rows[0].tool_status == "ok"


@pytest.mark.asyncio
async def test_followup_correction_updates_config_and_preserves_prior_fields(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(content="Noted!"),
            ProviderResponse(content="Got it, 2 BHK."),
            ProviderResponse(content="Updated to 3 BHK."),
        ]
    )

    await run_agent_loop(dbsession, sid, "I'm looking to buy an apartment in Bangalore.", provider=provider)
    r2 = await run_agent_loop(dbsession, sid, "I want a 2 BHK under 1.2 crore.", provider=provider)
    assert r2.requirements.configuration == "2 BHK"
    assert r2.requirements.budget_max == Decimal("12000000")

    r3 = await run_agent_loop(dbsession, sid, "Actually, make it 3 BHK ready to move.", provider=provider)
    assert r3.requirements.location == "Bangalore"
    assert r3.requirements.property_type == "apartment"
    assert r3.requirements.configuration == "3 BHK"
    assert r3.requirements.availability == "Ready to Move"
    assert r3.requirements.budget_max == Decimal("12000000")


@pytest.mark.asyncio
async def test_model_tool_call_takes_precedence_and_avoids_duplicate_save(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call_llm_1",
                        function_name="update_customer_requirements",
                        arguments={"location": "Bengaluru", "property_type": "apartment"},
                    )
                ],
            ),
            ProviderResponse(content="Saved your preferences for Bengaluru."),
        ]
    )

    res = await run_agent_loop(
        dbsession,
        sid,
        "I'm looking to buy an apartment in Bangalore.",
        provider=provider,
    )

    assert res.requirements.location == "Bengaluru"
    assert res.requirements.property_type == "apartment"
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
    assert audit_rows[0].tool_call_id == "call_llm_1"


@pytest.mark.asyncio
async def test_noop_repeat_does_not_create_extra_deterministic_audit_row(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, conv_id = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(content="Noted."),
            ProviderResponse(content="Still noted."),
        ]
    )

    await run_agent_loop(dbsession, sid, "I want an apartment in Bangalore.", provider=provider)
    await run_agent_loop(dbsession, sid, "Yes, an apartment in Bangalore.", provider=provider)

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


@pytest.mark.asyncio
async def test_exploratory_and_no_save_turns_do_not_overwrite_saved_requirements(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, _ = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(content="Saved Bangalore."),
            ProviderResponse(content="Just comparing Pune."),
            ProviderResponse(content="Not saving Mumbai."),
        ]
    )

    await run_agent_loop(dbsession, sid, "I want an apartment in Bangalore.", provider=provider)
    r2 = await run_agent_loop(
        dbsession,
        sid,
        "Just for comparison, don't change my saved preferences, show me villas in Pune.",
        provider=provider,
    )
    assert r2.requirements.location == "Bangalore"
    assert r2.requirements.property_type == "apartment"

    r3 = await run_agent_loop(
        dbsession,
        sid,
        "Don't save this: what about 3 BHK villas in Mumbai?",
        provider=provider,
    )
    assert r3.requirements.location == "Bangalore"
    assert r3.requirements.property_type == "apartment"
    assert r3.requirements.configuration is None


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Hi", {}),
        ("My friend is looking for a 3 BHK villa in Pune.", {}),
        ("What is the average price of apartments in Bangalore?", {}),
        ("Show me more options.", {}),
        ("Tell me about property 12", {}),
        ("Compare property 12 and 15", {}),
        (
            "I don't want a villa, I'm looking for an apartment in Whitefield.",
            {"property_type": "apartment", "location": "Whitefield"},
        ),
        (
            "I'm looking for an apartment or villa in Bangalore or Pune.",
            {},
        ),
        (
            "Need a 4+ BHK flat between 50 lakh and 80 lakh in Indiranagar.",
            {
                "property_type": "apartment",
                "configuration": "4+ BHK",
                "location": "Indiranagar",
                "budget_min": Decimal("5000000"),
                "budget_max": Decimal("8000000"),
            },
        ),
        (
            "Looking for a plot above 75 lakh in Pune.",
            {
                "property_type": "plot",
                "location": "Pune",
                "budget_min": Decimal("7500000"),
            },
        ),
        (
            "I'm looking for a 2 BHK apartment in Whitefield, don't search yet.",
            {
                "property_type": "apartment",
                "configuration": "2 BHK",
                "location": "Whitefield",
            },
        ),
    ],
)
def test_deterministic_extractor_guards_and_parsing(text, expected):
    assert _extract_explicit_personal_requirements(text) == expected


@pytest.mark.asyncio
async def test_live_mode_clarification_turn_also_persists_partial_requirements(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "live")
    sid, _ = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(
                content="Sure! Could you share your preferred BHK and budget for an apartment in Bangalore?"
            )
        ]
    )

    res = await run_agent_loop(
        dbsession,
        sid,
        "I'm looking for an apartment in Bangalore, don't search yet.",
        provider=provider,
    )
    assert res.requirements.location == "Bangalore"
    assert res.requirements.property_type == "apartment"


@pytest.mark.asyncio
async def test_conflicting_budget_update_does_not_crash_turn(dbsession, monkeypatch):
    monkeypatch.setattr(config, "PROPERTY_SEARCH_MODE", "demo")
    sid, _ = _new_conv(dbsession)
    provider = _ScriptedLLMProvider(
        [
            ProviderResponse(content="Saved min 90L."),
            ProviderResponse(content="That conflicts with your minimum budget."),
        ]
    )

    r1 = await run_agent_loop(dbsession, sid, "I want a flat in Bangalore above 90 lakh.", provider=provider)
    assert r1.requirements.budget_min == Decimal("9000000")

    r2 = await run_agent_loop(dbsession, sid, "My budget is under 60 lakh.", provider=provider)
    assert r2.requirements.budget_min == Decimal("9000000")
    assert r2.requirements.budget_max is None
