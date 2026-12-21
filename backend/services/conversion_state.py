# -*- coding: utf-8 -*-
"""Read-only conversion state reconstruction & typed structured customer actions."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re
import uuid
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from backend.models import (
    CallbackLivePropertyInterest,
    CallbackRequest,
    ConsentRecord,
    Conversation,
    Lead,
    LeadLivePropertyInterest,
    Message as MessageModel,
)
from backend.orchestrator.schemas import (
    CallbackSummary,
    ConsentStateSummary,
    CustomerActionRequest,
    CustomerActionResponse,
    CustomerConversionState,
    LeadSummary,
    LiveInterestSummary,
)
from backend.orchestrator.services.conversation import update_temp_requirements
from backend.orchestrator.services.live_property_memory import resolve_displayed_live_listings
from backend.orchestrator.services.message import add_message, add_tool_message
from backend.orchestrator.services.tool_executor import execute_tool
from backend.services.callbacks import OPEN_STATUSES, cancel_open_callbacks
from backend.services.lead_qualification import refresh_lead_qualification
from backend.services.qualification_values import (
    normalize_contact_preference,
    validate_contact_preference_consistency,
)
from backend.services.live_interest import (
    get_active_live_interests,
    link_callback_to_interests,
    save_live_interests,
    withdraw_live_interests,
)

_PLACEHOLDER_VALUES = frozenset({"none", "n/a", "na", "unknown", "nil", "test", "dummy", "asdf"})
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _mask_phone(phone: Optional[str]) -> Optional[str]:
    if not phone:
        return None
    s = str(phone).strip()
    digits = re.sub(r"\D", "", s)
    if len(digits) >= 4:
        return f"{'*' * max(len(digits) - 4, 2)}{digits[-4:]}"
    return "***"


def _mask_email(email: Optional[str]) -> Optional[str]:
    if not email:
        return None
    s = str(email).strip()
    if "@" not in s:
        return "***"
    local, domain = s.split("@", 1)
    head = local[0] if local else "*"
    return f"{head}***@{domain}"


def _mask_contact(val: Optional[str]) -> str:
    if not val:
        return "phone"
    s = str(val).strip()
    if "@" in s:
        return _mask_email(s) or "***"
    if len(re.sub(r"\D", "", s)) >= 6:
        return _mask_phone(s) or "***"
    return s


def _interest_to_summary(row: LeadLivePropertyInterest) -> LiveInterestSummary:
    return LiveInterestSummary(
        interest_id=row.interest_id,
        source=row.source,
        listing_kind=row.listing_kind,
        external_id=row.external_id,
        source_label=row.source_label,
        title=row.title,
        url=row.url,
        price=str(row.price) if row.price is not None else None,
        price_max=str(row.price_max) if row.price_max is not None else None,
        currency=row.currency,
        purpose=row.purpose,
        location=row.location,
        configuration=row.configuration,
        fetched_at=row.fetched_at,
        cached=row.cached,
        status="withdrawn" if row.status == "withdrawn" else "interested",
    )


def _format_ist_slot(preferred_date: Any, preferred_time: Any) -> str:
    """Format persisted YYYY-MM-DD and HH:MM values into readable IST text."""
    d_str = str(preferred_date or "").strip()
    t_str = str(preferred_time or "").strip()
    try:
        dt = datetime.strptime(f"{d_str} {t_str}", "%Y-%m-%d %H:%M")
        hour_12 = dt.hour % 12 or 12
        ampm = "AM" if dt.hour < 12 else "PM"
        return f"{dt.day} {dt.strftime('%B %Y')} at {hour_12}:{dt.strftime('%M')} {ampm} IST"
    except ValueError:
        return f"{d_str} at {t_str} IST".strip()


def _consent_status_from_rows(rows: list[ConsentRecord], consent_type: str) -> str:
    relevant = [r for r in rows if r.consent_type == consent_type]
    if not relevant:
        return "not_set"
    latest = relevant[-1]
    if latest.granted:
        return "granted"
    if any(r.granted for r in relevant[:-1]):
        return "revoked"
    return "refused"


def build_customer_conversion_state(db: Session, conv: Conversation) -> CustomerConversionState:
    """Reconstruct customer-visible conversion state from persisted ORM records."""
    req_pref = (conv.temp_requirements or {}).get("contact_preference") if isinstance(conv.temp_requirements, dict) else None
    lead_summary = LeadSummary(contact_preference=req_pref)
    if conv.lead_id is not None:
        lead = db.get(Lead, conv.lead_id)
        if lead is not None:
            lead_summary = LeadSummary(
                registered=True,
                customer_name=lead.customer_name,
                phone_masked=_mask_phone(lead.phone),
                email_masked=_mask_email(lead.email),
                contact_preference=lead.contact_preference or req_pref,
            )

    consent_rows = (
        db.query(ConsentRecord)
        .filter(ConsentRecord.conversation_id == conv.conversation_id)
        .order_by(ConsentRecord.recorded_at.asc(), ConsentRecord.consent_id.asc())
        .all()
    )
    consents = ConsentStateSummary(
        contact_storage=_consent_status_from_rows(consent_rows, "contact_storage"),
        callback_contact=_consent_status_from_rows(consent_rows, "callback_contact"),
        marketing_communications=_consent_status_from_rows(consent_rows, "marketing_communications"),
    )

    active_rows = get_active_live_interests(db, conv.conversation_id)
    active_interests = [_interest_to_summary(r) for r in active_rows]

    open_cb: Optional[CallbackSummary] = None
    history: list[CallbackSummary] = []
    if conv.lead_id is not None:
        cb_rows = (
            db.query(CallbackRequest)
            .filter(CallbackRequest.lead_id == conv.lead_id)
            .order_by(CallbackRequest.callback_id.desc())
            .all()
        )
        for cb in cb_rows:
            linked_rows = (
                db.query(LeadLivePropertyInterest)
                .join(
                    CallbackLivePropertyInterest,
                    CallbackLivePropertyInterest.interest_id == LeadLivePropertyInterest.interest_id,
                )
                .filter(CallbackLivePropertyInterest.callback_id == cb.callback_id)
                .order_by(LeadLivePropertyInterest.interest_id.asc())
                .all()
            )
            summary = CallbackSummary(
                callback_id=cb.callback_id,
                status=cb.status,
                preferred_date=cb.preferred_date,
                preferred_time=cb.preferred_time,
                timezone="Asia/Kolkata",
                preferred_contact_masked=_mask_contact(cb.preferred_contact),
                reason=cb.reason,
                associated_interests=[_interest_to_summary(r) for r in linked_rows],
            )
            if cb.status in OPEN_STATUSES and open_cb is None:
                open_cb = summary
            else:
                history.append(summary)

    return CustomerConversionState(
        lead=lead_summary,
        consents=consents,
        active_interests=active_interests,
        open_callback=open_cb,
        callback_history=history,
    )


def _next_turn_id(db: Session, conversation_id: int) -> int:
    max_turn = (
        db.query(func.max(MessageModel.turn_id))
        .filter(MessageModel.conversation_id == conversation_id)
        .scalar()
    )
    return int(max_turn or 0) + 1


def _payload_fingerprint(req: CustomerActionRequest) -> str:
    """One-way SHA-256 hash of normalized action payload (avoids storing raw PII)."""
    dumped = req.model_dump(mode="json", exclude={"idempotency_key"})
    canonical = json.dumps(dumped, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _record_action_audit(
    db: Session,
    conv: Conversation,
    *,
    action: str,
    tool_name: str,
    tool_result: dict[str, Any],
    confirm_text: str,
    idempotency_key: Optional[str],
    payload_hash: Optional[str] = None,
) -> None:
    turn_id = _next_turn_id(db, conv.conversation_id)
    args_dict: dict[str, Any] = {"ui_action": action}
    if idempotency_key:
        args_dict["idempotency_key"] = idempotency_key
    if payload_hash:
        args_dict["payload_hash"] = payload_hash
    add_tool_message(
        session=db,
        conversation_id=conv.conversation_id,
        turn_id=turn_id,
        content=json.dumps({"action": action, **tool_result}, default=str),
        tool_name=tool_name,
        tool_call_id=f"ui-{action}-{uuid.uuid4().hex[:8]}",
        tool_arguments=args_dict,
        tool_status="ok",
        tool_result=tool_result,
    )
    add_message(
        session=db,
        conversation_id=conv.conversation_id,
        turn_id=turn_id,
        content=confirm_text,
        role="assistant",
    )


def _check_idempotent_replay(db: Session, conv: Conversation, req: CustomerActionRequest, payload_hash: str) -> Optional[CustomerActionResponse]:
    if not req.idempotency_key:
        return None
    recent = (
        db.query(MessageModel)
        .filter(
            MessageModel.conversation_id == conv.conversation_id,
            MessageModel.role == "tool",
        )
        .order_by(MessageModel.message_id.desc())
        .limit(50)
        .all()
    )
    for row in recent:
        args = row.tool_arguments if isinstance(row.tool_arguments, dict) else {}
        if args.get("idempotency_key") == req.idempotency_key:
            if args.get("ui_action") != req.action or args.get("payload_hash") != payload_hash:
                raise HTTPException(
                    status_code=409,
                    detail="Idempotency key was already used for a different action or payload.",
                )
            return CustomerActionResponse(
                session_id=conv.external_session_id,
                action=req.action,
                status="noop",
                message="This action was already recorded.",
                conversion_state=build_customer_conversion_state(db, conv),
            )
    return None


def _validate_contact_inputs(req: CustomerActionRequest) -> None:
    if req.customer_name is not None:
        name = req.customer_name.strip()
        if not name or name.lower() in _PLACEHOLDER_VALUES:
            raise HTTPException(status_code=422, detail="Please enter a valid customer name.")
    if req.phone is not None:
        if "*" in req.phone:
            raise HTTPException(status_code=422, detail="Please enter a valid phone number.")
        digits = re.sub(r"\D", "", req.phone)
        if req.phone.strip().lower() in _PLACEHOLDER_VALUES or len(digits) < 6 or len(set(digits)) == 1:
            raise HTTPException(status_code=422, detail="Please enter a valid phone number.")
    if req.email is not None:
        em = req.email.strip()
        if "*" in em or em.lower() in _PLACEHOLDER_VALUES or not _EMAIL_RE.match(em):
            raise HTTPException(status_code=422, detail="Please enter a valid email address.")
    if req.contact_preference is not None and req.contact_preference.strip():
        try:
            normalize_contact_preference(req.contact_preference)
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail="Please select a supported contact preference (phone, email, whatsapp, or sms).",
            )
    if not any([
        req.customer_name and req.customer_name.strip(),
        req.phone and req.phone.strip(),
        req.email and req.email.strip(),
    ]):
        raise HTTPException(status_code=422, detail="Provide at least a name, phone number, or email address.")


def execute_customer_action(
    db: Session,
    conv: Conversation,
    req: CustomerActionRequest,
) -> CustomerActionResponse:
    """Execute one allowlisted structured customer action inside the caller's transaction."""
    payload_hash = _payload_fingerprint(req)
    replay = _check_idempotent_replay(db, conv, req, payload_hash)
    if replay is not None:
        return replay

    action = req.action

    if action == "save_interest":
        if not req.source or not req.listing_kind or not req.external_id:
            raise HTTPException(status_code=422, detail="Canonical source, listing_kind, and external_id are required.")
        memory = resolve_displayed_live_listings(db, conv.conversation_id)
        if not memory.displayed or memory.latest_was_empty_or_failed:
            raise HTTPException(status_code=409, detail="No active displayed live listings to save.")
        matched = None
        if req.position is not None:
            if req.position < 1 or req.position > len(memory.displayed):
                raise HTTPException(status_code=409, detail="Selected listing position is no longer current.")
            cand = memory.displayed[req.position - 1]
            c_src = str(cand.get("_canonical_source") or "").strip()
            c_kind = str(cand.get("listing_kind") or cand.get("kind") or "").strip()
            c_ext = str(cand.get("external_id") or cand.get("listing_id") or "").strip()
            if (c_src, c_kind, c_ext) != (req.source, req.listing_kind, req.external_id):
                raise HTTPException(status_code=409, detail="Listing identity does not match the current displayed position.")
            matched = cand
        else:
            hits = [
                cand for cand in memory.displayed
                if (
                    str(cand.get("_canonical_source") or "").strip(),
                    str(cand.get("listing_kind") or cand.get("kind") or "").strip(),
                    str(cand.get("external_id") or cand.get("listing_id") or "").strip(),
                ) == (req.source, req.listing_kind, req.external_id)
            ]
            if len(hits) != 1:
                raise HTTPException(status_code=404, detail="Listing not found in current conversation results.")
            matched = hits[0]

        res = save_live_interests(db, conv, [matched])
        if conv.lead_id is not None:
            refresh_lead_qualification(db, conv)
        msg = "Your interest in this property has been saved."
        _record_action_audit(
            db, conv, action=action, tool_name="live_property_interest",
            tool_result={"action": "save", "source": req.source, "listing_kind": req.listing_kind, "external_id": req.external_id},
            confirm_text=msg, idempotency_key=req.idempotency_key, payload_hash=payload_hash,
        )
        return CustomerActionResponse(
            session_id=conv.external_session_id,
            action=action,
            status="ok",
            message=msg,
            conversion_state=build_customer_conversion_state(db, conv),
        )

    if action == "withdraw_interest":
        if not req.source or not req.listing_kind or not req.external_id:
            raise HTTPException(status_code=422, detail="Canonical source, listing_kind, and external_id are required.")
        w_res = withdraw_live_interests(
            db,
            conv.conversation_id,
            [{"_canonical_source": req.source, "listing_kind": req.listing_kind, "external_id": req.external_id}],
        )
        if not w_res["withdrawn"]:
            raise HTTPException(status_code=404, detail="Active property interest not found for this conversation.")
        if conv.lead_id is not None:
            refresh_lead_qualification(db, conv)
        open_cbs = w_res.get("open_callback_ids") or []
        msg = (
            "Your interest has been withdrawn. Note: your open callback request remains active unless you reschedule or cancel it."
            if open_cbs
            else "Your interest has been withdrawn."
        )
        _record_action_audit(
            db, conv, action=action, tool_name="live_property_interest",
            tool_result={"action": "withdraw", "source": req.source, "listing_kind": req.listing_kind, "external_id": req.external_id, "open_callback_ids": open_cbs},
            confirm_text=msg, idempotency_key=req.idempotency_key, payload_hash=payload_hash,
        )
        return CustomerActionResponse(
            session_id=conv.external_session_id,
            action=action,
            status="ok",
            message=msg,
            conversion_state=build_customer_conversion_state(db, conv),
            open_callback_ids=open_cbs,
        )

    if action == "register_or_update_contact":
        consent_rows = (
            db.query(ConsentRecord)
            .filter(ConsentRecord.conversation_id == conv.conversation_id)
            .order_by(ConsentRecord.recorded_at.asc(), ConsentRecord.consent_id.asc())
            .all()
        )
        existing_storage_status = _consent_status_from_rows(consent_rows, "contact_storage")
        if req.contact_storage_consent is False:
            raise HTTPException(
                status_code=422,
                detail="Contact storage permission is required to save your personal contact details.",
            )
        if existing_storage_status != "granted" and req.contact_storage_consent is not True:
            raise HTTPException(
                status_code=422,
                detail="Please grant contact storage permission before saving your contact details.",
            )

        _validate_contact_inputs(req)

        existing_lead = db.get(Lead, conv.lead_id) if conv.lead_id is not None else None
        submitted_phone = req.phone.strip() if req.phone and req.phone.strip() else None
        submitted_email = req.email.strip() if req.email and req.email.strip() else None
        submitted_pref = req.contact_preference.strip() if req.contact_preference and req.contact_preference.strip() else None
        req_pref = (conv.temp_requirements or {}).get("contact_preference") if isinstance(conv.temp_requirements, dict) else None

        effective_phone = submitted_phone if submitted_phone is not None else (existing_lead.phone if existing_lead else None)
        effective_email = submitted_email if submitted_email is not None else (existing_lead.email if existing_lead else None)
        effective_pref = submitted_pref if submitted_pref is not None else ((existing_lead.contact_preference if existing_lead else None) or req_pref)

        pref_err = validate_contact_preference_consistency(effective_pref, effective_phone, effective_email)
        if pref_err is not None:
            raise HTTPException(status_code=422, detail=pref_err)

        payload: dict[str, Any] = {}
        if req.customer_name and req.customer_name.strip():
            payload["customer_name"] = req.customer_name.strip()
        if submitted_phone is not None:
            payload["phone"] = submitted_phone
        if submitted_email is not None:
            payload["email"] = submitted_email
        if req.contact_storage_consent is not None:
            payload["contact_storage_consent"] = req.contact_storage_consent
        out = execute_tool(db, "register_lead", payload, conversation_id=conv.conversation_id)
        if out.get("error"):
            raise HTTPException(status_code=422, detail=str(out.get("message") or out["error"]))
        if submitted_pref is not None:
            update_temp_requirements(
                db,
                conv.conversation_id,
                {**(conv.temp_requirements or {}), "contact_preference": submitted_pref},
            )
            if conv.lead_id is not None:
                lead_obj = db.get(Lead, conv.lead_id)
                if lead_obj is not None:
                    lead_obj.contact_preference = submitted_pref
                    db.flush()
        msg = "Your contact details have been saved."
        _record_action_audit(
            db, conv, action=action, tool_name="ui_customer_action",
            tool_result={"action": action},
            confirm_text=msg, idempotency_key=req.idempotency_key, payload_hash=payload_hash,
        )
        return CustomerActionResponse(
            session_id=conv.external_session_id,
            action=action,
            status="ok",
            message=msg,
            conversion_state=build_customer_conversion_state(db, conv),
        )

    if action in ("grant_consent", "revoke_consent"):
        if not req.consent_type:
            raise HTTPException(status_code=422, detail="consent_type is required.")
        if conv.lead_id is None:
            raise HTTPException(status_code=409, detail="Please save your contact details before updating permissions.")
        prev_rows = (
            db.query(ConsentRecord)
            .filter(
                ConsentRecord.conversation_id == conv.conversation_id,
                ConsentRecord.consent_type == req.consent_type,
            )
            .order_by(ConsentRecord.recorded_at.asc(), ConsentRecord.consent_id.asc())
            .all()
        )
        prev_status = _consent_status_from_rows(prev_rows, req.consent_type)
        granted = action == "grant_consent"
        out = execute_tool(
            db,
            "record_consent",
            {"consent_type": req.consent_type, "granted": granted},
            conversation_id=conv.conversation_id,
            incoming_message="",
        )
        if out.get("error"):
            raise HTTPException(status_code=422, detail=str(out.get("message") or out["error"]))
        cancelled_ids = out.get("cancelled_callback_ids") or []
        label_map = {
            "contact_storage": "contact storage",
            "callback_contact": "callback contact",
            "marketing_communications": "marketing communications",
        }
        c_label = label_map[req.consent_type]
        if granted:
            msg = f"Your {c_label} permission has been granted."
        elif cancelled_ids:
            msg = f"Your {c_label} permission has been withdrawn and your open callback request has been cancelled."
        elif prev_status == "granted":
            if req.consent_type == "contact_storage":
                msg = "Your contact storage permission has been withdrawn. Note: previously saved contact fields remain on record."
            else:
                msg = f"Your {c_label} permission has been withdrawn."
        elif prev_status in ("refused", "revoked"):
            msg = f"Your {c_label} permission remains declined."
        else:
            msg = f"You have declined {c_label}."
        _record_action_audit(
            db, conv, action=action, tool_name="ui_customer_action",
            tool_result={"action": action, "consent_type": req.consent_type, "granted": granted, "cancelled_callback_ids": cancelled_ids},
            confirm_text=msg, idempotency_key=req.idempotency_key, payload_hash=payload_hash,
        )
        return CustomerActionResponse(
            session_id=conv.external_session_id,
            action=action,
            status="ok",
            message=msg,
            conversion_state=build_customer_conversion_state(db, conv),
            open_callback_ids=cancelled_ids,
        )

    if action in ("request_callback", "reschedule_callback"):
        if req.timezone != "Asia/Kolkata":
            raise HTTPException(status_code=422, detail="Only Asia/Kolkata (IST) timezone is supported for callbacks.")
        if not req.preferred_contact or not req.preferred_date or not req.preferred_time or not req.reason:
            raise HTTPException(status_code=422, detail="preferred_contact, preferred_date, preferred_time, and reason are required.")
        if conv.lead_id is None:
            raise HTTPException(status_code=409, detail="Please save your contact details first.")

        if action == "reschedule_callback":
            open_cb = (
                db.query(CallbackRequest)
                .filter(CallbackRequest.lead_id == conv.lead_id, CallbackRequest.status.in_(OPEN_STATUSES))
                .first()
            )
            if open_cb is None:
                raise HTTPException(status_code=404, detail="No open callback request found to reschedule.")

        active_rows = get_active_live_interests(db, conv.conversation_id)
        cb_interest_ids: Optional[list[int]] = None
        replace_links = False

        if req.association_mode == "general":
            cb_interest_ids = []
            replace_links = True
        elif req.association_mode in ("replace", "add"):
            refs = req.interest_identities or []
            if not refs:
                raise HTTPException(status_code=422, detail="Select at least one saved property interest for this association mode.")
            by_key = {(r.source, r.listing_kind, r.external_id): r.interest_id for r in active_rows}
            resolved_ids: list[int] = []
            for ref in refs:
                iid = by_key.get((ref.source, ref.listing_kind, ref.external_id))
                if iid is None:
                    raise HTTPException(status_code=404, detail="Selected property interest is not active in this conversation.")
                if iid not in resolved_ids:
                    resolved_ids.append(iid)
            cb_interest_ids = resolved_ids
            replace_links = req.association_mode == "replace"
        else:
            # "preserve": for a brand new callback with multiple active interests and no selection, require explicit choice.
            existing_open = (
                db.query(CallbackRequest)
                .filter(CallbackRequest.lead_id == conv.lead_id, CallbackRequest.status.in_(OPEN_STATUSES))
                .first()
            )
            if existing_open is None:
                if req.interest_identities:
                    by_key = {(r.source, r.listing_kind, r.external_id): r.interest_id for r in active_rows}
                    cb_interest_ids = []
                    for ref in req.interest_identities:
                        iid = by_key.get((ref.source, ref.listing_kind, ref.external_id))
                        if iid is None:
                            raise HTTPException(status_code=404, detail="Selected property interest is not active in this conversation.")
                        if iid not in cb_interest_ids:
                            cb_interest_ids.append(iid)
                elif len(active_rows) > 1:
                    raise HTTPException(
                        status_code=409,
                        detail="Multiple saved interests exist. Please select which properties to associate or choose a general callback.",
                    )
                elif len(active_rows) == 1:
                    cb_interest_ids = [active_rows[0].interest_id]

        out = execute_tool(
            db,
            "create_callback_request",
            {
                "preferred_contact": req.preferred_contact,
                "preferred_date": req.preferred_date.isoformat(),
                "preferred_time": req.preferred_time,
                "reason": req.reason,
            },
            conversation_id=conv.conversation_id,
            enforce_future_slot=True,
            callback_interest_ids=cb_interest_ids,
            callback_interest_replace=replace_links,
        )
        if out.get("error"):
            err = out["error"]
            if err == "callback_consent_required":
                raise HTTPException(
                    status_code=409,
                    detail="Please grant Callback Contact permission before submitting a callback request.",
                )
            if err == "lead_required":
                raise HTTPException(status_code=409, detail="Please save your contact details first.")
            raise HTTPException(status_code=422, detail=str(out.get("message") or err))

        # Handle explicit association updates even if slot was identical ("duplicate" outcome)
        if out.get("outcome") == "duplicate" and cb_interest_ids is not None and (req.association_mode in ("replace", "add", "general")):
            cb_id = out["callback"]["callback_id"]
            cb_obj = db.get(CallbackRequest, cb_id)
            if cb_obj is not None:
                link_callback_to_interests(db, cb_obj, cb_interest_ids, replace=replace_links)

        cb_data = out.get("callback") or {}
        slot_text = _format_ist_slot(
            cb_data.get("preferred_date", req.preferred_date.isoformat()),
            cb_data.get("preferred_time", req.preferred_time),
        )
        outcome = out.get("outcome")
        if outcome == "duplicate":
            msg = f"You already have a pending callback request for {slot_text}. You can reschedule or cancel your existing request."
        elif outcome == "rescheduled" or action == "reschedule_callback":
            msg = f"Your callback request has been rescheduled to {slot_text}."
        else:
            msg = f"Your preferred callback request for {slot_text} has been recorded (not an externally confirmed call)."
        _record_action_audit(
            db, conv, action=action, tool_name="ui_customer_action",
            tool_result={"action": action, "callback_id": cb_data.get("callback_id"), "outcome": outcome},
            confirm_text=msg, idempotency_key=req.idempotency_key, payload_hash=payload_hash,
        )
        return CustomerActionResponse(
            session_id=conv.external_session_id,
            action=action,
            status="ok",
            message=msg,
            conversion_state=build_customer_conversion_state(db, conv),
        )

    if action == "cancel_callback":
        if conv.lead_id is None:
            raise HTTPException(status_code=404, detail="No open callback request found.")
        cancelled_ids = cancel_open_callbacks(db, conv.lead_id)
        if not cancelled_ids:
            raise HTTPException(status_code=404, detail="No open callback request found to cancel.")
        refresh_lead_qualification(db, conv)
        msg = "Your callback request has been cancelled. Your contact preferences remain unchanged."
        _record_action_audit(
            db, conv, action=action, tool_name="cancel_callback",
            tool_result={"cancelled_callback_ids": cancelled_ids},
            confirm_text=msg, idempotency_key=req.idempotency_key, payload_hash=payload_hash,
        )
        return CustomerActionResponse(
            session_id=conv.external_session_id,
            action=action,
            status="ok",
            message=msg,
            conversion_state=build_customer_conversion_state(db, conv),
            open_callback_ids=cancelled_ids,
        )

    raise HTTPException(status_code=400, detail="Unsupported action.")
