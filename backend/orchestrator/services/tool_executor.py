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
from datetime import date, datetime, time
import logging
import re
import time as _time
from typing import Any, Dict, List, Mapping, Optional
from zoneinfo import ZoneInfo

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
    CalculateRouteRequest,
    EvaluateCommuteRequest,
)

logger = logging.getLogger(__name__)

from .conversation import update_temp_requirements
from .location_context import (
    build_location_context_payload,
    get_associated_search_locality,
    get_location_context,
    mark_locality_fallback_pending,
    mark_location_context_pending,
    origin_from_location_context,
    resolve_property_location_evidence,
    save_location_context,
    strip_internal_requirement_keys,
)
from ...services.location_intelligence import (
    DistanceType,
    LocationAuthError,
    LocationBudgetExceededError,
    LocationDisabledError,
    LocationIntelligenceError,
    LocationNetworkError,
    LocationPrecision,
    LocationRateLimitError,
    LocationResponseError,
    LocationTimeoutError,
    ResolutionStatus,
    UnsupportedAmenityCategoryError,
    get_location_service,
    normalize_amenity_category,
    redact_secrets,
)

from ...models import (
    Conversation,
    Lead,
    ConsentRecord,
    CallbackRequest,
)

from backend.services.inventory.telemetry import ExecutionTelemetryRecorder
from backend.services.property_search import PropertySearchService
from backend.services.location_normalizer import suggest_locations
from backend.services.match_summary import build_match_summary
from ..providers.failures import CUSTOMER_MESSAGES, FailureKind, classify
from backend.services.callbacks import cancel_open_callbacks, create_or_reschedule
from backend.services.live_interest import (
    backfill_lead_on_interests,
    link_callback_to_interests,
)
from backend.services.lead_matching import match_properties, save_matches
from backend.services.lead_qualification import refresh_lead_qualification
from backend.schemas.property_search import (
    PropertySearchItem,
    PropertyDetailResponse,
    orm_to_property_item,
)
from ..tools.schemas import DEFAULT_DEMO_PAGE_SIZE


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


def _sync_requirements_from_search(
    session: Session,
    conversation_id: Optional[int],
    request: Any,
) -> None:
    """Persist explicit non-null search criteria into temp_requirements.

    Skips exploratory searches, omitted/null fields, and no-op writes when
    ``update_customer_requirements`` already saved identical values. Uses the
    same ``CustomerRequirements`` validation and uncommitted session boundary.
    """
    if (
        conversation_id is None
        or getattr(request, "exploratory", False)
        or getattr(request, "skip_requirement_sync", None)
    ):
        return
    supplied_search_fields = {
        field
        for field in _SAVED_REQUIREMENT_FIELDS
        if field in request.model_fields_set and getattr(request, field, None) is not None
    }
    if not supplied_search_fields:
        return

    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        return

    current = dict(conversation.temp_requirements or {})
    dumped = request.model_dump(mode="json", include=supplied_search_fields)
    candidate = dict(current)
    for search_field, value in dumped.items():
        saved_field = _SAVED_REQUIREMENT_FIELDS[search_field]
        candidate[saved_field] = value

    if candidate == current:
        return

    try:
        validated = CustomerRequirements.model_validate(candidate)
    except ValidationError:
        return

    normalized = validated.model_dump(mode="json")
    merged = {k: v for k, v in candidate.items() if v is not None}
    for key, val in normalized.items():
        if key in candidate and candidate[key] is not None:
            merged[key] = val
    if merged == current:
        return

    conversation.temp_requirements = merged
    session.flush()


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
    merged = final.model_dump(
        exclude_none=True,
        exclude={
            "availability",
            "offset",
            "limit",
            "sort",
            "exploratory",
            "skip_requirement_sync",
        },
    )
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


_IST_TZ = ZoneInfo("Asia/Kolkata")
_NO_CONTACT_CONSENT_RE = re.compile(
    r"\b(?:don'?t\s+contact|do\s+not\s+contact|don'?t\s+call|do\s+not\s+call|no\s+calls?|not\s+contact\s+me|"
    r"don'?t\s+store|do\s+not\s+store|don'?t\s+save|do\s+not\s+save|no\s+marketing)\b",
    re.IGNORECASE,
)
_CONDITIONAL_OR_HYPOTHETICAL_CONSENT_RE = re.compile(
    r"\b(?:unless\s+i|if\s+i\s+decide\s+later|hypothetically|what\s+does\b[^?]{0,40}\bmean\b)\b",
    re.IGNORECASE,
)
_BARE_AFFIRMATIVE_RE = re.compile(r"^\s*(?:yes|yeah|yep|yup|ok|okay|sure|alright|go\s+ahead)\s*[.!]?\s*$", re.IGNORECASE)
_MARKETING_WORD_RE = re.compile(r"\b(?:market\w*|promo\w*|newsletter|updates?|offers?)\b", re.IGNORECASE)
_CALLBACK_POSITIVE_RE = re.compile(
    r"\b(?:call\s*back|callback|call\s+me|contact\s+me|reach\s+out|arrange\s+a\s+call|"
    r"schedule\s+a\s+call|someone\s+to\s+contact|permission\s+(?:to|for)\s+(?:call|contact)|"
    r"i\s+(?:agree|consent|authorize)\b[^.?!]{0,40}\b(?:call|contact))\b",
    re.IGNORECASE,
)
_STORAGE_POSITIVE_RE = re.compile(
    r"\b(?:save|store|keep)\b[^.?!]{0,25}\b(?:contact|details|number|phone|email|info)\b"
    r"|\b(?:contact_storage|storage\s+permission|consent\s+to\s+store)\b",
    re.IGNORECASE,
)
_UNSUPPORTED_TZ_RE = re.compile(
    r"\b(?:EST|EDT|PST|PDT|CST|CDT|MST|MDT|UTC|GMT|BST|SGT|AEDT)\b",
    re.IGNORECASE,
)


def _validate_consent_authorization(
    session: Session,
    conversation_id: int,
    consent_type: str,
    incoming_message: str,
) -> Optional[dict[str, str]]:
    """Require positive customer authorization for the specific consent_type."""
    if _NO_CONTACT_CONSENT_RE.search(incoming_message):
        return {
            "error": "consent_conflict",
            "message": "The customer asked not to be contacted or stored, so permission was not granted.",
        }
    if _CONDITIONAL_OR_HYPOTHETICAL_CONSENT_RE.search(incoming_message):
        return {
            "error": "consent_clarification_required",
            "message": "Please ask the customer for direct, unconditional permission before recording consent.",
        }
    stripped = incoming_message.strip()
    is_question_only = stripped.endswith("?") and not _CALLBACK_POSITIVE_RE.search(stripped) and not _STORAGE_POSITIVE_RE.search(stripped)
    if is_question_only:
        return {
            "error": "consent_clarification_required",
            "message": "Customer asked a question without granting consent.",
        }

    from backend.models.message import Message as MessageModel
    last_asst = (
        session.query(MessageModel.content)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.role == "assistant",
        )
        .order_by(MessageModel.message_id.desc())
        .first()
    )
    prompt_text = (last_asst[0] or "") if last_asst else ""
    is_bare_yes = bool(_BARE_AFFIRMATIVE_RE.match(incoming_message))

    if consent_type == "callback_contact":
        if is_bare_yes:
            asked_cb = bool(
                re.search(
                    r"\b(?:permission|consent|may\s+we|would\s+you\s+like\s+us\s+to|can\s+we|confirm)\b[^?]{0,60}\b(?:call\s*back|callback|call\s+you|contact\s+you)\b[^?]*\?",
                    prompt_text,
                    re.IGNORECASE,
                )
            )
            if not asked_cb:
                return {
                    "error": "consent_clarification_required",
                    "message": "Please ask the customer to explicitly confirm callback permission before recording consent.",
                }
            return None
        if not _CALLBACK_POSITIVE_RE.search(incoming_message):
            return {
                "error": "consent_clarification_required",
                "message": "Providing details or browsing does not grant callback permission; please ask the customer explicitly.",
            }
        return None

    if consent_type == "contact_storage":
        if is_bare_yes:
            asked_st = bool(
                re.search(
                    r"\b(?:permission|consent|may\s+we|can\s+we|agree)\b[^?]{0,60}\b(?:store|save|keep)\b[^?]*\?",
                    prompt_text,
                    re.IGNORECASE,
                )
            )
            if not asked_st:
                return {
                    "error": "consent_clarification_required",
                    "message": "Please ask the customer to explicitly confirm contact storage permission.",
                }
            return None
        if not _STORAGE_POSITIVE_RE.search(incoming_message):
            return {
                "error": "consent_clarification_required",
                "message": "Contact storage requires explicit customer authorization.",
            }
        return None

    if consent_type == "marketing_communications":
        if is_bare_yes:
            asked_mk = bool(
                re.search(
                    r"\b(?:permission|consent|would\s+you\s+like|opt\s*in)\b[^?]{0,60}\b(?:market\w*|promo\w*|newsletter|updates?|offers?)\b[^?]*\?",
                    prompt_text,
                    re.IGNORECASE,
                )
            )
            if not asked_mk:
                return {
                    "error": "consent_clarification_required",
                    "message": "Marketing permission requires an explicit customer opt-in.",
                }
            return None
        if not _MARKETING_WORD_RE.search(incoming_message):
            return {
                "error": "consent_clarification_required",
                "message": "Marketing permission requires an explicit customer opt-in.",
            }
        return None

    return None


def _now_ist() -> datetime:
    """Return current timezone-aware Asia/Kolkata datetime (monkeypatchable in tests)."""
    return datetime.now(_IST_TZ)


def _validate_callback_slot_ist(preferred_date: date, preferred_time: str) -> Optional[str]:
    """Reject past dates and elapsed same-day times in Asia/Kolkata."""
    now_ist = _now_ist()
    if preferred_date < now_ist.date():
        return "Please choose a future date and time (IST) for your callback."
    if preferred_date == now_ist.date():
        hh, mm = (int(x) for x in preferred_time.split(":"))
        if time(hh, mm) <= now_ist.time().replace(tzinfo=None):
            return "That time has already passed today (IST). Please choose a future time."
    return None


def execute_tool(
    session: Session,
    tool_name: str,
    payload: Dict[str, Any],
    conversation_id: Optional[int] = None,
    *,
    allow_internal_pagination: bool = False,
    explicit_limit: Optional[int] = None,
    incoming_message: str = "",
    enforce_future_slot: bool = False,
    callback_interest_ids: Optional[List[int]] = None,
    callback_interest_replace: bool = False,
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
    elif tool_name == "calculate_route":
        Schema = CalculateRouteRequest
    elif tool_name == "evaluate_commute":
        Schema = EvaluateCommuteRequest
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
        current_reqs = dict(conversation.temp_requirements or {})
        try:
            current_norm = CustomerRequirements.model_validate(current_reqs).model_dump(mode="json")
            updated_norm = CustomerRequirements.model_validate(updated_requirements).model_dump(mode="json")
            is_noop = bool(current_reqs) and updated_norm == current_norm
        except ValidationError:
            is_noop = False
        if is_noop:
            response = {
                "tool": tool_name,
                "already_synchronized": True,
                "requirements": current_reqs,
            }
            qualification = refresh_lead_qualification(session, conversation)
            if qualification is not None:
                response["qualification"] = qualification
            return response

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
        if enforce_future_slot:
            if incoming_message and _UNSUPPORTED_TZ_RE.search(incoming_message):
                return {
                    "error": "unsupported_timezone",
                    "tool": tool_name,
                    "message": "Callbacks are scheduled in India Standard Time (IST / Asia/Kolkata). Please confirm your preferred time in IST.",
                }
            if request.preferred_contact.strip().lower() in {"none", "n/a", "na", "unknown", "nil"}:
                return {
                    "error": "invalid_preferred_contact",
                    "tool": tool_name,
                    "message": "Please provide a valid preferred contact method or number.",
                }
            pc_clean = request.preferred_contact.strip()
            pc_digits = re.sub(r"\D", "", pc_clean)
            if "@" in pc_clean or len(pc_digits) >= 6:
                known_values = [
                    str(v).strip()
                    for v in (lead.phone, lead.email)
                    if v
                ]
                matches_lead = (
                    (pc_clean.lower() in [kv.lower() for kv in known_values])
                    or (len(pc_digits) >= 6 and any(pc_digits == re.sub(r"\D", "", kv) for kv in known_values))
                )
                if not matches_lead:
                    from backend.models.message import Message as MessageModel
                    cust_msgs = " ".join(
                        m[0] or ""
                        for m in session.query(MessageModel.content)
                        .filter(
                            MessageModel.conversation_id == conversation_id,
                            MessageModel.role == "customer",
                        )
                        .all()
                    ) + " " + (incoming_message or "")
                    cust_digits = re.sub(r"\D", "", cust_msgs)
                    in_msgs = (pc_clean.lower() in cust_msgs.lower()) or (len(pc_digits) >= 6 and pc_digits in cust_digits)
                    if not in_msgs:
                        return {
                            "error": "unverified_preferred_contact",
                            "tool": tool_name,
                            "message": "Preferred contact must match customer-provided contact details.",
                        }
            slot_err = _validate_callback_slot_ist(request.preferred_date, request.preferred_time)
            if slot_err:
                return {
                    "error": "past_callback_slot",
                    "tool": tool_name,
                    "message": slot_err,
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
        linked_ids = (
            link_callback_to_interests(
                session,
                callback,
                callback_interest_ids,
                replace=callback_interest_replace,
            )
            if callback_interest_ids
            else []
        )
        refresh_lead_qualification(session, conversation)
        return {
            "tool": tool_name,
            "outcome": outcome,
            "linked_interest_ids": linked_ids,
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

        from backend.services.qualification_values import validate_contact_preference_consistency

        # Reject masked values before any persistence
        if request.phone is not None and "*" in request.phone:
            return {"error": "invalid_phone", "tool": tool_name, "message": "Please enter a valid phone number."}
        if request.email is not None and "*" in request.email:
            return {"error": "invalid_email", "tool": tool_name, "message": "Please enter a valid email address."}

        # Check conversation contact_storage consent status
        storage_rows = (
            session.query(ConsentRecord)
            .filter(
                ConsentRecord.conversation_id == conversation_id,
                ConsentRecord.consent_type == "contact_storage",
            )
            .order_by(ConsentRecord.recorded_at.asc(), ConsentRecord.consent_id.asc())
            .all()
        )
        if not storage_rows:
            existing_storage_status = "not_set"
        elif storage_rows[-1].granted:
            existing_storage_status = "granted"
        elif any(r.granted for r in storage_rows[:-1]):
            existing_storage_status = "revoked"
        else:
            existing_storage_status = "refused"

        if request.contact_storage_consent is False:
            return {
                "error": "contact_storage_consent_required",
                "tool": tool_name,
                "message": "Contact storage permission is required to save your personal contact details.",
            }
        if existing_storage_status != "granted":
            if request.contact_storage_consent is not True:
                return {
                    "error": "contact_storage_consent_required",
                    "tool": tool_name,
                    "message": "Please grant contact storage permission before saving your contact details.",
                }
            if incoming_message:
                auth_err = _validate_consent_authorization(
                    session,
                    conversation_id,
                    "contact_storage",
                    incoming_message,
                )
                if auth_err is not None:
                    return {
                        "error": "contact_storage_consent_required",
                        "tool": tool_name,
                        "message": auth_err["message"],
                    }

        def _mask_val(val: Optional[str], kind: str) -> Optional[str]:
            if not val:
                return None
            s = str(val).strip()
            if kind == "phone":
                digits = re.sub(r"\D", "", s)
                return f"{'*' * max(len(digits) - 4, 2)}{digits[-4:]}" if len(digits) >= 4 else "***"
            if "@" not in s:
                return "***"
            local, domain = s.split("@", 1)
            return f"{local[0] if local else '*'}***@{domain}"

        if conversation.lead_id is not None:
            lead = session.get(Lead, conversation.lead_id)
            if lead is not None:
                eff_phone = request.phone if request.phone is not None else lead.phone
                eff_email = request.email if request.email is not None else lead.email
                eff_pref = lead.contact_preference or (conversation.temp_requirements or {}).get("contact_preference")
                pref_err = validate_contact_preference_consistency(eff_pref, eff_phone, eff_email)
                if pref_err is not None:
                    return {"error": "invalid_contact_preference", "tool": tool_name, "message": pref_err}
                if request.customer_name is not None:
                    lead.customer_name = request.customer_name
                if request.phone is not None:
                    lead.phone = request.phone
                if request.email is not None:
                    lead.email = request.email
                session.flush()
                if request.contact_storage_consent is True and existing_storage_status != "granted":
                    session.add(
                        ConsentRecord(
                            lead_id=lead.lead_id,
                            conversation_id=conversation_id,
                            consent_type="contact_storage",
                            granted=True,
                            source="web",
                            policy_version="1.0",
                        )
                    )
                    session.flush()
                backfill_lead_on_interests(session, conversation.conversation_id, lead.lead_id)
                refresh_lead_qualification(session, conversation)
                return {
                    "tool": tool_name,
                    "lead": {
                        "lead_id": lead.lead_id,
                        "customer_name": lead.customer_name,
                        "phone_masked": _mask_val(lead.phone, "phone"),
                        "email_masked": _mask_val(lead.email, "email"),
                        "pipeline_status": lead.pipeline_status,
                    },
                    "contact_storage_granted": existing_storage_status == "granted" or request.contact_storage_consent is True,
                    "updated": True,
                }
        temp_req = conversation.temp_requirements or {}
        pref_err = validate_contact_preference_consistency(
            temp_req.get("contact_preference"), request.phone, request.email
        )
        if pref_err is not None:
            return {"error": "invalid_contact_preference", "tool": tool_name, "message": pref_err}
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
        if request.contact_storage_consent is True and existing_storage_status != "granted":
            session.add(
                ConsentRecord(
                    lead_id=lead.lead_id,
                    conversation_id=conversation_id,
                    consent_type="contact_storage",
                    granted=True,
                    source="web",
                    policy_version="1.0",
                )
            )
        session.flush()
        from backend.services.inventory.search_mode import DEMO, search_mode
        if search_mode() == DEMO:
            _link_current_matches(session, conversation, lead.lead_id)
        backfill_lead_on_interests(session, conversation.conversation_id, lead.lead_id)
        refresh_lead_qualification(session, conversation)
        return {
            "tool": tool_name,
            "lead": {
                "lead_id": lead.lead_id,
                "customer_name": lead.customer_name,
                "phone_masked": _mask_val(lead.phone, "phone"),
                "email_masked": _mask_val(lead.email, "email"),
                "pipeline_status": lead.pipeline_status,
            },
            "contact_storage_granted": existing_storage_status == "granted" or request.contact_storage_consent is True,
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
        lead = session.get(Lead, conversation.lead_id) if conversation.lead_id is not None else None
        if lead is None and request.consent_type != "contact_storage":
            return {
                "error": "lead_required",
                "tool": tool_name,
                "message": "Register the customer as a lead before recording consent.",
                "conversation_id": conversation_id,
            }
        if request.granted and incoming_message:
            auth_err = _validate_consent_authorization(
                session,
                conversation_id,
                request.consent_type,
                incoming_message,
            )
            if auth_err is not None:
                return {"tool": tool_name, **auth_err}
        consent = ConsentRecord(
            lead_id=lead.lead_id if lead is not None else None,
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
            if request.consent_type == "callback_contact" and lead is not None:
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
            item = orm_to_property_item(r.prop).model_dump(mode="json")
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
        if int(getattr(request, "page", 1) or 1) == 1:
            _sync_requirements_from_search(session, conversation_id, request)
        request, applied_defaults = _apply_saved_to_live_request(
            session, conversation_id, request
        )
        criteria_dict = request.model_dump(exclude_none=True, exclude={"exploratory"})
        if conversation_id is not None:
            conv_obj = session.get(Conversation, conversation_id)
            if conv_obj is not None and isinstance(conv_obj.temp_requirements, dict):
                adv = conv_obj.temp_requirements.get("advanced_filters")
                if isinstance(adv, dict):
                    for ak in (
                        "furnishing",
                        "min_bathrooms",
                        "min_carpet_area_sqft",
                        "floor_preference",
                        "parking_required",
                        "facing",
                        "transaction_type",
                    ):
                        if adv.get(ak) is not None and ak not in criteria_dict:
                            criteria_dict[ak] = (
                                float(adv[ak]) if ak == "min_carpet_area_sqft" else adv[ak]
                            )
        return {
            "tool": tool_name,
            "_async_pending": True,
            "criteria": criteria_dict,
            "applied_defaults": applied_defaults,
        }

    if tool_name == "calculate_route":
        return {
            "tool": tool_name,
            "_async_pending": True,
            "arguments": request.model_dump(mode="json", exclude_none=True),
        }

    if tool_name == "evaluate_commute":
        return {
            "tool": tool_name,
            "_async_pending": True,
            "arguments": request.model_dump(mode="json", exclude_none=True),
        }

    # ---------------------------------------------------------------
    # Nearby amenities (async – returns a deferred marker)
    # ---------------------------------------------------------------
    if tool_name == "nearby_amenities":
        from backend import config as app_config

        if (
            not getattr(app_config, "LOCATION_INTELLIGENCE_ENABLED", False)
            and not request.location
            and not request.project_name
            and not request.property_reference
        ):
            return {
                "tool": tool_name,
                "error": "validation",
                "message": "location is required",
            }
        return {
            "tool": tool_name,
            "_async_pending": True,
            "location": request.location,
            "project_name": request.project_name,
            "city": request.city,
            "property_reference": request.property_reference,
            "categories": request.categories,
            "radius": request.radius,
            "limit": request.limit,
            "use_context": request.use_context,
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
        if not allow_internal_pagination:
            request = request.model_copy(
                update={
                    "offset": 0,
                    "limit": explicit_limit or DEFAULT_DEMO_PAGE_SIZE,
                    "skip_requirement_sync": None,
                }
            )
        _sync_requirements_from_search(session, conversation_id, request)
        # Sync explicit non-exploratory advanced filters into temp_requirements["advanced_filters"]
        if conversation_id is not None and not getattr(request, "exploratory", False):
            conv_obj = session.get(Conversation, conversation_id)
            if conv_obj is not None:
                temp_reqs = dict(conv_obj.temp_requirements or {})
                saved_adv = dict(temp_reqs.get("advanced_filters") or {})
                adv_changed = False
                for ak in (
                    "furnishing",
                    "min_bathrooms",
                    "min_balconies",
                    "min_carpet_area_sqft",
                    "min_super_area_sqft",
                    "floor_preference",
                    "parking_required",
                    "facing",
                    "transaction_type",
                ):
                    if ak in request.model_fields_set:
                        val = getattr(request, ak, None)
                        if val is not None:
                            saved_adv[ak] = str(val) if ak in {"min_carpet_area_sqft", "min_super_area_sqft"} else val
                            adv_changed = True
                if adv_changed:
                    temp_reqs["advanced_filters"] = saved_adv
                    conv_obj.temp_requirements = temp_reqs
                    session.flush()
        request, applied_defaults = _apply_saved_requirements(
            session, conversation_id, request
        )
        # Apply persisted advanced_filters from conversation.temp_requirements unless overridden
        if conversation_id is not None:
            conv_obj = session.get(Conversation, conversation_id)
            if conv_obj is not None and isinstance(conv_obj.temp_requirements, dict):
                adv = conv_obj.temp_requirements.get("advanced_filters")
                if isinstance(adv, dict):
                    adv_updates = {}
                    for ak, av in adv.items():
                        if ak not in request.model_fields_set and hasattr(request, ak) and getattr(request, ak, None) is None:
                            adv_updates[ak] = av
                    if adv_updates:
                        request = request.model_copy(update=adv_updates)

        telemetry = ExecutionTelemetryRecorder()
        t_search = _time.perf_counter()
        total, results = service.search(
            location=request.location,
            property_type=request.property_type,
            configuration=request.configuration,
            min_price=request.min_budget,
            max_price=request.max_budget,
            possession_before=request.possession_before,
            availability=request.availability,
            sort=request.sort,
            limit=request.limit,
            offset=request.offset,
            alias_property_types=True,
            furnishing=request.furnishing,
            min_bathrooms=request.min_bathrooms,
            min_balconies=request.min_balconies,
            min_carpet_area_sqft=request.min_carpet_area_sqft,
            max_carpet_area_sqft=request.max_carpet_area_sqft,
            min_super_area_sqft=request.min_super_area_sqft,
            max_super_area_sqft=request.max_super_area_sqft,
            floor_preference=request.floor_preference,
            parking_required=request.parking_required,
            min_parking_count=request.min_parking_count,
            facing=request.facing,
            ownership=request.ownership,
            transaction_type=request.transaction_type,
            historical_possession_status=request.historical_possession_status,
            project_name=request.project_name,
            group_duplicates=bool(request.group_duplicates),
        )
        telemetry.record(
            "filtering",
            "ok",
            started_at=t_search,
            verified_requests=0,
            metadata={"total": total, "grouped": bool(request.group_duplicates)},
        )
        t_hyd = _time.perf_counter()
        enrich_map, group_map = PropertySearchService.hydrate_enrichment_and_groups(
            session, results
        )
        telemetry.record(
            "duplicate_handling" if request.group_duplicates else "normalization",
            "ok",
            started_at=t_hyd,
            verified_requests=0,
            metadata={"hydrated": len(results)},
        )
        original_returned_count = len(results)
        items = [orm_to_property_item(prop) for prop in results]
        saved_snapshot: Dict[str, Any] = {}
        if conversation_id is not None:
            conv_obj = session.get(Conversation, conversation_id)
            if conv_obj is not None and isinstance(conv_obj.temp_requirements, dict):
                saved_snapshot = dict(conv_obj.temp_requirements)
        effective_criteria = request.model_dump(
            mode="json",
            include=set(_SAVED_REQUIREMENT_FIELDS) | {
                "furnishing",
                "min_bathrooms",
                "min_balconies",
                "min_carpet_area_sqft",
                "min_super_area_sqft",
                "floor_preference",
                "parking_required",
                "facing",
                "transaction_type",
                "group_duplicates",
            },
            exclude_none=True,
        )
        has_more = bool(items) and (request.offset + len(items)) < total
        def _enrich_item_dict(item_obj: Any) -> Dict[str, Any]:
            base_dict = item_obj.model_dump(mode="json")
            enr = enrich_map.get(item_obj.property_id)
            grp = group_map.get(item_obj.property_id)
            if enr is not None:
                prov = enr.field_provenance or {}
                enriched_fields = {
                    "normalized_title": enr.normalized_title if prov.get("normalized_title") == "VALID" else None,
                    "locality": enr.locality if prov.get("locality") == "VALID" else None,
                    "sub_locality": enr.sub_locality if prov.get("sub_locality") == "VALID" else None,
                    "project_name_normalized": enr.project_name_normalized if prov.get("project_name") == "VALID" else None,
                    "furnishing": enr.furnishing if prov.get("furnishing") == "VALID" else None,
                    "bathrooms": enr.bathrooms if prov.get("bathrooms") == "VALID" else None,
                    "balconies": enr.balconies if prov.get("balconies") == "VALID" else None,
                    "floor_number": enr.floor_number if prov.get("floor") == "VALID" else None,
                    "total_floors": enr.total_floors if prov.get("floor") == "VALID" else None,
                    "carpet_area_sqft": float(enr.carpet_area_sqft) if enr.carpet_area_sqft is not None and prov.get("carpet_area") == "VALID" else None,
                    "super_area_sqft": float(enr.super_area_sqft) if enr.super_area_sqft is not None and prov.get("super_area") == "VALID" else None,
                    "parking_count": enr.parking_count if prov.get("parking") == "VALID" else None,
                    "parking_type": enr.parking_type if prov.get("parking") == "VALID" else None,
                    "facing": enr.facing if prov.get("facing") == "VALID" else None,
                    "ownership": enr.ownership if prov.get("ownership") == "VALID" else None,
                    "transaction_type": enr.transaction_type if prov.get("transaction_type") == "VALID" else None,
                    "historical_possession_status": enr.historical_possession_status if prov.get("historical_possession_status") == "VALID" else None,
                    "overlooking": enr.overlooking if prov.get("overlooking") == "VALID" else None,
                    "historical_rate_per_sqft": float(enr.historical_rate_per_sqft) if enr.historical_rate_per_sqft is not None and prov.get("historical_rate_per_sqft") == "VALID" else None,
                    "road_or_street": enr.road_or_street if prov.get("road_or_street") == "VALID" else None,
                    "sector": enr.sector if prov.get("sector") == "VALID" else None,
                    "phase": enr.phase if prov.get("phase") == "VALID" else None,
                    "block": enr.block if prov.get("block") == "VALID" else None,
                    "layout": enr.layout if prov.get("layout") == "VALID" else None,
                    "pin_code": enr.pin_code if prov.get("pin_code") == "VALID" else None,
                    "nearby_landmarks": list(enr.nearby_landmarks) if isinstance(enr.nearby_landmarks, list) and prov.get("nearby_landmarks") == "VALID" else None,
                    "price_conflict_status": enr.price_conflict_status,
                    "validation_warnings": list(enr.validation_warnings or []) if enr.validation_warnings else None,
                }
                for ek, ev in enriched_fields.items():
                    if ev is not None:
                        base_dict[ek] = ev
            if grp is not None:
                base_dict["duplicate_group"] = grp
            base_dict["match"] = build_match_summary(
                item_obj,
                location=request.location,
                property_type=request.property_type,
                configuration=request.configuration,
                min_budget=request.min_budget,
                max_budget=request.max_budget,
                possession_before=request.possession_before,
                availability=request.availability,
            )
            return base_dict

        response: Dict[str, Any] = {
            "tool": tool_name,
            "total": total,
            "items": [_enrich_item_dict(item) for item in items],
            "applied_defaults": applied_defaults,
            "pagination": {
                "mode": "demo",
                "effective_criteria": effective_criteria,
                "offset": request.offset,
                "limit": request.limit,
                "sort": request.sort,
                "total": total,
                "returned_count": len(items),
                "original_listing_count": original_returned_count,
                "grouped_result_count": len(items),
                "grouped": bool(request.group_duplicates),
                "returned_property_ids": [item.property_id for item in items],
                "has_more": has_more,
                "exploratory": bool(request.exploratory),
                "saved_requirements_snapshot": saved_snapshot,
            },
            "_telemetry": telemetry.to_list(),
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
    enrich_map, group_map = PropertySearchService.hydrate_enrichment_and_groups(
        session, [prop]
    )
    detail = orm_to_property_item(prop, schema_cls=PropertyDetailResponse)
    detail_dict = detail.model_dump(mode="json")
    enr = enrich_map.get(detail.property_id)
    grp = group_map.get(detail.property_id)
    if enr is not None:
        prov = enr.field_provenance or {}
        enriched_fields = {
            "normalized_title": enr.normalized_title if prov.get("normalized_title") == "VALID" else None,
            "locality": enr.locality if prov.get("locality") == "VALID" else None,
            "sub_locality": enr.sub_locality if prov.get("sub_locality") == "VALID" else None,
            "project_name_normalized": enr.project_name_normalized if prov.get("project_name") == "VALID" else None,
            "furnishing": enr.furnishing if prov.get("furnishing") == "VALID" else None,
            "bathrooms": enr.bathrooms if prov.get("bathrooms") == "VALID" else None,
            "balconies": enr.balconies if prov.get("balconies") == "VALID" else None,
            "floor_number": enr.floor_number if prov.get("floor") == "VALID" else None,
            "total_floors": enr.total_floors if prov.get("floor") == "VALID" else None,
            "carpet_area_sqft": float(enr.carpet_area_sqft) if enr.carpet_area_sqft is not None and prov.get("carpet_area") == "VALID" else None,
            "super_area_sqft": float(enr.super_area_sqft) if enr.super_area_sqft is not None and prov.get("super_area") == "VALID" else None,
            "parking_count": enr.parking_count if prov.get("parking") == "VALID" else None,
            "parking_type": enr.parking_type if prov.get("parking") == "VALID" else None,
            "facing": enr.facing if prov.get("facing") == "VALID" else None,
            "ownership": enr.ownership if prov.get("ownership") == "VALID" else None,
            "transaction_type": enr.transaction_type if prov.get("transaction_type") == "VALID" else None,
            "historical_possession_status": enr.historical_possession_status if prov.get("historical_possession_status") == "VALID" else None,
            "overlooking": enr.overlooking if prov.get("overlooking") == "VALID" else None,
            "historical_rate_per_sqft": float(enr.historical_rate_per_sqft) if enr.historical_rate_per_sqft is not None and prov.get("historical_rate_per_sqft") == "VALID" else None,
            "road_or_street": enr.road_or_street if prov.get("road_or_street") == "VALID" else None,
            "sector": enr.sector if prov.get("sector") == "VALID" else None,
            "phase": enr.phase if prov.get("phase") == "VALID" else None,
            "block": enr.block if prov.get("block") == "VALID" else None,
            "layout": enr.layout if prov.get("layout") == "VALID" else None,
            "pin_code": enr.pin_code if prov.get("pin_code") == "VALID" else None,
            "nearby_landmarks": list(enr.nearby_landmarks) if isinstance(enr.nearby_landmarks, list) and prov.get("nearby_landmarks") == "VALID" else None,
            "price_conflict_status": enr.price_conflict_status,
            "validation_warnings": list(enr.validation_warnings or []) if enr.validation_warnings else None,
        }
        for ek, ev in enriched_fields.items():
            if ev is not None:
                detail_dict[ek] = ev
    if grp is not None:
        detail_dict["duplicate_group"] = grp
    return {"tool": tool_name, "property": detail_dict}


# ---------------------------------------------------------------
# Async executor for tools that need async I/O (Mappls nearby)
# ---------------------------------------------------------------

async def execute_nearby_amenities(
    location: Optional[str] = None,
    categories: list[str] | None = None,
    radius: int = 3000,
    *,
    project_name: Optional[str] = None,
    city: Optional[str] = None,
    property_reference: Optional[str] = None,
    limit: int = 5,
    use_context: bool = True,
    session: Optional[Session] = None,
    conversation_id: Optional[int] = None,
    session_id: Optional[str] = None,
    location_service: Optional[Any] = None,
) -> Dict[str, Any]:
    """Run the nearby_amenities tool via Geoapify location intelligence or legacy Mappls."""
    from backend import config as app_config

    if location_service is not None or getattr(app_config, "LOCATION_INTELLIGENCE_ENABLED", False):
        return await _execute_location_intelligence_amenities(
            location=location,
            categories=categories,
            radius=radius,
            project_name=project_name,
            city=city,
            property_reference=property_reference,
            limit=limit,
            use_context=use_context,
            session=session,
            conversation_id=conversation_id,
            session_id=session_id,
            location_service=location_service,
        )

    if not location:
        return {
            "tool": "nearby_amenities",
            "error": "disabled",
            "message": "Location intelligence is currently disabled.",
        }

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


async def _execute_location_intelligence_amenities(
    *,
    location: Optional[str] = None,
    categories: list[str] | None = None,
    radius: int = 3000,
    project_name: Optional[str] = None,
    city: Optional[str] = None,
    property_reference: Optional[str] = None,
    limit: int = 5,
    use_context: bool = True,
    session: Optional[Session] = None,
    conversation_id: Optional[int] = None,
    session_id: Optional[str] = None,
    location_service: Optional[Any] = None,
) -> Dict[str, Any]:
    """Execute nearby_amenities via provider-independent LocationIntelligenceService."""
    svc = location_service or get_location_service()
    if not getattr(svc, "is_enabled", getattr(svc, "_enabled", True)):
        return {
            "tool": "nearby_amenities",
            "error": "disabled",
            "message": "Nearby location intelligence is currently disabled.",
        }

    # Normalize categories before any upstream geocoding call.
    raw_categories = [c for c in (categories or []) if isinstance(c, str) and c.strip()]
    if not raw_categories:
        raw_categories = ["hospitals", "schools", "metro_stations"]

    normalized_specs = []
    seen_canon: set[str] = set()
    for raw_cat in raw_categories:
        try:
            spec = normalize_amenity_category(raw_cat)
        except UnsupportedAmenityCategoryError:
            return {
                "tool": "nearby_amenities",
                "error": "unsupported_category",
                "category": raw_cat.strip(),
                "message": f"I don't support searching for '{raw_cat.strip()}' right now.",
            }
        if spec.canonical not in seen_canon:
            seen_canon.add(spec.canonical)
            normalized_specs.append(spec)

    requested_radius = int(radius or 3000)
    effective_radius = max(100, min(requested_radius, 10000))
    effective_limit = max(1, min(int(limit or 5), 10))
    conv_budget_id = session_id or (str(conversation_id) if conversation_id is not None else None)

    prior_ctx = (
        get_location_context(session, conversation_id)
        if (session is not None and conversation_id is not None)
        else None
    )
    expected_city = prior_ctx.get("city") if isinstance(prior_ctx, dict) else None

    origin = None
    resolution = None
    property_meta: Optional[dict[str, Any]] = None
    query_label = (project_name or location or "").strip()

    try:
        if property_reference:
            ev = resolve_property_location_evidence(
                session,
                conversation_id,
                property_reference=property_reference,
                expected_city=expected_city,
            )
            ev_status = ev.get("status")
            property_meta = ev.get("property")
            if ev_status in {
                "no_properties",
                "out_of_range",
                "ambiguous_reference",
                "insufficient_evidence",
                "property_not_in_conversation",
            }:
                out: Dict[str, Any] = {
                    "tool": "nearby_amenities",
                    "error": ev_status,
                    "message": ev.get("reason") or "Unable to resolve property location.",
                }
                if ev.get("candidates"):
                    out["candidates"] = ev["candidates"]
                if property_meta:
                    out["property"] = property_meta
                if ev_status == "insufficient_evidence":
                    fb_loc = get_associated_search_locality(session, conversation_id)
                    if fb_loc:
                        out["fallback_locality"] = fb_loc
                        out["requested_categories"] = [s.canonical for s in normalized_specs]
                        mark_locality_fallback_pending(
                            session,
                            conversation_id,
                            fallback_locality=fb_loc,
                            categories=[s.canonical for s in normalized_specs],
                            radius=effective_radius,
                            property_id=(property_meta or {}).get("property_id"),
                        )
                return out

            if ev_status == "direct_coords":
                origin = ev["origin"]
                query_label = origin.name or origin.formatted_address or "Selected property"
            elif ev_status == "project_query":
                query_label = ev["project_name"]
                resolution = await svc.resolve_project_address(
                    ev["project_name"],
                    locality=ev.get("locality"),
                    city=ev.get("expected_city"),
                    conversation_id=conv_budget_id,
                )
            elif ev_status in {"geocode_query", "locality_fallback"}:
                query_label = ev["query"]
                resolution = await svc.resolve_location(
                    ev["query"],
                    expected_city=ev.get("expected_city"),
                    expected_project_name=ev.get("expected_project_name"),
                    conversation_id=conv_budget_id,
                )
        elif project_name:
            query_label = ", ".join(p.strip() for p in (project_name, location, city) if p and p.strip())
            eff_proj_city = city or expected_city
            resolution = await svc.resolve_project_address(
                project_name.strip(),
                locality=location,
                city=eff_proj_city,
                conversation_id=conv_budget_id,
            )
        elif location:
            query_label = ", ".join(p.strip() for p in (location, city) if p and p.strip())
            resolution = await svc.resolve_location(
                query_label,
                expected_city=city,
                conversation_id=conv_budget_id,
            )
        elif use_context:
            if isinstance(prior_ctx, dict) and prior_ctx.get("status") == "pending_clarification":
                pending_q = prior_ctx.get("pending_query") or "your previous location"
                return {
                    "tool": "nearby_amenities",
                    "error": "pending_clarification",
                    "message": (
                        f"I couldn't verify '{pending_q}' earlier. Could you share a clearer "
                        "locality, phase, landmark, or city before I check nearby amenities?"
                    ),
                }
            origin = origin_from_location_context(prior_ctx)
            if origin is None:
                return {
                    "tool": "nearby_amenities",
                    "error": "missing_location",
                    "message": (
                        "Please tell me which locality, landmark, project, or "
                        "property you would like me to check nearby amenities for."
                    ),
                }
            query_label = (
                (prior_ctx or {}).get("query")
                or origin.name
                or origin.formatted_address
                or "Selected location"
            )
        else:
            return {
                "tool": "nearby_amenities",
                "error": "missing_location",
                "message": "Please specify a locality, project, or property.",
            }

        if resolution is not None:
            if resolution.status == ResolutionStatus.AMBIGUOUS:
                if location or project_name:
                    mark_location_context_pending(session, conversation_id, query_label)
                return {
                    "tool": "nearby_amenities",
                    "error": "ambiguous_location",
                    "message": resolution.reason or f"Multiple locations matched '{query_label}'.",
                    "candidates": [
                        {
                            "name": c.name,
                            "formatted_address": c.formatted_address,
                            "locality": c.locality,
                            "city": c.city,
                        }
                        for c in resolution.candidates[:4]
                    ],
                }
            if resolution.status == ResolutionStatus.UNRESOLVED:
                if location or project_name:
                    mark_location_context_pending(session, conversation_id, query_label)
                if resolution.reason == "project_downgrade_requires_confirmation":
                    return {
                        "tool": "nearby_amenities",
                        "error": "project_downgrade_requires_confirmation",
                        "message": (
                            f"I could not verify exact project-level coordinates for '{project_name or query_label}'. "
                            "Would you like me to check nearby amenities for the surrounding locality instead?"
                        ),
                    }
                return {
                    "tool": "nearby_amenities",
                    "error": "unresolved_location",
                    "message": resolution.reason or f"I could not verify '{query_label}'. Please share a more specific locality or landmark.",
                }
            if resolution.status == ResolutionStatus.DISABLED:
                return {
                    "tool": "nearby_amenities",
                    "error": "disabled",
                    "message": resolution.reason or "Location intelligence is currently disabled.",
                }
            if resolution.status == ResolutionStatus.ERROR:
                return {
                    "tool": "nearby_amenities",
                    "error": "provider_error",
                    "message": redact_secrets(resolution.reason or "Location lookup failed."),
                }
            origin = resolution.selected
            if origin is None or not origin.has_coordinates:
                if location or project_name:
                    mark_location_context_pending(session, conversation_id, query_label)
                return {
                    "tool": "nearby_amenities",
                    "error": "unresolved_location",
                    "message": f"I could not verify exact coordinates for '{query_label}'.",
                }
            if origin.precision == LocationPrecision.CITY:
                if location or project_name:
                    mark_location_context_pending(session, conversation_id, query_label)
                return {
                    "tool": "nearby_amenities",
                    "error": "city_only_location",
                    "message": (
                        f"'{query_label}' only resolves to the city level. Please share a "
                        "specific locality, landmark, or project name for nearby amenities."
                    ),
                }

        amenities: Dict[str, Any] = {}
        failed_categories: list[str] = []
        last_error_code = "provider_error"
        last_error_msg = "Nearby amenity lookup failed."

        for spec in normalized_specs:
            try:
                nearby_res = await svc.nearby_facilities(
                    origin,
                    category=spec.canonical,
                    radius_meters=effective_radius,
                    limit=effective_limit,
                    conversation_id=conv_budget_id,
                )
            except LocationBudgetExceededError as exc:
                last_error_code = "budget_exceeded"
                last_error_msg = str(exc)
                failed_categories.append(spec.canonical)
                amenities[spec.canonical] = {
                    "display_label": spec.display_label,
                    "error": "budget_exceeded",
                    "message": last_error_msg,
                }
                break
            except LocationRateLimitError:
                last_error_code = "rate_limited"
                last_error_msg = "Location service rate limit reached. Please try again shortly."
                failed_categories.append(spec.canonical)
                amenities[spec.canonical] = {
                    "display_label": spec.display_label,
                    "error": "rate_limited",
                    "message": last_error_msg,
                }
            except LocationTimeoutError:
                last_error_code = "timeout"
                last_error_msg = "Location lookup timed out."
                failed_categories.append(spec.canonical)
                amenities[spec.canonical] = {
                    "display_label": spec.display_label,
                    "error": "timeout",
                    "message": last_error_msg,
                }
            except LocationIntelligenceError as exc:
                last_error_code = "provider_error"
                last_error_msg = redact_secrets(str(exc)) or "Nearby lookup failed."
                failed_categories.append(spec.canonical)
                amenities[spec.canonical] = {
                    "display_label": spec.display_label,
                    "error": "provider_error",
                    "message": last_error_msg,
                }
            else:
                if nearby_res.error:
                    failed_categories.append(spec.canonical)
                    amenities[spec.canonical] = {
                        "display_label": spec.display_label,
                        "error": "provider_error",
                        "message": redact_secrets(nearby_res.error),
                    }
                else:
                    amenities[spec.canonical] = {
                        "display_label": spec.display_label,
                        "geoapify_category": spec.geoapify_category,
                        "places": [
                            {
                                "name": p.name,
                                "category": p.category or spec.display_label,
                                "address": p.address,
                                "distance_meters": p.distance_meters,
                                "latitude": p.latitude,
                                "longitude": p.longitude,
                                "provider": p.provider or nearby_res.provider,
                            }
                            for p in nearby_res.places
                        ],
                    }

        success_count = sum(
            1 for v in amenities.values() if isinstance(v, dict) and not v.get("error")
        )
        if success_count == 0 and failed_categories:
            return {
                "tool": "nearby_amenities",
                "error": last_error_code,
                "message": last_error_msg,
                "failed_categories": failed_categories,
            }

        if session is not None and conversation_id is not None:
            ctx_payload = build_location_context_payload(
                query=query_label,
                origin=origin,
                categories=[s.canonical for s in normalized_specs],
                radius=effective_radius,
                property_reference=property_reference,
                property_id=(property_meta or {}).get("property_id") if property_meta else None,
                property_title=(property_meta or {}).get("title") if property_meta else None,
                project_name=project_name or ((property_meta or {}).get("project_name") if property_meta else None),
            )
            save_location_context(session, conversation_id, ctx_payload)

        response: Dict[str, Any] = {
            "tool": "nearby_amenities",
            "location": query_label,
            "origin": {
                "name": origin.name or query_label,
                "formatted_address": origin.formatted_address,
                "city": origin.city,
                "locality": origin.locality,
                "latitude": origin.latitude,
                "longitude": origin.longitude,
                "precision": origin.precision.value,
                "provider": origin.provider or "geoapify",
            },
            "origin_precision": origin.precision.value,
            "distance_type": DistanceType.STRAIGHT_LINE_PROXIMITY.value,
            "provider": origin.provider or "geoapify",
            "radius_meters": effective_radius,
            "limit": effective_limit,
            "amenities": amenities,
        }
        if property_meta:
            response["property"] = property_meta
        if failed_categories:
            response["failed_categories"] = failed_categories
        if effective_radius != requested_radius:
            response["radius_note"] = (
                f"Requested radius {requested_radius} m was adjusted to "
                f"{effective_radius} m (supported range is 100-10000 m)."
            )
        return response

    except LocationDisabledError:
        return {
            "tool": "nearby_amenities",
            "error": "missing_api_key",
            "message": "Nearby location service is not configured right now.",
        }
    except LocationBudgetExceededError as exc:
        return {
            "tool": "nearby_amenities",
            "error": "budget_exceeded",
            "message": str(exc),
        }
    except LocationRateLimitError:
        return {
            "tool": "nearby_amenities",
            "error": "rate_limited",
            "message": "Location service rate limit reached. Please try again shortly.",
        }
    except LocationTimeoutError:
        return {
            "tool": "nearby_amenities",
            "error": "timeout",
            "message": "Location lookup timed out. Please try again.",
        }
    except LocationAuthError:
        return {
            "tool": "nearby_amenities",
            "error": "auth_error",
            "message": "Nearby location service is temporarily unavailable.",
        }
    except (LocationNetworkError, LocationResponseError, LocationIntelligenceError) as exc:
        logger.warning("Location intelligence error for '%s': %s", query_label, redact_secrets(str(exc)))
        return {
            "tool": "nearby_amenities",
            "error": "provider_error",
            "message": "Unable to complete the nearby location lookup right now.",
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


_SY_LOCALITY_CACHE = None
_SY_LOCALITY_TTLS = None


def _squareyards_locality_cache():
    global _SY_LOCALITY_CACHE, _SY_LOCALITY_TTLS
    from backend import config
    from backend.services.inventory.portal_adapters import LocalityCache

    ttls = (
        config.SQUAREYARDS_LOCALITY_CACHE_TTL_SECONDS,
        config.SQUAREYARDS_LOCALITY_NEGATIVE_TTL_SECONDS,
    )
    if _SY_LOCALITY_CACHE is None or _SY_LOCALITY_TTLS != ttls:
        _SY_LOCALITY_CACHE = LocalityCache(ttls[0], ttls[1])
        _SY_LOCALITY_TTLS = ttls
    return _SY_LOCALITY_CACHE


def _create_squareyards_provider():
    from backend import config
    from backend.services.inventory.portal_adapters import SquareYardsProvider

    return SquareYardsProvider(
        config.SCRAPPA_API_KEY,
        base_url=config.SQUAREYARDS_BASE_URL,
        timeout=config.APISH_TIMEOUT_SECONDS,
        locality_cache=_squareyards_locality_cache(),
        require_credit_scope=True,
    )


def _create_housing_provider():
    from backend import config
    from backend.services.inventory.portal_adapters import HousingComProvider

    return HousingComProvider(
        config.SCRAPPA_API_KEY,
        base_url=config.HOUSING_BASE_URL,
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
        "builtup_sqft": listing.get("builtup_sqft"),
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


def _live_evidence(listing: Mapping[str, Any]) -> Dict[str, Any]:
    """Exact provider-qualified identity and numeric price evidence for audit/rendering."""
    ref = listing.get("ref") or {}
    return {
        "source": ref.get("source"),
        "kind": ref.get("kind").value if hasattr(ref.get("kind"), "value") else ref.get("kind"),
        "external_id": ref.get("external_id"),
        "price": str(listing["price"]) if listing.get("price") is not None else None,
        "price_max": str(listing["price_max"]) if listing.get("price_max") is not None else None,
        "currency": listing.get("currency"),
        "purpose": listing.get("purpose"),
        "cached": listing.get("cached"),
    }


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
        HOUSING_LABEL,
        HOUSING_SOURCE,
        MAGICBRICKS_LABEL,
        MAGICBRICKS_SOURCE,
        NOBROKER_LABEL,
        NOBROKER_SOURCE,
        SQUAREYARDS_LABEL,
        SQUAREYARDS_SOURCE,
    )

    labels = {
        HOUSING_SOURCE: HOUSING_LABEL,
        MAGICBRICKS_SOURCE: MAGICBRICKS_LABEL,
        NOBROKER_SOURCE: NOBROKER_LABEL,
        SQUAREYARDS_SOURCE: SQUAREYARDS_LABEL,
    }
    listings = (data.get("result") or {}).get("listings") or []
    for listing in listings:
        if isinstance(listing, Mapping) and listing.get("source_label"):
            return str(listing["source_label"])
    return labels.get(str(data.get("source") or ""), APISH_SOURCE_LABEL)


def _listing_identity_from_dict(listing: Mapping[str, Any]) -> tuple[str, str, str]:
    ref = listing.get("ref") or {}
    kind = ref.get("kind")
    kind_str = kind.value if hasattr(kind, "value") else str(kind or "property")
    return (
        str(ref.get("source") or listing.get("source") or ""),
        kind_str,
        str(ref.get("external_id") or ""),
    )


def _listing_identity_from_obj(listing: Any) -> tuple[str, str, str]:
    ref = getattr(listing, "ref", None)
    if ref is None:
        return ("", "property", "")
    kind = getattr(ref, "kind", None)
    kind_str = kind.value if hasattr(kind, "value") else str(kind or "property")
    return (
        str(getattr(ref, "source", "") or ""),
        kind_str,
        str(getattr(ref, "external_id", "") or ""),
    )


def format_live_outcome(
    outcome: Any,
    applied_defaults: Optional[Dict[str, Any]] = None,
    *,
    exclude_identities: Optional[set[tuple[str, str, str]]] = None,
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
    raw_listings = result.get("listings") or []
    listings = (
        [l for l in raw_listings if _listing_identity_from_dict(l) not in exclude_identities]
        if exclude_identities
        else raw_listings
    )
    items = [_live_item(listing) for listing in listings[:MAX_LIVE_ITEMS]]
    evidence = [_live_evidence(listing) for listing in listings[:MAX_LIVE_ITEMS]]
    response.update(
        {
            "total": len(listings),
            "shown": len(items),
            "items": items,
            "_evidence": evidence,
            "all_duplicates": bool(raw_listings and not listings),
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
    exclude_identities: Optional[set[tuple[str, str, str]]] = None,
    provider_state: Optional[Dict[str, Any]] = None,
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
            exclude_identities=exclude_identities,
            provider_state=provider_state,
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
    return format_live_outcome(outcome, applied_defaults, exclude_identities=exclude_identities)


_PROVIDER_ERROR_PRIORITY = (
    ("credit_limit_reached", "live_credit_limit_reached"),
    ("failed", "live_search_failed"),
    ("invalid_request", "live_invalid_request"),
    ("duplicate_request", "live_duplicate_request"),
    ("not_configured", "live_not_configured"),
)


def format_multi_outcome(
    multi: Any,
    applied_defaults: Optional[Dict[str, Any]] = None,
    *,
    exclude_identities: Optional[set[tuple[str, str, str]]] = None,
) -> Dict[str, Any]:
    """The tool result for a search across several providers.

    Partial success is reported, not hidden: ``providers`` lists what every
    provider did, and ``partial`` is true when some failed or were skipped.
    """
    providers = []
    credits_this_search = 0
    credits_confirmed = 0
    credits_unconfirmed = 0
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
    unseen_listings: list[Any] = []
    for listing in multi.listings:
        if exclude_identities and _listing_identity_from_obj(listing) in exclude_identities:
            continue
        unseen_listings.append(listing)
        pkey = listing_provider.get((listing.source_label, listing.ref.external_id), "__other__")
        by_provider.setdefault(pkey, []).append(listing)

    for key, po in multi.outcomes.items():
        formatted = format_live_outcome(po.outcome, applied_defaults) if po.outcome else {}
        status = po.status
        statuses.append(status)
        entry: Dict[str, Any] = {"provider": key, "portal": po.portal, "status": status}
        if po.outcome and getattr(po.outcome, "served_from_cache", False):
            entry["served_from_cache"] = True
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
        credits_confirmed += provider_credits.get("confirmed_by_provider_this_search", 0) or 0
        credits_unconfirmed += provider_credits.get("counted_without_confirmation_this_search", 0) or 0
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

    from backend.services.inventory.service import _apply_checks, _jsonable

    items: list[Dict[str, Any]] = []
    evidence: list[Dict[str, Any]] = []
    for listing in selected:
        raw_dict = _jsonable(dataclasses.asdict(listing))
        item = _live_item(raw_dict)
        fetched_at = getattr(listing, "fetched_at", None)
        if fetched_at is not None:
            item["fetched_at"] = (
                fetched_at.isoformat() if hasattr(fetched_at, "isoformat") else str(fetched_at)
            )
        items.append(item)
        evidence.append(_live_evidence(raw_dict))

    credits_summary: Dict[str, Any] = {
        "used_this_search": credits_this_search,
        "confirmed_by_provider_this_search": credits_confirmed,
        "counted_without_confirmation_this_search": credits_unconfirmed,
        "used_in_conversation": used_in_conv,
        "limit_per_conversation": limit_per_conv,
    }
    if isinstance(limit_per_conv, int) and isinstance(used_in_conv, int):
        credits_summary["remaining"] = max(limit_per_conv - used_in_conv, 0)

    coverage = {
        "eligible": list(multi.outcomes.keys()),
        "selected": [
            k for k, po in multi.outcomes.items()
            if po.outcome is not None or po.skipped_reason is None
        ],
        "searched": [
            k for k, po in multi.outcomes.items()
            if po.outcome is not None
            and not getattr(po.outcome, "served_from_cache", False)
            and po.status in ("ok", "no_results", "failed", "invalid_request")
        ],
        "cache_served": [
            k for k, po in multi.outcomes.items()
            if po.outcome is not None and getattr(po.outcome, "served_from_cache", False)
        ],
        "skipped_budget": [
            k for k, po in multi.outcomes.items()
            if po.status == "credit_limit_reached"
        ],
        "skipped_exhausted": [
            k for k, po in multi.outcomes.items()
            if po.status in ("no_more_pages", "daily_limit_reached")
        ],
        "failed": [
            k for k, po in multi.outcomes.items()
            if po.status in ("failed", "not_configured", "invalid_request")
        ],
        "no_results": [
            k for k, po in multi.outcomes.items() if po.status == "no_results"
        ],
        "returned_results": [
            k for k, po in multi.outcomes.items() if po.status == "ok"
        ],
    }

    response: Dict[str, Any] = {
        "tool": "search_live_properties",
        "inventory": "live",
        "multi_provider": True,
        "fallback_used": False,
        "providers": providers,
        "coverage": coverage,
        "applied_defaults": applied_defaults or {},
        "credits": credits_summary,
        "also_listed_on": [
            {
                "listing_id": g.primary.ref.external_id,
                "source": g.primary.source_label,
                "primary_identity": [g.primary.ref.source, g.primary.ref.kind.value, g.primary.ref.external_id],
                "others": [
                    {
                        "source": o.source_label,
                        "url": o.url,
                        "identity": [o.ref.source, o.ref.kind.value, o.ref.external_id],
                    }
                    for o in g.others
                ],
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
        response.update(
            {
                "total": len(unseen_listings),
                "shown": len(items),
                "items": items,
                "_evidence": evidence,
            }
        )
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
        response.update(
            {
                "total": 0,
                "shown": 0,
                "items": [],
                "all_duplicates": bool(multi.listings and not unseen_listings),
            }
        )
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
    exclude_identities: Optional[set[tuple[str, str, str]]] = None,
    provider_state: Optional[Dict[str, Any]] = None,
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
            "housing": _create_housing_provider,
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
    skipped_providers: Optional[Dict[str, str]] = None
    if page > 1:
        if isinstance(provider_state, dict) and provider_state:
            skipped_providers = {}
            for k, st in provider_state.items():
                if not isinstance(st, dict):
                    continue
                if st.get("exhausted") is True:
                    skipped_providers[k] = "no_more_pages"
                elif st.get("last_page") is None:
                    # A provider that never successfully retrieved page 1 must not advance to page 2.
                    skipped_providers[k] = "page_one_not_retrieved"
        else:
            skipped_providers = _page_one_exhausted_providers(session, conversation_id)
    try:
        multi = await search.search(
            str(conversation_id),
            SearchCriteria(**criteria),
            request_id=request_id or uuid.uuid4().hex,
            skipped_providers=skipped_providers or None,
        )
    finally:
        for provider in providers.values():
            close = getattr(provider, "close", None)
            if close is not None:
                await close()
    return format_multi_outcome(
        multi,
        applied_defaults,
        exclude_identities=exclude_identities,
    )


def continue_from_live_cache(
    *,
    session: Session,
    conversation_id: int,
    criteria: Dict[str, Any],
    provider_state: Dict[str, Any],
    displayed_identities: set[tuple[str, str, str]],
    applied_defaults: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """Return up to MAX_LIVE_ITEMS unseen normalized listings from LiveResultCache with 0 credits."""
    from backend import config
    from backend.services.inventory import SearchCriteria
    from backend.services.inventory.dedup import group_across_sources
    from backend.services.inventory.normalize import APISH_SOURCE
    from backend.services.inventory.portal_adapters import (
        HOUSING_SOURCE,
        MAGICBRICKS_SOURCE,
        NOBROKER_SOURCE,
        SQUAREYARDS_SOURCE,
    )
    from backend.services.inventory.provider_registry import PROVIDER_SPECS, enabled_keys
    from backend.services.inventory.result_cache import cache_key
    from backend.services.inventory.service import _apply_checks, _jsonable
    from backend.services.inventory.sql_ledger import SqlCreditLedger

    if config.LIVE_CREDITS_PER_CONVERSATION == 0:
        return None
    cache = _live_cache()
    if not cache.enabled:
        return None
    keys = enabled_keys()
    if not keys:
        return None

    source_map = {
        "99acres": APISH_SOURCE,
        "magicbricks": MAGICBRICKS_SOURCE,
        "nobroker": NOBROKER_SOURCE,
        "squareyards": SQUAREYARDS_SOURCE,
        "housing": HOUSING_SOURCE,
    }

    per_provider_cached: Dict[str, list[Any]] = {}
    all_cached_listings: list[Any] = []
    listing_provider: Dict[tuple[Any, Any], str] = {}
    cached_providers_meta: list[Dict[str, Any]] = []

    for key in keys:
        src_name = source_map.get(key)
        if not src_name:
            continue
        pst = provider_state.get(key) if isinstance(provider_state, dict) else None
        page_num = int((pst or {}).get("last_page") or 1)
        sc = SearchCriteria(**{**criteria, "page": page_num})
        hit = cache.get(cache_key(src_name, sc))
        if hit is None:
            continue
        provider_result, _age = hit
        if not provider_result or not provider_result.listings:
            continue
        per_provider_cached[key] = list(provider_result.listings)
        all_cached_listings.extend(provider_result.listings)
        for l in provider_result.listings:
            listing_provider[(l.source_label, l.ref.external_id)] = key
        cached_providers_meta.append(
            {
                "provider": key,
                "portal": PROVIDER_SPECS[key].portal if key in PROVIDER_SPECS else key,
                "status": "ok",
                "served_from_cache": True,
                "page": page_num,
                "more_pages_available": (pst or {}).get("more_pages_available"),
                "upstream_total": getattr(provider_result, "upstream_total", None),
            }
        )

    if not all_cached_listings:
        return None

    hard_crit = SearchCriteria(**{k: v for k, v in criteria.items() if k != "page"})
    all_cached_listings = [
        l for l in all_cached_listings if _apply_checks(l, hard_crit)[0] is not None
    ]
    if not all_cached_listings:
        return None

    deduped, duplicates = group_across_sources(all_cached_listings)
    unseen = [l for l in deduped if _listing_identity_from_obj(l) not in displayed_identities]
    if not unseen:
        return None

    by_provider: Dict[str, list[Any]] = {k: [] for k in keys}
    for l in unseen:
        pkey = listing_provider.get((l.source_label, l.ref.external_id), "__other__")
        by_provider.setdefault(pkey, []).append(l)

    selected: list[Any] = []
    buckets = [list(by_provider[k]) for k in keys if by_provider.get(k)]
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

    if not selected:
        return None

    items: list[Dict[str, Any]] = []
    evidence: list[Dict[str, Any]] = []
    fetched: list[str] = []
    for listing in selected:
        raw_dict = _jsonable(dataclasses.asdict(listing))
        item = _live_item(raw_dict)
        fetched_at = getattr(listing, "fetched_at", None)
        if fetched_at is not None:
            f_str = fetched_at.isoformat() if hasattr(fetched_at, "isoformat") else str(fetched_at)
            item["fetched_at"] = f_str
            fetched.append(f_str)
        items.append(item)
        evidence.append(_live_evidence(raw_dict))

    for p in cached_providers_meta:
        p["listings"] = len(by_provider.get(p["provider"], []))

    used_total = SqlCreditLedger(session).used(str(conversation_id))
    limit = config.LIVE_CREDITS_PER_CONVERSATION
    credits_summary: Dict[str, Any] = {
        "used_this_search": 0,
        "confirmed_by_provider_this_search": 0,
        "counted_without_confirmation_this_search": 0,
        "used_in_conversation": used_total,
        "limit_per_conversation": limit,
        "remaining": max(limit - used_total, 0),
    }

    cache_served_keys = [p["provider"] for p in cached_providers_meta]
    return {
        "tool": "search_live_properties",
        "inventory": "live",
        "multi_provider": len(keys) > 1,
        "fallback_used": False,
        "served_from_our_cache": True,
        "cache_continuation": True,
        "providers": cached_providers_meta,
        "coverage": {
            "eligible": list(keys),
            "selected": cache_served_keys,
            "searched": [],
            "cache_served": cache_served_keys,
            "skipped_budget": [],
            "skipped_exhausted": [],
            "failed": [],
            "no_results": [],
            "returned_results": cache_served_keys,
        },
        "applied_defaults": applied_defaults or {},
        "credits": credits_summary,
        "also_listed_on": [
            {
                "listing_id": g.primary.ref.external_id,
                "source": g.primary.source_label,
                "others": [{"source": o.source_label, "url": o.url} for o in g.others],
            }
            for g in duplicates
        ],
        "more_pages_available": any(bool(p.get("more_pages_available")) for p in cached_providers_meta),
        "total": len(unseen),
        "shown": len(items),
        "items": items,
        "_evidence": evidence,
        "fetched_at": min(fetched) if fetched else None,
        "remaining_cached_after_batch": max(len(unseen) - len(items), 0),
    }
