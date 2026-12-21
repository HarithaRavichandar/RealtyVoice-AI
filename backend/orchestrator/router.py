
"""Conversation, message, and agent API routes for RealtyVoice AI."""

import asyncio
import logging
import weakref
from datetime import datetime
from collections import OrderedDict
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas.property_search import PropertySearchItem
from .services.location_response import build_structured_nearby_payload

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
    ConversationStateResponse,
    CustomerActionRequest,
    CustomerActionResponse,
    CustomerRequirements,
    LiveListingCard,
    MatchSummary,
    NextAction,
    ProviderCoverageSummary,
    SearchOutcomeInfo,
)
from backend.services.conversion_state import (
    build_customer_conversion_state,
    execute_customer_action,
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
    nearby_amenities: Optional[Dict[str, Any]] = None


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
    """Live listings from the latest successful live search, as source-labelled cards."""

    latest_live: Optional[dict[str, Any]] = None
    for entry in reversed(tool_results):
        result = entry.get("result") or {}
        if result.get("inventory") == "live" and not result.get("error"):
            latest_live = result
            break
    if latest_live is None:
        return []

    ev_list = latest_live.get("_evidence") if isinstance(latest_live.get("_evidence"), list) else []
    cards: dict[tuple[str, str, str], LiveListingCard] = {}
    for idx, candidate in enumerate((latest_live.get("items") or [])[:5]):
        if not isinstance(candidate, dict):
            continue
        ev = ev_list[idx] if idx < len(ev_list) and isinstance(ev_list[idx], dict) else {}
        data = {
            key: candidate.get(key)
            for key in LiveListingCard.model_fields
            if key not in ("inventory", "source", "fetched_at")
            and candidate.get(key) is not None
        }
        if latest_live.get("multi_provider") and candidate.get("source"):
            data["source"] = str(candidate["source"])
        if ev.get("source"):
            data["canonical_source"] = str(ev["source"])
        elif candidate.get("source"):
            data["canonical_source"] = str(candidate["source"])
        if ev.get("kind") and "listing_kind" not in data:
            data["listing_kind"] = str(ev["kind"])
        for extra_key in ("currency", "purpose", "price_max", "carpet_area", "carpet_area_unit", "builtup_area", "builtup_area_unit", "super_builtup_area", "super_builtup_area_unit"):
            if extra_key not in data and ev.get(extra_key) is not None:
                data[extra_key] = ev[extra_key]
        if "cached" not in data:
            if ev.get("cached") is not None:
                data["cached"] = bool(ev.get("cached"))
            elif latest_live.get("served_from_our_cache") is not None:
                data["cached"] = bool(latest_live.get("served_from_our_cache"))
        fetched_at = candidate.get("fetched_at") or latest_live.get("fetched_at")
        if fetched_at:
            data["fetched_at"] = str(fetched_at)
        if candidate.get("listing_id") is not None:
            data["listing_id"] = str(candidate["listing_id"])
        try:
            card = LiveListingCard.model_validate(data)
        except (ValidationError, TypeError, ValueError):
            continue
        dedup_key = (
            str(card.source or ""),
            str(card.listing_kind or ""),
            str(card.listing_id or card.url or len(cards)),
        )
        cards[dedup_key] = card
    return list(cards.values())


# --------------------------------------------------
# AGENT RESPONSE CONSTRUCTION
# --------------------------------------------------

def _extract_provider_coverage(
    res: dict[str, Any],
    displayed_count: int,
) -> Optional[ProviderCoverageSummary]:
    """Build a safe public ProviderCoverageSummary from a live search tool result."""
    if not isinstance(res, dict) or res.get("inventory") != "live":
        return None
    cov = res.get("coverage") if isinstance(res.get("coverage"), dict) else {}
    cred = res.get("credits") if isinstance(res.get("credits"), dict) else {}
    if not cov and not cred and not res.get("providers"):
        return None
    return ProviderCoverageSummary(
        eligible=[str(x) for x in (cov.get("eligible") or [])],
        selected=[str(x) for x in (cov.get("selected") or [])],
        searched=[str(x) for x in (cov.get("searched") or [])],
        cache_served=[str(x) for x in (cov.get("cache_served") or [])],
        skipped_budget=[str(x) for x in (cov.get("skipped_budget") or [])],
        skipped_exhausted=[str(x) for x in (cov.get("skipped_exhausted") or [])],
        failed=[str(x) for x in (cov.get("failed") or [])],
        no_results=[str(x) for x in (cov.get("no_results") or [])],
        returned_results=[str(x) for x in (cov.get("returned_results") or [])],
        displayed_count=displayed_count,
        total_retained=res.get("total") if isinstance(res.get("total"), int) else None,
        credits_used_this_search=int(cred.get("used_this_search") or 0),
        credits_confirmed_this_search=int(cred.get("confirmed_by_provider_this_search") or 0),
        credits_unconfirmed_this_search=int(cred.get("counted_without_confirmation_this_search") or 0),
        credits_used_in_conversation=cred.get("used_in_conversation") if isinstance(cred.get("used_in_conversation"), int) else None,
        credits_limit_per_conversation=cred.get("limit_per_conversation") if isinstance(cred.get("limit_per_conversation"), int) else None,
        credits_remaining=cred.get("remaining") if isinstance(cred.get("remaining"), int) else None,
        served_from_cache=bool(res.get("served_from_our_cache")),
        partial=bool(res.get("partial")),
    )


def _collect_provider_coverage(
    tool_results: list[dict[str, Any]],
    displayed_count: int,
) -> Optional[ProviderCoverageSummary]:
    for entry in reversed(tool_results):
        res = entry.get("result") or {}
        if (
            entry.get("tool_name") == "search_live_properties"
            and isinstance(res, dict)
            and res.get("error") != "search_not_requested"
        ):
            return _extract_provider_coverage(res, displayed_count)
    return None


def _extract_exploratory_flag(
    result: Any,
    arguments: Any = None,
) -> bool:
    """Resolve exploratory status with authoritative precedence.

    Precedence:
    1. result["pagination"]["exploratory"] (authoritative backend execution metadata)
    2. result["exploratory"] (top-level result fallback)
    3. arguments["exploratory"] (tool-call argument fallback, e.g. failed searches)
    4. False default
    """
    if isinstance(result, dict):
        pagination = result.get("pagination")
        if isinstance(pagination, dict) and isinstance(pagination.get("exploratory"), bool):
            return pagination["exploratory"]
        if isinstance(result.get("exploratory"), bool):
            return result["exploratory"]
    if isinstance(arguments, dict) and isinstance(arguments.get("exploratory"), bool):
        return arguments["exploratory"]
    return False


def _demo_has_more(result: dict[str, Any]) -> Optional[bool]:
    if isinstance(result.get("has_more"), bool):
        return result["has_more"]
    pagination = result.get("pagination")
    if isinstance(pagination, dict) and isinstance(pagination.get("has_more"), bool):
        return pagination["has_more"]
    if isinstance(result.get("total"), int):
        offset = result.get("offset")
        if not isinstance(offset, int) and isinstance(pagination, dict) and isinstance(pagination.get("offset"), int):
            offset = pagination["offset"]
        return (int(offset or 0) + len(result.get("items") or [])) < int(result["total"])
    return None


def _build_search_outcome(
    tool_results: list[dict[str, Any]],
    matched_properties: list[PropertySearchItem],
    live_listings: list[LiveListingCard],
    turn_id: Optional[int],
) -> SearchOutcomeInfo:
    """Summarize whether a search tool ran this turn and its outcome."""
    live_entries = [
        e for e in tool_results
        if e.get("tool_name") == "search_live_properties"
        and isinstance(e.get("result"), dict)
        and e["result"].get("error") != "search_not_requested"
    ]
    if live_entries:
        last_entry = live_entries[-1]
        last_res = last_entry["result"]
        more_avail = last_res.get("more_pages_available") if isinstance(last_res.get("more_pages_available"), bool) else None
        from_cache = bool(last_res.get("served_from_our_cache"))
        exploratory = _extract_exploratory_flag(last_res, last_entry.get("arguments"))
        if live_listings:
            return SearchOutcomeInfo(
                status="ok",
                inventory="live",
                turn_id=turn_id,
                is_previous=False,
                referenceable=True,
                more_available=more_avail,
                from_cache=from_cache,
                exploratory=exploratory,
            )
        if last_res.get("error"):
            return SearchOutcomeInfo(
                status="failed",
                inventory="live",
                turn_id=turn_id,
                is_previous=True,
                referenceable=True,
                more_available=more_avail,
                from_cache=from_cache,
                exploratory=exploratory,
                message=str(last_res.get("message") or "Live search did not succeed."),
            )
        return SearchOutcomeInfo(
            status="empty",
            inventory="live",
            turn_id=turn_id,
            is_previous=False,
            referenceable=False,
            more_available=more_avail,
            from_cache=from_cache,
            exploratory=exploratory,
            message="No live listings matched your search.",
        )

    demo_entries = [
        e for e in tool_results
        if e.get("tool_name") in ("search_properties", "recommend_properties")
        and isinstance(e.get("result"), dict)
    ]
    if demo_entries:
        last_entry = demo_entries[-1]
        last_res = last_entry["result"]
        demo_more = _demo_has_more(last_res)
        exploratory = _extract_exploratory_flag(last_res, last_entry.get("arguments"))
        if matched_properties:
            return SearchOutcomeInfo(
                status="ok",
                inventory="demo",
                turn_id=turn_id,
                is_previous=False,
                referenceable=True,
                more_available=demo_more,
                exploratory=exploratory,
            )
        if last_res.get("error"):
            return SearchOutcomeInfo(
                status="failed",
                inventory="demo",
                turn_id=turn_id,
                is_previous=True,
                referenceable=True,
                more_available=demo_more,
                exploratory=exploratory,
                message=str(last_res.get("message") or "Property search did not succeed."),
            )
        return SearchOutcomeInfo(
            status="empty",
            inventory="demo",
            turn_id=turn_id,
            is_previous=False,
            referenceable=False,
            more_available=False,
            exploratory=exploratory,
            message="No properties matched your search.",
        )

    return SearchOutcomeInfo(status="no_search")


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
    search_outcome = _build_search_outcome(
        tool_results, matched_properties, live_listings, result.turn_id
    )
    provider_coverage = _collect_provider_coverage(tool_results, len(live_listings))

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
        search_outcome=search_outcome,
        provider_coverage=provider_coverage,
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


@router.get(
    "/conversations/{session_id}/state",
    response_model=ConversationStateResponse,
)
def get_conversation_state(
    session_id: str,
    db: Session = Depends(get_db),
):
    """Read-only restoration of saved requirements and latest displayed batch."""
    from ..models import Message as MessageModel

    conv = get_conversation_by_session_id(db, session_id)
    if conv is None:
        raise HTTPException(
            status_code=404,
            detail="Conversation not found",
        )

    raw_reqs = conv.temp_requirements or {}
    clean_reqs = {
        k: v for k, v in raw_reqs.items() if not str(k).startswith("_")
    } if isinstance(raw_reqs, dict) else {}
    requirements = CustomerRequirements.model_validate(clean_reqs)
    tool_rows = (
        db.query(MessageModel)
        .filter(
            MessageModel.conversation_id == conv.conversation_id,
            MessageModel.role == "tool",
            MessageModel.tool_name.in_(
                ("search_live_properties", "search_properties", "recommend_properties")
            ),
        )
        .order_by(MessageModel.turn_id.desc(), MessageModel.message_id.desc())
        .all()
    )

    latest_outcome = SearchOutcomeInfo(status="no_search")
    matched_properties: list[PropertySearchItem] = []
    live_listings: list[LiveListingCard] = []
    match_summaries: dict[str, MatchSummary] = {}
    provider_coverage: Optional[ProviderCoverageSummary] = None

    # Identify newest meaningful search outcome and newest non-empty batch.
    newest_search_determined = False
    for row in tool_rows:
        res = row.tool_result
        if not isinstance(res, dict):
            continue
        if row.tool_name == "search_live_properties" and res.get("error") == "search_not_requested":
            continue

        entry = [{"tool_name": row.tool_name, "result": res}]
        is_live = row.tool_name == "search_live_properties"

        if not newest_search_determined:
            newest_search_determined = True
            if is_live:
                more_avail = res.get("more_pages_available") if isinstance(res.get("more_pages_available"), bool) else None
            else:
                more_avail = _demo_has_more(res)
            from_cache = bool(res.get("served_from_our_cache")) if is_live else False
            exploratory = _extract_exploratory_flag(res, row.tool_arguments)
            if res.get("error"):
                latest_outcome = SearchOutcomeInfo(
                    status="failed",
                    inventory="live" if is_live else "demo",
                    turn_id=row.turn_id,
                    is_previous=True,
                    referenceable=True,
                    more_available=more_avail,
                    from_cache=from_cache,
                    exploratory=exploratory,
                    message=str(res.get("message") or "The latest search did not succeed."),
                )
                continue
            if is_live:
                live_listings = _collect_live_listings(entry)
                provider_coverage = _extract_provider_coverage(res, len(live_listings))
                if live_listings:
                    latest_outcome = SearchOutcomeInfo(
                        status="ok",
                        inventory="live",
                        turn_id=row.turn_id,
                        is_previous=False,
                        referenceable=True,
                        more_available=more_avail,
                        from_cache=from_cache,
                        exploratory=exploratory,
                    )
                    break
                latest_outcome = SearchOutcomeInfo(
                    status="empty",
                    inventory="live",
                    turn_id=row.turn_id,
                    is_previous=False,
                    referenceable=False,
                    more_available=more_avail,
                    from_cache=from_cache,
                    exploratory=exploratory,
                    message="No live listings matched your search.",
                )
                break
            else:
                matched_properties = _collect_matched_properties(entry)
                if matched_properties:
                    match_summaries = _collect_match_summaries(
                        entry, {p.property_id for p in matched_properties}
                    )
                    latest_outcome = SearchOutcomeInfo(
                        status="ok",
                        inventory="demo",
                        turn_id=row.turn_id,
                        is_previous=False,
                        referenceable=True,
                        more_available=more_avail,
                        exploratory=exploratory,
                    )
                    break
                latest_outcome = SearchOutcomeInfo(
                    status="empty",
                    inventory="demo",
                    turn_id=row.turn_id,
                    is_previous=False,
                    referenceable=False,
                    more_available=False,
                    exploratory=exploratory,
                    message="No properties matched your search.",
                )
                break

        # Latest search failed: fall back to newest prior successful batch.
        if latest_outcome.status == "failed" and not res.get("error"):
            if is_live:
                live_listings = _collect_live_listings(entry)
                if live_listings:
                    provider_coverage = _extract_provider_coverage(res, len(live_listings))
                    break
            else:
                matched_properties = _collect_matched_properties(entry)
                if matched_properties:
                    match_summaries = _collect_match_summaries(
                        entry, {p.property_id for p in matched_properties}
                    )
                    break

    return ConversationStateResponse(
        session_id=conv.external_session_id,
        channel=conv.channel,
        created_at=conv.created_at,
        requirements=requirements,
        matched_properties=matched_properties,
        live_listings=live_listings,
        match_summaries=match_summaries,
        search_outcome=latest_outcome,
        provider_coverage=provider_coverage,
        conversion_state=build_customer_conversion_state(db, conv),
    )


@router.post(
    "/conversations/{session_id}/actions",
    response_model=CustomerActionResponse,
    status_code=status.HTTP_200_OK,
)
async def perform_customer_action(
    session_id: str,
    request: CustomerActionRequest,
    db: Session = Depends(get_db),
):
    """Execute one allowlisted, session-scoped customer conversion action atomically."""
    conv = get_conversation_by_session_id(db, session_id)
    if conv is None:
        db.rollback()
        raise HTTPException(status_code=404, detail="Conversation not found")

    async with _session_lock(session_id):
        try:
            conv_locked = get_conversation_by_session_id(db, session_id)
            if conv_locked is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
            resp = execute_customer_action(db, conv_locked, request)
            db.commit()
            return resp
        except HTTPException:
            db.rollback()
            raise
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            db.rollback()
            logger.exception("Customer action failed: %s", exc)
            raise HTTPException(status_code=500, detail="Unable to complete customer action") from exc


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

    from ..models import Message as MessageModel
    tool_rows = (
        db.query(MessageModel.turn_id, MessageModel.tool_result)
        .filter(
            MessageModel.conversation_id == conv.conversation_id,
            MessageModel.role == "tool",
            MessageModel.tool_name == "nearby_amenities",
        )
        .order_by(MessageModel.message_id.asc())
        .all()
    )
    nearby_by_turn: dict[int, Dict[str, Any]] = {}
    for tid, tres in tool_rows:
        if isinstance(tres, dict):
            payload = build_structured_nearby_payload(tres)
            if payload is not None:
                nearby_by_turn[tid] = payload

    return [
        MessageResponse(
            turn_id=m.turn_id,
            role=m.role,
            content=m.content,
            created_at=m.created_at,
            nearby_amenities=nearby_by_turn.get(m.turn_id) if m.role == "assistant" else None,
        )
        for m in messages
    ]


# --------------------------------------------------
# AGENT TURN
# --------------------------------------------------

_LOOP_SESSION_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def _session_lock(session_id: str) -> asyncio.Lock:
    """Per-session lock bound to the active event loop to serialize same-session turns."""
    loop = asyncio.get_running_loop()
    locks = _LOOP_SESSION_LOCKS.setdefault(loop, {})
    lock = locks.get(session_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[session_id] = lock
    return lock


_TURN_IDEMPOTENCY_CACHE: OrderedDict[tuple[str, str], AgentResponse] = OrderedDict()
_TURN_IDEMPOTENCY_MAX = 256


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

    req_id = (request.client_request_id or "").strip()
    cache_key = (request.session_id, req_id) if req_id else None

    async with _session_lock(request.session_id):
        if cache_key and cache_key in _TURN_IDEMPOTENCY_CACHE:
            _TURN_IDEMPOTENCY_CACHE.move_to_end(cache_key)
            return _TURN_IDEMPOTENCY_CACHE[cache_key]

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
            response.conversion_state = build_customer_conversion_state(db, conversation)

            db.commit()
            forget_live_credit_entries(db)

            if cache_key:
                _TURN_IDEMPOTENCY_CACHE[cache_key] = response
                _TURN_IDEMPOTENCY_CACHE.move_to_end(cache_key)
                while len(_TURN_IDEMPOTENCY_CACHE) > _TURN_IDEMPOTENCY_MAX:
                    _TURN_IDEMPOTENCY_CACHE.popitem(last=False)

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
