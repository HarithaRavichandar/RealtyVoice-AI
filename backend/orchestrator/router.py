
"""Conversation, message, and agent API routes for RealtyVoice AI."""

import asyncio
import logging
from datetime import datetime
from typing import List, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas.property_search import PropertySearchItem

from .providers.failures import (
    CUSTOMER_MESSAGES as FAILURE_CUSTOMER_MESSAGES,
    HTTP_STATUS as FAILURE_HTTP_STATUS,
    FailureKind,
    classify,
)
from .schemas import (
    AgentRequest,
    AgentResponse,
    ConversationStartRequest,
    ConversationStartResponse,
    LiveListingCard,
    MatchSummary,
    NextAction,
)

from .services.conversation import (
    create_conversation,
    get_conversation_by_session_id,
)

from .services.message import (
    add_message,
    get_conversation_messages as load_conversation_messages,
)

from .services.agent_service import run_agent_loop
from backend.services.inventory.sql_ledger import (
    forget_pending as forget_live_credit_entries,
    restore_after_rollback as restore_live_credits,
)


# --------------------------------------------------
# ROUTER CONFIGURATION
# --------------------------------------------------

router = APIRouter()

logger = logging.getLogger(__name__)


# --------------------------------------------------
# RESPONSE SCHEMAS
# --------------------------------------------------

class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    turn_id: int
    role: str
    content: str
    created_at: datetime


# --------------------------------------------------
# PROPERTY RESULT EXTRACTION
# --------------------------------------------------

def _collect_matched_properties(
    tool_results: list[dict[str, Any]],
) -> list[PropertySearchItem]:
    """Extract valid property records from registered tool results."""

    properties: dict[int, PropertySearchItem] = {}

    for tool_entry in tool_results:
        result = tool_entry.get("result") or {}

        # Live listings are a separate inventory with their own identifiers;
        # they are never reported as demo property records.
        if result.get("inventory") == "live":
            continue

        candidates = []

        if isinstance(result.get("items"), list):
            candidates.extend(result["items"])

        if isinstance(result.get("property"), dict):
            candidates.append(result["property"])

        for candidate in candidates:
            try:
                item = PropertySearchItem.model_validate(candidate)
                properties[item.property_id] = item

            except (ValidationError, TypeError, ValueError):
                # Do not expose malformed tool data in the API response.
                continue

    return list(properties.values())


def _collect_match_summaries(
    tool_results: list[dict[str, Any]],
    property_ids: set[int],
) -> dict[str, MatchSummary]:
    """The "why it matches" notes the search tool produced, per property."""

    summaries: dict[str, MatchSummary] = {}
    for entry in tool_results:
        result = entry.get("result") or {}
        if result.get("inventory") == "live":
            continue
        for candidate in result.get("items") or []:
            if not isinstance(candidate, dict):
                continue
            pid = candidate.get("property_id")
            if pid not in property_ids or not isinstance(candidate.get("match"), dict):
                continue
            try:
                summaries[str(pid)] = MatchSummary.model_validate(candidate["match"])
            except (ValidationError, TypeError, ValueError):
                continue
    return summaries


def _collect_live_listings(
    tool_results: list[dict[str, Any]],
) -> list[LiveListingCard]:
    """Live listings from successful live searches, as source-labelled cards."""

    cards: dict[str, LiveListingCard] = {}
    for entry in tool_results:
        result = entry.get("result") or {}
        if result.get("inventory") != "live" or result.get("error"):
            continue
        for candidate in result.get("items") or []:
            if not isinstance(candidate, dict):
                continue
            data = {
                key: candidate.get(key)
                for key in LiveListingCard.model_fields
                if key not in ("inventory", "source", "fetched_at")
                and candidate.get(key) is not None
            }
            if result.get("multi_provider") and candidate.get("source"):
                data["source"] = str(candidate["source"])
            fetched_at = candidate.get("fetched_at") or result.get("fetched_at")
            if fetched_at:
                data["fetched_at"] = str(fetched_at)
            if candidate.get("listing_id") is not None:
                data["listing_id"] = str(candidate["listing_id"])
            try:
                card = LiveListingCard.model_validate(data)
            except (ValidationError, TypeError, ValueError):
                continue
            cards[card.listing_id or card.url or str(len(cards))] = card
    return list(cards.values())


# --------------------------------------------------
# AGENT RESPONSE CONSTRUCTION
# --------------------------------------------------

def _build_agent_response(
    result: Any,
    reply: str,
) -> AgentResponse:
    """Build the public response from the agent's execution results."""

    tool_results = result.tool_results

    tool_names = {
        entry.get("tool_name")
        for entry in tool_results
    }

    matched_properties = _collect_matched_properties(tool_results)
    live_listings = _collect_live_listings(tool_results)
    match_summaries = _collect_match_summaries(
        tool_results, {item.property_id for item in matched_properties}
    )

    property_ids = [
        item.property_id for item in matched_properties
    ]

    requirements = result.requirements

    if result.iteration_limit_reached:
        intent = "unknown"

        next_action = NextAction(
            action="error",
            message=reply,
        )

    elif "create_callback_request" in tool_names:
        intent = "callback_request"

        callback_succeeded = any(
            entry.get("tool_name") == "create_callback_request"
            and isinstance(entry.get("result"), dict)
            and isinstance(entry["result"].get("callback"), dict)
            for entry in tool_results
        )

        next_action = NextAction(
            action=(
                "await_user"
                if callback_succeeded
                else "ask_clarification"
            ),
            message=reply,
        )

    elif "get_property_details" in tool_names:
        intent = "property_details"

        next_action = NextAction(
            action=(
                "show_properties"
                if matched_properties
                else "ask_clarification"
            ),
            message=reply,
            property_ids=property_ids,
        )

    elif "search_properties" in tool_names or "recommend_properties" in tool_names:
        intent = "property_search"

        next_action = NextAction(
            action=(
                "show_properties"
                if matched_properties
                else "ask_clarification"
            ),
            message=reply,
            property_ids=property_ids,
        )

    elif "search_live_properties" in tool_names:
        # Live results are shown in the reply; there are no demo property
        # ids to attach.
        intent = "property_search"

        live_failed = all(
            entry.get("tool_name") != "search_live_properties"
            or (isinstance(entry.get("result"), dict) and entry["result"].get("error"))
            for entry in tool_results
        )
        next_action = NextAction(
            action="error" if live_failed else "await_user",
            message=reply,
        )

    elif any(
        entry.get("tool_name") not in {
            "update_customer_requirements",
            "register_lead",
            "record_consent",
            # Amenity answers are ordinary replies to the customer, not an
            # error state (a lookup failure is explained by the agent).
            "nearby_amenities",
            None,
        }
        for entry in tool_results
    ):
        intent = "unknown"

        next_action = NextAction(
            action="error",
            message=reply,
        )

    else:
        intent = "general_question"

        next_action = NextAction(
            action=(
                "ask_clarification"
                if "?" in reply
                else "await_user"
            ),
            message=reply,
        )

    return AgentResponse(
        session_id=result.session_id,
        turn_id=result.turn_id,
        reply=reply,
        spoken_reply=result.spoken_reply,
        intent=intent,
        requirements=requirements,
        matched_properties=matched_properties,
        live_listings=live_listings,
        match_summaries=match_summaries,
        next_action=next_action,
    )


# --------------------------------------------------
# CREATE CONVERSATION
# --------------------------------------------------

@router.post(
    "/conversations",
    response_model=ConversationStartResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_conversation(
    request: ConversationStartRequest,
    db: Session = Depends(get_db),
):
    try:
        conv = create_conversation(db, request.channel)

        db.commit()
        db.refresh(conv)

        return ConversationStartResponse(
            session_id=conv.external_session_id,
            channel=conv.channel,
            created_at=conv.created_at,
        )

    except Exception as exc:
        db.rollback()

        logger.exception("Conversation creation failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to create conversation",
        ) from exc


# --------------------------------------------------
# GET CONVERSATION
# --------------------------------------------------

@router.get(
    "/conversations/{session_id}",
    response_model=ConversationStartResponse,
)
def get_conversation(
    session_id: str,
    db: Session = Depends(get_db),
):
    conv = get_conversation_by_session_id(db, session_id)

    if conv is None:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found",
        )

    return ConversationStartResponse(
        session_id=conv.external_session_id,
        channel=conv.channel,
        created_at=conv.created_at,
    )


# --------------------------------------------------
# GET CONVERSATION MESSAGES
# --------------------------------------------------

@router.get(
    "/conversations/{session_id}/messages",
    response_model=List[MessageResponse],
)
def list_conversation_messages(
    session_id: str,
    db: Session = Depends(get_db),
):
    conv = get_conversation_by_session_id(db, session_id)

    if conv is None:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found",
        )

    messages = load_conversation_messages(
        db,
        conv.conversation_id,
    )

    return [
        MessageResponse(
            turn_id=m.turn_id,
            role=m.role,
            content=m.content,
            created_at=m.created_at,
        )
        for m in messages
    ]


# --------------------------------------------------
# AGENT TURN
# --------------------------------------------------

@router.post(
    "/agent/turn",
    response_model=AgentResponse,
    status_code=status.HTTP_200_OK,
)
async def agent_turn(
    request: AgentRequest,
    db: Session = Depends(get_db),
):
    """Process one customer message and persist the final assistant reply."""

    # Verify the session before invoking the agent.
    conversation = get_conversation_by_session_id(
        db,
        request.session_id,
    )

    if conversation is None:
        db.rollback()

        raise HTTPException(
            status_code=404,
            detail="Conversation not found",
        )

    try:
        result = await run_agent_loop(
            session=db,
            session_id=request.session_id,
            incoming_message=request.message,
        )

        # Persist the final assistant response in the same transaction
        # as the customer message and tool audit records.
        add_message(
            session=db,
            conversation_id=result.conversation_id,
            turn_id=result.turn_id,
            content=result.reply,
            role="assistant",
        )

        response = _build_agent_response(
            result=result,
            reply=result.reply,
        )

        db.commit()
        forget_live_credit_entries(db)

        return response

    except asyncio.CancelledError:
        db.rollback()
        restore_live_credits(db)
        raise

    except ValueError as exc:
        db.rollback()
        restore_live_credits(db)

        if "conversation not found" in str(exc).lower():
            raise HTTPException(
                status_code=404,
                detail="Conversation not found",
            ) from exc

        raise HTTPException(
            status_code=400,
            detail="Unable to process the supplied request",
        ) from exc

    except Exception as exc:
        # Log the complete exception and traceback.
        logger.exception("Agent turn failed: %s", exc)

        db.rollback()
        # Credits already spent on a live search stay on the record even
        # though the rest of this turn was discarded.
        restore_live_credits(db)

        kind = classify(exc)
        if kind in FAILURE_HTTP_STATUS:
            # A known provider failure: say what kind it is, never the
            # provider's own message.
            headers = {"X-Failure-Kind": kind.value}
            retry_after = getattr(exc, "retry_after", None)
            if kind is FailureKind.RATE_LIMITED and retry_after:
                headers["Retry-After"] = str(retry_after)
            raise HTTPException(
                status_code=FAILURE_HTTP_STATUS[kind],
                detail=FAILURE_CUSTOMER_MESSAGES[kind],
                headers=headers,
            ) from exc

        raise HTTPException(
            status_code=502,
            detail="The agent service is temporarily unavailable",
        ) from exc


# --------------------------------------------------
# MODULE EXPORTS
# --------------------------------------------------

__all__ = [
    "router",
    "MessageResponse",
    "start_conversation",
    "get_conversation",
    "list_conversation_messages",
    "agent_turn",
]
