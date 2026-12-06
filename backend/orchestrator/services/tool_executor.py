# -*- coding: utf-8 -*-
"""
Tool Executor – Phase 5C Increment 3D + Phase 2 (Lead & Consent)

Implements execution for:
* search_properties
* get_property_details
* update_customer_requirements
* create_callback_request
* register_lead
* record_consent
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any, Dict, Mapping, Optional

from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..schemas import CustomerRequirements
from ..tools.schemas import (
    SearchPropertiesRequest,
    SearchLivePropertiesRequest,
    GetPropertyDetailsRequest,
    UpdateCustomerRequirementsRequest,
    CreateCallbackRequest,
    RegisterLeadRequest,
    RecordConsentRequest,
    NearbyAmenitiesRequest,
    RecommendPropertiesRequest,
)

logger = logging.getLogger(__name__)

from .conversation import update_temp_requirements

from ...models import (
    Conversation,
    Lead,
    ConsentRecord,
    CallbackRequest,
)

from backend.services.property_search import PropertySearchService
from backend.services.location_normalizer import suggest_locations
from backend.services.match_summary import build_match_summary
from ..providers.failures import CUSTOMER_MESSAGES, FailureKind, classify
from backend.services.callbacks import cancel_open_callbacks, create_or_reschedule
from backend.services.lead_matching import match_properties, save_matches
from backend.services.lead_qualification import refresh_lead_qualification
from backend.schemas.property_search import (
    PropertySearchItem,
    PropertyDetailResponse,
)


# Search argument -> stored CustomerRequirements field.
_SAVED_REQUIREMENT_FIELDS = {
    "min_budget": "budget_min",
    "max_budget": "budget_max",
    "location": "location",
    "property_type": "property_type",
    "configuration": "configuration",
    "possession_before": "possession_before",
    "availability": "availability",
}


def _apply_saved_requirements(
    session: Session,
    conversation_id: Optional[int],
    request: SearchPropertiesRequest,
) -> tuple[SearchPropertiesRequest, Dict[str, Any]]:
    """Fill search criteria the caller left out from saved requirements.

    Saved requirements are only fallbacks: any field the caller supplied
    explicitly (even as null) is kept as-is, so a new preference such as
    3 BHK always overrides a saved 2 BHK. Each saved value is validated
    together with the request; a value that is unusable (invalid, or in
    conflict with an explicit budget) is skipped instead of failing the
    search. Returns the final request and the ``applied_defaults`` mapping
    of search argument -> value that came from saved requirements.
    """
    if conversation_id is None:
        return request, {}

    conversation = session.get(Conversation, conversation_id)
    saved = conversation.temp_requirements if conversation else None
    if not isinstance(saved, dict) or not saved:
        return request, {}

    merged = request.model_dump(exclude_unset=True)
    applied: Dict[str, Any] = {}

    for search_field, saved_field in _SAVED_REQUIREMENT_FIELDS.items():
        if search_field in request.model_fields_set:
            continue
        value = saved.get(saved_field)
        if value is None or value == "":
            continue
        try:
            SearchPropertiesRequest.model_validate(
                {**merged, search_field: value}
            )
        except (ValidationError, ArithmeticError):
            # ArithmeticError covers decimal.InvalidOperation raised by the
            # budget converter for non-numeric saved values.
            logger.warning(
                "Ignoring unusable saved requirement %s for conversation %s",
                saved_field,
                conversation_id,
            )
            continue
        merged[search_field] = value
        applied[search_field] = value

    if not applied:
        return request, {}

    final = SearchPropertiesRequest.model_validate(merged)
    return final, final.model_dump(mode="json", include=set(applied))


def _apply_saved_to_live_request(
    session: Session,
    conversation_id: Optional[int],
    request: SearchLivePropertiesRequest,
) -> tuple[SearchLivePropertiesRequest, Dict[str, Any]]:
    """Fill live-search criteria the caller left out from saved requirements.

    Same rules as the demo search (explicit values always win; unusable saved
    values are skipped). Availability is not a live criterion, so it is never
    carried over.
    """
    as_search = SearchPropertiesRequest.model_validate(
        request.model_dump(exclude_unset=True, exclude={"page"})
    )
    final, applied = _apply_saved_requirements(session, conversation_id, as_search)
    applied.pop("availability", None)
    if not applied:
        return request, {}
    merged = final.model_dump(exclude_none=True, exclude={"availability"})
    merged["page"] = request.page
    return SearchLivePropertiesRequest.model_validate(merged), applied


def _location_suggestions(
    service: PropertySearchService, location: str
) -> list[dict[str, str]]:
    """Suggest alternatives when a location search found nothing.

    Built only from locations that exist in the database: similarly spelt
    names (confirm with the customer) and city-level labels that contain the
    area named (a parent city, which does not prove locality-level inventory).
    """
    return suggest_locations(location, service.distinct_locations())


def _link_current_matches(
    session: Session, conversation: Conversation, lead_id: int
) -> None:
    """Store the best current matches for a newly registered lead.

    Recommendations made before the customer shared contact details would
    otherwise never be linked to their lead. Best effort: it must not block
    registration.
    """
    try:
        saved = CustomerRequirements.model_validate(
            conversation.temp_requirements or {}
        ).model_dump(mode="python")
        if any(
            saved.get(f) is not None
            for f in ("location", "budget_min", "budget_max", "property_type",
                      "configuration", "possession_before", "availability")
        ):
            save_matches(session, lead_id, match_properties(session, saved, limit=5))
    except Exception:  # noqa: BLE001
        logger.exception("Could not store property matches for new lead")


def execute_tool(
    session: Session,
    tool_name: str,
    payload: Dict[str, Any],
    conversation_id: Optional[int] = None,
) -> Dict[str, Any]:
    """Execute a tool using the caller-provided SQLAlchemy session."""

    # ---------------------------------------------------------------
    # Resolve the appropriate request schema
    # ---------------------------------------------------------------
    if tool_name == "search_properties":
        Schema = SearchPropertiesRequest
    elif tool_name == "search_live_properties":
        Schema = SearchLivePropertiesRequest
    elif tool_name == "get_property_details":
        Schema = GetPropertyDetailsRequest
    elif tool_name == "update_customer_requirements":
        Schema = UpdateCustomerRequirementsRequest
    elif tool_name == "create_callback_request":
        Schema = CreateCallbackRequest
    elif tool_name == "register_lead":
        Schema = RegisterLeadRequest
    elif tool_name == "record_consent":
        Schema = RecordConsentRequest
    elif tool_name == "nearby_amenities":
        Schema = NearbyAmenitiesRequest
    elif tool_name == "recommend_properties":
        Schema = RecommendPropertiesRequest
    else:
        return {"error": "unknown_tool", "tool": tool_name}

    # ---------------------------------------------------------------
    # Validate the payload
    # ---------------------------------------------------------------
    try:
        request = Schema.model_validate(payload)
    except ValidationError as exc:
        return {
            "error": "validation",
            "tool": tool_name,
            "details": exc.errors(include_context=False),
        }

    # ---------------------------------------------------------------
    # Update customer requirements
    # ---------------------------------------------------------------
    if tool_name == "update_customer_requirements":
        if conversation_id is None:
            return {"error": "missing_conversation_id", "tool": tool_name}
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return {
                "error": "conversation_not_found",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        updated_requirements = dict(conversation.temp_requirements or {})
        supplied_fields = request.model_dump(exclude_unset=True)
        updated_requirements.update(supplied_fields)

        # Each update is valid on its own, but the merged result may not be
        # (for example a new maximum below a saved minimum). Storing it would
        # leave the conversation unreadable, so reject it and say why.
        try:
            CustomerRequirements.model_validate(updated_requirements)
        except ValidationError as exc:
            saved = conversation.temp_requirements or {}
            return {
                "error": "requirements_conflict",
                "tool": tool_name,
                "message": (
                    "This update would leave the saved requirements "
                    "inconsistent, so nothing was saved."
                ),
                # Only JSON-safe fields: the raw error input holds Decimal
                # values that cannot be written to the audit table.
                "details": [
                    {"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]}
                    for e in exc.errors()
                ],
                "saved_budget_min": saved.get("budget_min"),
                "saved_budget_max": saved.get("budget_max"),
            }
        try:
            update_temp_requirements(
                session=session,
                conversation_id=conversation_id,
                requirements=updated_requirements,
            )
        except ValueError:
            return {
                "error": "conversation_not_found",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        response = {"tool": tool_name, "requirements": conversation.temp_requirements}
        qualification = refresh_lead_qualification(session, conversation)
        if qualification is not None:
            response["lead_qualification"] = qualification
        return response

    # ---------------------------------------------------------------
    # Create callback request
    # ---------------------------------------------------------------
    if tool_name == "create_callback_request":
        if conversation_id is None:
            return {"error": "missing_conversation_id", "tool": tool_name}
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return {
                "error": "conversation_not_found",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        if conversation.lead_id is None:
            return {
                "error": "lead_required",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        lead = session.get(Lead, conversation.lead_id)
        if lead is None:
            return {
                "error": "lead_not_found",
                "tool": tool_name,
                "lead_id": conversation.lead_id,
            }
        latest_consent = (
            session.query(ConsentRecord)
            .filter(
                ConsentRecord.conversation_id == conversation_id,
                ConsentRecord.lead_id == lead.lead_id,
                ConsentRecord.consent_type == "callback_contact",
            )
            .order_by(
                ConsentRecord.recorded_at.desc(),
                ConsentRecord.consent_id.desc(),
            )
            .first()
        )
        if latest_consent is None or not latest_consent.granted:
            return {
                "error": "callback_consent_required",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        callback, outcome = create_or_reschedule(
            session,
            lead_id=lead.lead_id,
            conversation_id=conversation_id,
            preferred_contact=request.preferred_contact,
            preferred_date=request.preferred_date,
            preferred_time=request.preferred_time,
            reason=request.reason,
        )
        refresh_lead_qualification(session, conversation)
        return {
            "tool": tool_name,
            "outcome": outcome,
            "callback": {
                "callback_id": callback.callback_id,
                "lead_id": callback.lead_id,
                "conversation_id": callback.conversation_id,
                "preferred_contact": callback.preferred_contact,
                "preferred_date": callback.preferred_date,
                "preferred_time": callback.preferred_time,
                "reason": callback.reason,
                "status": callback.status,
            },
        }

    # ---------------------------------------------------------------
    # Register lead
    # ---------------------------------------------------------------
    if tool_name == "register_lead":
        if conversation_id is None:
            return {"error": "missing_conversation_id", "tool": tool_name}
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return {
                "error": "conversation_not_found",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        if conversation.lead_id is not None:
            lead = session.get(Lead, conversation.lead_id)
            if lead is not None:
                if request.customer_name is not None:
                    lead.customer_name = request.customer_name
                if request.phone is not None:
                    lead.phone = request.phone
                if request.email is not None:
                    lead.email = request.email
                session.flush()
                refresh_lead_qualification(session, conversation)
                return {
                    "tool": tool_name,
                    "lead": {
                        "lead_id": lead.lead_id,
                        "customer_name": lead.customer_name,
                        "phone": lead.phone,
                        "email": lead.email,
                        "pipeline_status": lead.pipeline_status,
                    },
                    "updated": True,
                }
        temp_req = conversation.temp_requirements or {}
        lead = Lead(
            customer_name=request.customer_name,
            phone=request.phone,
            email=request.email,
            budget_min=temp_req.get("budget_min"),
            budget_max=temp_req.get("budget_max"),
            preferred_location=temp_req.get("location"),
            property_type=temp_req.get("property_type"),
            configuration=temp_req.get("configuration"),
            possession_preference=temp_req.get("possession_before"),
            purchase_timeline=temp_req.get("purchase_timeline"),
            visit_readiness=temp_req.get("visit_readiness"),
            contact_preference=temp_req.get("contact_preference"),
            qualification_status="Unqualified",
            pipeline_status="New",
        )
        session.add(lead)
        session.flush()
        conversation.lead_id = lead.lead_id
        session.flush()
        _link_current_matches(session, conversation, lead.lead_id)
        refresh_lead_qualification(session, conversation)
        return {
            "tool": tool_name,
            "lead": {
                "lead_id": lead.lead_id,
                "customer_name": lead.customer_name,
                "phone": lead.phone,
                "email": lead.email,
                "pipeline_status": lead.pipeline_status,
            },
            "updated": False,
        }

    # ---------------------------------------------------------------
    # Record consent
    # ---------------------------------------------------------------
    if tool_name == "record_consent":
        if conversation_id is None:
            return {"error": "missing_conversation_id", "tool": tool_name}
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return {
                "error": "conversation_not_found",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        if conversation.lead_id is None:
            return {
                "error": "lead_required",
                "tool": tool_name,
                "message": "Register the customer as a lead before recording consent.",
                "conversation_id": conversation_id,
            }
        lead = session.get(Lead, conversation.lead_id)
        if lead is None:
            return {"error": "lead_not_found", "tool": tool_name, "lead_id": conversation.lead_id}
        consent = ConsentRecord(
            lead_id=lead.lead_id,
            conversation_id=conversation_id,
            consent_type=request.consent_type,
            granted=request.granted,
            source="web",
            policy_version="1.0",
        )
        session.add(consent)
        session.flush()
        response = {
            "tool": tool_name,
            "consent": {
                "consent_id": consent.consent_id,
                "lead_id": consent.lead_id,
                "consent_type": consent.consent_type,
                "granted": consent.granted,
            },
        }
        if not request.granted:
            # Revocation takes effect immediately.
            if request.consent_type == "callback_contact":
                response["cancelled_callback_ids"] = cancel_open_callbacks(
                    session, lead.lead_id
                )
            elif request.consent_type == "contact_storage":
                response["contact_storage_revoked"] = True
        refresh_lead_qualification(session, conversation)
        return response

    # ---------------------------------------------------------------
    # Recommend properties (rank against all saved requirements)
    # ---------------------------------------------------------------
    if tool_name == "recommend_properties":
        if conversation_id is None:
            return {"error": "missing_conversation_id", "tool": tool_name}
        conversation = session.get(Conversation, conversation_id)
        if conversation is None:
            return {
                "error": "conversation_not_found",
                "tool": tool_name,
                "conversation_id": conversation_id,
            }
        try:
            saved = CustomerRequirements.model_validate(
                conversation.temp_requirements or {}
            ).model_dump(mode="python")
        except ValidationError:
            return {"error": "requirements_invalid", "tool": tool_name}
        criteria_fields = (
            "location", "budget_min", "budget_max", "property_type",
            "configuration", "possession_before", "availability",
        )
        if not any(saved.get(f) is not None for f in criteria_fields):
            return {"error": "no_requirements", "tool": tool_name}
        results = match_properties(session, saved, limit=request.limit)
        if conversation.lead_id is not None:
            save_matches(session, conversation.lead_id, results)
        items = []
        for r in results:
            item = PropertySearchItem.model_validate(r.prop).model_dump(mode="json")
            item["match_score"] = r.score
            item["criteria"] = [c.as_dict() for c in r.criteria]
            items.append(item)
        return {
            "tool": tool_name,
            "total": len(items),
            "items": items,
            "requirements_used": {
                f: (str(saved[f]) if saved.get(f) is not None else None)
                for f in criteria_fields
                if saved.get(f) is not None
            },
        }

    # ---------------------------------------------------------------
    # Live property search (async - returns a deferred marker)
    # ---------------------------------------------------------------
    if tool_name == "search_live_properties":
        if conversation_id is None:
            return {"error": "missing_conversation_id", "tool": tool_name}
        request, applied_defaults = _apply_saved_to_live_request(
            session, conversation_id, request
        )
        return {
            "tool": tool_name,
            "_async_pending": True,
            "criteria": request.model_dump(exclude_none=True),
            "applied_defaults": applied_defaults,
        }

    # ---------------------------------------------------------------
    # Nearby amenities (async – returns a deferred marker)
    # ---------------------------------------------------------------
    if tool_name == "nearby_amenities":
        return {
            "tool": tool_name,
            "_async_pending": True,
            "location": request.location,
            "categories": request.categories,
            "radius": request.radius,
        }

    # ---------------------------------------------------------------
    # Initialize property search service
    # ---------------------------------------------------------------
    service = PropertySearchService(
        session_factory=lambda: session,
        close_session=False,
    )

    # ---------------------------------------------------------------
    # Search properties
    # ---------------------------------------------------------------
    if tool_name == "search_properties":
        request, applied_defaults = _apply_saved_requirements(
            session, conversation_id, request
        )
        total, results = service.search(
            location=request.location,
            property_type=request.property_type,
            configuration=request.configuration,
            min_price=request.min_budget,
            max_price=request.max_budget,
            possession_before=request.possession_before,
            availability=request.availability,
        )
        items = [PropertySearchItem.model_validate(prop) for prop in results]
        response: Dict[str, Any] = {
            "tool": tool_name,
            "total": total,
            "items": [
                {
                    **item.model_dump(mode="json"),
                    "match": build_match_summary(
                        item,
                        location=request.location,
                        property_type=request.property_type,
                        configuration=request.configuration,
                        min_budget=request.min_budget,
                        max_budget=request.max_budget,
                        possession_before=request.possession_before,
                        availability=request.availability,
                    ),
                }
                for item in items
            ],
            "applied_defaults": applied_defaults,
        }
        if request.availability:
            response["availability_note"] = (
                "Most records in the dataset have no availability status; "
                "properties with an unknown status are excluded when an "
                "availability filter is used, so these results may be "
                "only a small part of what exists."
            )
        if total == 0 and request.location:
            suggestions = _location_suggestions(service, request.location)
            if suggestions:
                response["location_suggestions"] = suggestions
        return response

    # ---------------------------------------------------------------
    # Get property details
    # ---------------------------------------------------------------
    prop = service.get_by_id(request.property_id)
    if prop is None:
        return {"error": "not_found", "tool": tool_name, "property_id": request.property_id}
    detail = PropertyDetailResponse.model_validate(prop)
    return {"tool": tool_name, "property": detail.model_dump(mode="json")}


# ---------------------------------------------------------------
# Async executor for tools that need async I/O (Mappls nearby)
# ---------------------------------------------------------------

async def execute_nearby_amenities(
    location: str,
    categories: list[str] | None = None,
    radius: int = 3000,
) -> Dict[str, Any]:
    """Run the nearby_amenities tool asynchronously via Mappls API.

    Returns a tool-result dict ready for the LLM context.
    """
    from backend.config import MAPPLS_API_KEY, MAPPLS_BASE_URL
    from ..providers.mappls_provider import (
        MappslsProvider,
        MappslsError,
        clamp_radius,
    )

    if not MAPPLS_API_KEY:
        return {
            "tool": "nearby_amenities",
            "error": "mappls_not_configured",
            "message": "Mappls API key is not configured.",
        }

    try:
        async with MappslsProvider(
            api_key=MAPPLS_API_KEY,
            base_url=MAPPLS_BASE_URL,
        ) as provider:
            # Step 1: Geocode the location.
            geo = await provider.geocode(location)

            if geo is None:
                return {
                    "tool": "nearby_amenities",
                    "error": "geocode_failed",
                    "failure_kind": FailureKind.NO_RESULTS.value,
                    "message": f"Could not find coordinates for '{location}'.",
                }

            # If geocode succeeded but no coordinates are present, report
            # a structured error so the LLM can inform the caller.
            if not geo.has_coordinates:
                return {
                    "tool": "nearby_amenities",
                    "error": "coordinates_unavailable",
                    "message": (
                        f"Geocode succeeded but no coordinates were "
                        f"returned for '{location}'."
                    ),
                    "formatted_address": geo.formatted_address,
                    "eloc": geo.eloc,
                }

            # Step 2: Search nearby amenities (only when we have valid coordinates).
            results = await provider.nearby_amenities(
                latitude=geo.latitude,
                longitude=geo.longitude,
                categories=categories,
                radius=radius,
            )

            # Step 3: Format for the LLM. A category whose lookup failed is
            # reported as failed, never as an empty list, so "lookup failed"
            # cannot be mistaken for "none found nearby".
            amenities: Dict[str, Any] = {}
            failed_categories: list[str] = []
            for cat_name, nearby_result in results.items():
                if nearby_result.error:
                    logger.warning(
                        "Nearby lookup for '%s' failed: %s",
                        cat_name,
                        nearby_result.error,
                    )
                    failed_categories.append(cat_name)
                    continue
                amenities[cat_name] = [
                    {
                        "name": place.name,
                        "category": place.category,
                        "distance_m": place.distance,
                        "latitude": place.latitude,
                        "longitude": place.longitude,
                        "address": place.address,
                        "eloc": place.eloc,
                        "phone": place.phone,
                    }
                    for place in nearby_result.places
                ]

            if failed_categories and not amenities:
                return {
                    "tool": "nearby_amenities",
                    "error": "mappls_api_error",
                    "failure_kind": FailureKind.PROVIDER_ERROR.value,
                    "message": (
                        "The amenity lookup failed for every requested "
                        "category."
                    ),
                    "failed_categories": failed_categories,
                }

            effective_radius = clamp_radius(radius)
            response: Dict[str, Any] = {
                "tool": "nearby_amenities",
                "location": location,
                "coordinates": {
                    "latitude": geo.latitude,
                    "longitude": geo.longitude,
                },
                "address": geo.formatted_address,
                "radius_m": effective_radius,
                "amenities": amenities,
            }
            if failed_categories:
                response["failed_categories"] = failed_categories
            if effective_radius != radius:
                response["radius_note"] = (
                    f"Requested radius {radius} m was adjusted to "
                    f"{effective_radius} m (supported range is 500-10000 m)."
                )
            return response

    except MappslsError as exc:
        kind = classify(exc) or FailureKind.PROVIDER_ERROR
        logger.warning("Mappls API error for '%s' (%s): %s", location, kind.value, exc)
        return {
            "tool": "nearby_amenities",
            "error": "mappls_api_error",
            "failure_kind": kind.value,
            # Customer-safe wording only: no provider text, tokens or URLs.
            "message": CUSTOMER_MESSAGES.get(kind, "The map service failed."),
        }


# ---------------------------------------------------------------
# Async executor for live (API.SH / 99acres) property search
# ---------------------------------------------------------------

#: Most listings handed to the model from one live search. Kept small: the
#: model has a hard per-request size limit and every listing costs ~500 tokens.
MAX_LIVE_ITEMS = 5

_LIVE_ERROR_CODES = {
    "credit_limit_reached": "live_credit_limit_reached",
    "failed": "live_search_failed",
    "not_configured": "live_not_configured",
    "invalid_request": "live_invalid_request",
    "duplicate_request": "live_duplicate_request",
}


def _live_configured() -> bool:
    """Whether an API.SH key is set. Never returns or logs the key."""
    from backend import config

    return bool(config.APISH_API_KEY)


def _create_live_provider():
    """Build the live provider. Tests replace this with a mock provider."""
    from backend import config
    from backend.services.inventory import ApishPropertyProvider

    return ApishPropertyProvider(
        api_key=config.APISH_API_KEY,
        base_url=config.APISH_BASE_URL,
        timeout=config.APISH_TIMEOUT_SECONDS,
    )


def _create_magicbricks_provider():
    from backend import config
    from backend.services.inventory.portal_adapters import MagicbricksProvider

    return MagicbricksProvider(
        config.APISH_API_KEY,
        base_url=config.MAGICBRICKS_BASE_URL,
        timeout=config.APISH_TIMEOUT_SECONDS,
    )


def _create_nobroker_provider():
    from backend import config
    from backend.services.inventory.portal_adapters import NoBrokerProvider

    return NoBrokerProvider(
        config.APISH_API_KEY,
        base_url=config.NOBROKER_BASE_URL,
        timeout=config.APISH_TIMEOUT_SECONDS,
    )


def _create_squareyards_provider():
    from backend import config
    from backend.services.inventory.portal_adapters import SquareYardsProvider

    return SquareYardsProvider(
        config.SCRAPPA_API_KEY,
        base_url=config.SQUAREYARDS_BASE_URL,
        timeout=config.APISH_TIMEOUT_SECONDS,
    )


def format_inr(value: Any) -> Optional[str]:
    """Rupees in the Indian way: 15600000 -> "1.56 Cr", 4500000 -> "45 lakh".

    Done here so the model never converts rupees itself (it once turned
    1.56 Cr into 15.56 cr). Anything that is not a positive number is None.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    if value >= 10_000_000:
        return f"\u20b9{value / 10_000_000:.2f}".rstrip("0").rstrip(".") + " Cr"
    if value >= 100_000:
        return f"\u20b9{value / 100_000:.2f}".rstrip("0").rstrip(".") + " lakh"
    return f"\u20b9{int(value):,}"


def _price_display(listing: Dict[str, Any]) -> Optional[str]:
    low = format_inr(listing.get("price"))
    high = format_inr(listing.get("price_max"))
    if low and high and low != high:
        return f"{low} to {high}"
    return low or high


_STATUS_TAGS = (
    ("UNDER CONSTRUCTION", "Under construction"),
    ("READY TO MOVE", "Ready to move"),
)


def _construction_status(listing: Dict[str, Any]) -> Optional[str]:
    """Stated build status, read only from exact tags the source gave."""
    tags = {str(t).strip().upper() for t in (listing.get("tags") or [])}
    for tag, label in _STATUS_TAGS:
        if tag in tags:
            return label
    return None


def _live_item(listing: Dict[str, Any]) -> Dict[str, Any]:
    """A compact, source-labelled view of one live listing for the model."""
    ref = listing.get("ref") or {}
    month = listing.get("possession_month")
    # For a new-launch unit the floor fields describe the project (a unit floor
    # of "1" beside a 30-storey total is a placeholder), so they are withheld.
    is_new = str(listing.get("transaction") or "").strip().lower() == "new"
    item: Dict[str, Any] = {
        "listing_id": ref.get("external_id"),
        "inventory": "live",
        "source": listing.get("source_label"),
        "title": listing.get("title"),
        "url": listing.get("url"),
        # Quote this exactly. The raw rupee amounts are not sent, so the model
        # has nothing to convert (and mis-convert).
        "price_display": _price_display(listing),
        # The source's own display text, for the on-screen card.
        "price_text": listing.get("price_text"),
        "price_note": (
            "Base price; other charges may be extra" if is_new else None
        ),
        "construction_status": _construction_status(listing),
        "price_per_sqft": listing.get("price_per_sqft"),
        "property_type_text": listing.get("property_type_text"),
        "bedrooms": listing.get("bedrooms"),
        "bedrooms_min": listing.get("bedrooms_min"),
        "bathrooms": listing.get("bathrooms"),
        "area_text": listing.get("area_text"),
        "carpet_sqft": listing.get("carpet_sqft"),
        "covered_area": listing.get("covered_area"),
        "covered_area_unit": listing.get("covered_area_unit"),
        "plot_area": listing.get("plot_area"),
        "plot_area_unit": listing.get("plot_area_unit"),
        "super_builtup_sqft": listing.get("super_builtup_sqft"),
        "floor": None if is_new else listing.get("floor"),
        "total_floors": None if is_new else listing.get("total_floors"),
        "furnishing": listing.get("furnishing"),
        "ownership": listing.get("ownership"),
        "society": listing.get("society"),
        "locality": listing.get("locality"),
        "city": listing.get("city"),
        "verified": listing.get("verified"),
        "advertiser_type": listing.get("advertiser_type"),
        "updated": listing.get("updated"),
        "possession_text": listing.get("possession_text"),
        "possession_month": (
            f"{month[0]:04d}-{month[1]:02d}"
            if isinstance(month, (list, tuple)) and len(month) == 2
            else None
        ),
        "availability_status": listing.get("availability_status"),
        # Only checks that were asked for: "not_requested" says nothing.
        "checks": {
            name: verdict
            for name, verdict in (listing.get("checks") or {}).items()
            if verdict != "not_requested"
        } or None,
    }
    return {k: v for k, v in item.items() if v is not None}


def _live_credit_summary(outcome_dict: Dict[str, Any]) -> Dict[str, Any]:
    limit = outcome_dict.get("credits_limit")
    total = outcome_dict.get("credits_used_total")
    summary: Dict[str, Any] = {
        "used_this_search": outcome_dict.get("credits_charged", 0),
        "confirmed_by_provider_this_search": outcome_dict.get("credits_confirmed", 0),
        "counted_without_confirmation_this_search": outcome_dict.get("credits_unconfirmed", 0),
        "used_in_conversation": total,
        "limit_per_conversation": limit,
    }
    if isinstance(limit, int) and isinstance(total, int):
        summary["remaining"] = max(limit - total, 0)
    return summary


def _source_label_for(data: Dict[str, Any]) -> str:
    from backend.services.inventory.normalize import APISH_SOURCE_LABEL
    from backend.services.inventory.portal_adapters import (
        MAGICBRICKS_LABEL,
        MAGICBRICKS_SOURCE,
        NOBROKER_LABEL,
        NOBROKER_SOURCE,
        SQUAREYARDS_LABEL,
        SQUAREYARDS_SOURCE,
    )

    labels = {
        MAGICBRICKS_SOURCE: MAGICBRICKS_LABEL,
        NOBROKER_SOURCE: NOBROKER_LABEL,
        SQUAREYARDS_SOURCE: SQUAREYARDS_LABEL,
    }
    listings = (data.get("result") or {}).get("listings") or []
    for listing in listings:
        if isinstance(listing, Mapping) and listing.get("source_label"):
            return str(listing["source_label"])
    return labels.get(str(data.get("source") or ""), APISH_SOURCE_LABEL)


def format_live_outcome(
    outcome: Any, applied_defaults: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Turn an InventoryOutcome into the tool result the model sees."""
    data = outcome.to_dict()
    response: Dict[str, Any] = {
        "tool": "search_live_properties",
        "inventory": "live",
        "source": data.get("source"),
        "source_label": _source_label_for(data),
        "status": data.get("status"),
        # Nothing here ever substitutes demo data for a live failure.
        "fallback_used": False,
        "credits": _live_credit_summary(data),
        "applied_defaults": applied_defaults or {},
    }
    if data.get("served_from_cache"):
        # No call was made and no credit was used: the model must say these
        # are earlier results, with their original fetch time.
        response["served_from_our_cache"] = True
        response["cache_age_seconds"] = data.get("cache_age_seconds")
    status = data.get("status")
    if status in _LIVE_ERROR_CODES:
        response["error"] = _LIVE_ERROR_CODES[status]
        response["message"] = data.get("message")
        if data.get("failure_kind"):
            response["failure_kind"] = data["failure_kind"]
        return response

    result = data.get("result") or {}
    listings = result.get("listings") or []
    items = [_live_item(listing) for listing in listings[:MAX_LIVE_ITEMS]]
    response.update(
        {
            "total": len(listings),
            "shown": len(items),
            "items": items,
            "excluded": result.get("excluded") or {},
            "upstream_total": result.get("upstream_total"),
            "page": result.get("upstream_page"),
            "more_pages_available": result.get("upstream_next_page") is not None,
            "matched_locality": result.get("matched_locality"),
            "fetched_at": result.get("fetched_at"),
            "served_from_provider_cache": result.get("cached"),
            "notes": result.get("notes") or [],
        }
    )
    if data.get("message"):
        response["message"] = data["message"]
    return {k: v for k, v in response.items() if v is not None}


_LIVE_CACHE = None
_LIVE_CACHE_TTL = None


def _live_cache():
    """The process-wide live result cache (rebuilt if the setting changes)."""
    global _LIVE_CACHE, _LIVE_CACHE_TTL
    from backend import config
    from backend.services.inventory.result_cache import LiveResultCache

    ttl = config.LIVE_CACHE_TTL_SECONDS
    if _LIVE_CACHE is None or _LIVE_CACHE_TTL != ttl:
        _LIVE_CACHE, _LIVE_CACHE_TTL = LiveResultCache(ttl), ttl
    return _LIVE_CACHE


def _refuse_extra_page(session: Session, conversation_id: int) -> Optional[Dict[str, Any]]:
    """One "show more" page per conversation, and only after a first search."""
    from backend.models.message import Message as MessageModel

    rows = (
        session.query(MessageModel.tool_arguments, MessageModel.tool_status)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.tool_name == "search_live_properties",
        )
        .all()
    )
    searched = [(args or {}) for args, _status in rows]
    if not searched:
        return {
            "error": "live_page_without_search",
            "message": "Run a first live search before asking for more results.",
        }
    if any(int(a.get("page", 1) or 1) > 1 for a in searched):
        return {
            "error": "live_more_pages_limit",
            "message": "Only one extra page of results is allowed per conversation.",
        }
    return None


async def execute_search_live_properties(
    *,
    session: Session,
    conversation_id: Optional[int],
    criteria: Dict[str, Any],
    applied_defaults: Optional[Dict[str, Any]] = None,
    request_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Run one live search for this conversation and return the tool result.

    One call, one credit-controlled request: no retries, no pagination, no
    fresh/raw options, and no fallback to demo data when it fails.
    """
    import uuid

    from backend import config
    from backend.services.inventory import (
        CreditPolicy,
        Inventory,
        InventorySearchService,
        SearchCriteria,
    )
    from backend.services.inventory.sql_ledger import SqlCreditLedger

    tool = "search_live_properties"
    if conversation_id is None:
        return {"error": "missing_conversation_id", "tool": tool}
    if session.get(Conversation, conversation_id) is None:
        return {"error": "conversation_not_found", "tool": tool,
                "conversation_id": conversation_id}

    limit = config.LIVE_CREDITS_PER_CONVERSATION
    if limit == 0:
        return {
            "tool": tool, "inventory": "live", "fallback_used": False,
            "error": "live_search_disabled",
            "message": "Live listing search is turned off.",
        }
    if int(criteria.get("page", 1) or 1) > 1:
        refusal = _refuse_extra_page(session, conversation_id)
        if refusal:
            return {"tool": tool, "inventory": "live", "fallback_used": False, **refusal}
    from backend.services.inventory.provider_registry import enabled_keys

    keys = enabled_keys()
    if not keys:
        return {
            "tool": tool, "inventory": "live", "fallback_used": False,
            "error": "live_search_disabled",
            "message": "No live listing provider is enabled.",
        }
    if keys == ["99acres"] and not _live_configured():
        return {
            "tool": tool, "inventory": "live", "fallback_used": False,
            "error": "live_not_configured",
            "message": "Live listings are not available right now.",
        }
    if keys != ["99acres"]:
        return await _execute_multi_provider_search(
            session=session,
            conversation_id=conversation_id,
            criteria=criteria,
            applied_defaults=applied_defaults,
            request_id=request_id,
            limit=limit,
        )

    provider = _create_live_provider()
    service = InventorySearchService(
        {Inventory.LIVE: provider},
        ledger=SqlCreditLedger(session),
        policy=CreditPolicy(limit_per_conversation=limit),
        cache=_live_cache(),
    )
    try:
        outcome = await service.search(
            Inventory.LIVE,
            str(conversation_id),
            SearchCriteria(**criteria),
            request_id=request_id or uuid.uuid4().hex,
        )
    except Exception as exc:  # noqa: BLE001 - never leak provider text to the model
        # Class name only: exception text and tracebacks are not logged here.
        logger.error("Live property search failed unexpectedly (%s)", type(exc).__name__)
        return {
            "tool": tool, "inventory": "live", "fallback_used": False,
            "error": "live_search_failed",
            "failure_kind": FailureKind.PROVIDER_ERROR.value,
            "message": CUSTOMER_MESSAGES.get(
                FailureKind.PROVIDER_ERROR, "The live listing service failed."
            ),
        }
    finally:
        close = getattr(provider, "close", None)
        if close is not None:
            await close()
    return format_live_outcome(outcome, applied_defaults)


_PROVIDER_ERROR_PRIORITY = (
    ("credit_limit_reached", "live_credit_limit_reached"),
    ("failed", "live_search_failed"),
    ("invalid_request", "live_invalid_request"),
    ("duplicate_request", "live_duplicate_request"),
    ("not_configured", "live_not_configured"),
)


def format_multi_outcome(
    multi: Any, applied_defaults: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """The tool result for a search across several providers.

    Partial success is reported, not hidden: ``providers`` lists what every
    provider did, and ``partial`` is true when some failed or were skipped.
    """
    providers = []
    credits_this_search = 0
    fetched = []
    statuses = []
    used_in_conv = getattr(multi, "credits_used_total", None)
    limit_per_conv = getattr(multi, "credits_limit", None)

    by_provider: Dict[str, list[Any]] = {key: [] for key in multi.outcomes}
    listing_provider: Dict[tuple[Any, Any], str] = {}
    for key, po in multi.outcomes.items():
        if po.outcome and po.outcome.result:
            for listing in po.outcome.result.listings:
                listing_provider[(listing.source_label, listing.ref.external_id)] = key
    for listing in multi.listings:
        pkey = listing_provider.get((listing.source_label, listing.ref.external_id), "__other__")
        by_provider.setdefault(pkey, []).append(listing)

    for key, po in multi.outcomes.items():
        formatted = format_live_outcome(po.outcome, applied_defaults) if po.outcome else {}
        status = po.status
        statuses.append(status)
        entry: Dict[str, Any] = {"provider": key, "portal": po.portal, "status": status}
        if formatted.get("error"):
            entry["error"] = formatted["error"]
            entry["message"] = formatted.get("message")
            if formatted.get("failure_kind"):
                entry["failure_kind"] = formatted["failure_kind"]
        entry["listings"] = len(by_provider.get(key, []))
        for paging_key in ("upstream_total", "page", "more_pages_available"):
            if paging_key in formatted:
                entry[paging_key] = formatted[paging_key]
        if po.outcome and po.outcome.status == "ok" and formatted.get("fetched_at"):
            fetched.append(str(formatted["fetched_at"]))
        provider_credits = formatted.get("credits") or {}
        credits_this_search += provider_credits.get("used_this_search", 0) or 0
        if used_in_conv is None and isinstance(provider_credits.get("used_in_conversation"), int):
            used_in_conv = provider_credits["used_in_conversation"]
        elif isinstance(used_in_conv, int) and isinstance(provider_credits.get("used_in_conversation"), int):
            if getattr(multi, "credits_used_total", None) is None:
                used_in_conv = max(used_in_conv, provider_credits["used_in_conversation"])
        if limit_per_conv is None and isinstance(provider_credits.get("limit_per_conversation"), int):
            limit_per_conv = provider_credits["limit_per_conversation"]
        providers.append(entry)

    selected: list[Any] = []
    buckets = [list(by_provider[key]) for key in multi.outcomes if by_provider.get(key)]
    if by_provider.get("__other__"):
        buckets.append(list(by_provider["__other__"]))
    idx = 0
    while len(selected) < MAX_LIVE_ITEMS:
        progressed = False
        for bucket in buckets:
            if idx < len(bucket):
                selected.append(bucket[idx])
                progressed = True
                if len(selected) >= MAX_LIVE_ITEMS:
                    break
        if not progressed:
            break
        idx += 1

    from backend.services.inventory.service import _jsonable

    items: list[Dict[str, Any]] = []
    for listing in selected:
        item = _live_item(_jsonable(dataclasses.asdict(listing)))
        fetched_at = getattr(listing, "fetched_at", None)
        if fetched_at is not None:
            item["fetched_at"] = (
                fetched_at.isoformat() if hasattr(fetched_at, "isoformat") else str(fetched_at)
            )
        items.append(item)

    credits_summary: Dict[str, Any] = {
        "used_this_search": credits_this_search,
        "used_in_conversation": used_in_conv,
        "limit_per_conversation": limit_per_conv,
    }
    if isinstance(limit_per_conv, int) and isinstance(used_in_conv, int):
        credits_summary["remaining"] = max(limit_per_conv - used_in_conv, 0)

    response: Dict[str, Any] = {
        "tool": "search_live_properties",
        "inventory": "live",
        "multi_provider": True,
        "fallback_used": False,
        "providers": providers,
        "applied_defaults": applied_defaults or {},
        "credits": credits_summary,
        "also_listed_on": [
            {
                "listing_id": g.primary.ref.external_id,
                "source": g.primary.source_label,
                "others": [{"source": o.source_label, "url": o.url} for o in g.others],
            }
            for g in multi.duplicates
        ],
    }
    answered = [s for s in statuses if s in ("ok", "no_results")]
    if answered:
        response["more_pages_available"] = any(
            bool(p.get("more_pages_available")) for p in providers
        )
    if items:
        response.update({"total": len(multi.listings), "shown": len(items), "items": items})
        if fetched:
            response["fetched_at"] = min(fetched)
    elif not answered:
        for status, code in _PROVIDER_ERROR_PRIORITY:
            if status in statuses:
                response["error"] = code
                break
        else:
            response["error"] = "live_search_failed"
        response["message"] = "No live provider could return listings."
    else:
        response.update({"total": 0, "shown": 0, "items": []})
    response["partial"] = bool(answered) and len(answered) < len(statuses)
    return response


def _page_one_exhausted_providers(session: Session, conversation_id: int) -> Dict[str, str]:
    """Return {provider_key: 'no_more_pages'} for providers exhausted on page 1."""
    from backend.models.message import Message as MessageModel

    rows = (
        session.query(MessageModel.tool_arguments, MessageModel.tool_result)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.tool_name == "search_live_properties",
        )
        .order_by(MessageModel.message_id.desc())
        .all()
    )
    for args, result in rows:
        page = int((args or {}).get("page", 1) or 1)
        if page != 1 or not isinstance(result, dict):
            continue
        providers = result.get("providers")
        if not isinstance(providers, list):
            continue
        skipped: Dict[str, str] = {}
        for entry in providers:
            if not isinstance(entry, dict):
                continue
            key = entry.get("provider")
            status = entry.get("status")
            if (
                isinstance(key, str)
                and status in ("ok", "no_results")
                and entry.get("more_pages_available") is False
            ):
                skipped[key] = "no_more_pages"
        return skipped
    return {}


async def _execute_multi_provider_search(
    *,
    session: Session,
    conversation_id: int,
    criteria: Dict[str, Any],
    applied_defaults: Optional[Dict[str, Any]],
    request_id: Optional[str],
    limit: int,
) -> Dict[str, Any]:
    import uuid

    from backend import config
    from backend.services.inventory import CreditPolicy, SearchCriteria
    from backend.services.inventory.orchestrator import MultiProviderSearch
    from backend.services.inventory.provider_registry import build_providers
    from backend.services.inventory.sql_ledger import SqlCreditLedger

    providers = build_providers(
        {
            "99acres": _create_live_provider,
            "magicbricks": _create_magicbricks_provider,
            "nobroker": _create_nobroker_provider,
            "squareyards": _create_squareyards_provider,
        }
    )
    search = MultiProviderSearch(
        providers,
        ledger=SqlCreditLedger(session),
        policy=CreditPolicy(limit_per_conversation=limit),
        cache=_live_cache(),
        max_concurrency=config.PROVIDER_MAX_CONCURRENCY,
        daily_credit_limit=config.PROVIDER_DAILY_CREDIT_LIMIT,
        timeout_seconds=float(config.APISH_TIMEOUT_SECONDS) + 5.0,
    )
    page = int(criteria.get("page", 1) or 1)
    skipped_providers = (
        _page_one_exhausted_providers(session, conversation_id)
        if page > 1
        else None
    )
    try:
        multi = await search.search(
            str(conversation_id),
            SearchCriteria(**criteria),
            request_id=request_id or uuid.uuid4().hex,
            skipped_providers=skipped_providers,
        )
    finally:
        for provider in providers.values():
            close = getattr(provider, "close", None)
            if close is not None:
                await close()
    return format_multi_outcome(multi, applied_defaults)
