# -*- coding: utf-8 -*-
"""Service helpers for conversation-scoped live property interests and callback links."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Iterable, Optional

from sqlalchemy.orm import Session

from backend.models.callback import CallbackRequest
from backend.models.conversation import Conversation
from backend.models.lead_live_property_interest import (
    CallbackLivePropertyInterest,
    LeadLivePropertyInterest,
)

OPEN_CALLBACK_STATUSES = ("Pending", "Scheduled")


def _to_decimal(val: Any) -> Optional[Decimal]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return Decimal(str(val))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _item_configuration(item: dict[str, Any]) -> Optional[str]:
    if item.get("bedrooms") is not None:
        return f"{item['bedrooms']} BHK"
    if item.get("bedrooms_min") is not None:
        return f"{item['bedrooms_min']}+ BHK"
    prop_text = item.get("property_type_text")
    return str(prop_text)[:80] if isinstance(prop_text, str) and prop_text.strip() else None


def _item_location(item: dict[str, Any]) -> Optional[str]:
    loc = item.get("locality")
    city = item.get("city")
    if loc and city and str(loc).lower() != str(city).lower():
        return f"{loc}, {city}"
    return str(loc or city) if (loc or city) else None


def _canonical_identity(item: dict[str, Any]) -> tuple[str, str, str]:
    src = str(item.get("_canonical_source") or item.get("source_key") or item.get("source") or "").strip()
    kind = str(item.get("listing_kind") or item.get("kind") or "property").strip()
    ext_id = str(item.get("external_id") or item.get("listing_id") or "").strip()
    return (src, kind, ext_id)


def _interest_summary(row: LeadLivePropertyInterest) -> dict[str, Any]:
    return {
        "interest_id": row.interest_id,
        "source": row.source,
        "listing_kind": row.listing_kind,
        "external_id": row.external_id,
        "source_label": row.source_label,
        "title": row.title,
        "url": row.url,
        "price": str(row.price) if row.price is not None else None,
        "price_max": str(row.price_max) if row.price_max is not None else None,
        "currency": row.currency,
        "purpose": row.purpose,
        "location": row.location,
        "configuration": row.configuration,
        "fetched_at": row.fetched_at,
        "cached": row.cached,
        "status": row.status,
    }


def save_live_interests(
    session: Session,
    conversation: Conversation,
    items: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Persist or reactivate server-verified displayed live listings as customer interests."""
    created: list[dict[str, Any]] = []
    reactivated: list[dict[str, Any]] = []
    already_active: list[dict[str, Any]] = []

    for item in items:
        source, kind, ext_id = _canonical_identity(item)
        if not source or not ext_id:
            continue
        existing = (
            session.query(LeadLivePropertyInterest)
            .filter_by(
                conversation_id=conversation.conversation_id,
                source=source,
                listing_kind=kind,
                external_id=ext_id,
            )
            .one_or_none()
        )
        if existing is not None:
            if conversation.lead_id is not None and existing.lead_id is None:
                existing.lead_id = conversation.lead_id
            if existing.status == "withdrawn":
                existing.status = "interested"
                session.flush()
                reactivated.append(_interest_summary(existing))
            else:
                session.flush()
                already_active.append(_interest_summary(existing))
            continue

        row = LeadLivePropertyInterest(
            conversation_id=conversation.conversation_id,
            lead_id=conversation.lead_id,
            source=source,
            listing_kind=kind,
            external_id=ext_id,
            source_label=item.get("source"),
            title=item.get("title"),
            url=item.get("url"),
            price=_to_decimal(item.get("price")),
            price_max=_to_decimal(item.get("price_max")),
            currency=item.get("currency"),
            purpose=item.get("purpose"),
            location=_item_location(item),
            configuration=_item_configuration(item),
            fetched_at=item.get("_fetched_at") or item.get("fetched_at"),
            cached=item.get("_served_from_cache") if item.get("_served_from_cache") is not None else item.get("cached"),
            source_message_id=item.get("_source_message_id"),
            status="interested",
        )
        session.add(row)
        session.flush()
        created.append(_interest_summary(row))

    return {
        "created": created,
        "reactivated": reactivated,
        "already_active": already_active,
        "interests": created + reactivated + already_active,
    }


def withdraw_live_interests(
    session: Session,
    conversation_id: int,
    items: Iterable[dict[str, Any]],
) -> dict[str, Any]:
    """Mark existing live interests as withdrawn; never delete rows or fabricate missing ones."""
    withdrawn: list[dict[str, Any]] = []
    not_found: list[dict[str, Any]] = []
    open_callback_ids: list[int] = []

    for item in items:
        source, kind, ext_id = _canonical_identity(item)
        if not source or not ext_id:
            continue
        row = (
            session.query(LeadLivePropertyInterest)
            .filter_by(
                conversation_id=conversation_id,
                source=source,
                listing_kind=kind,
                external_id=ext_id,
            )
            .one_or_none()
        )
        if row is None:
            not_found.append({"source": source, "listing_kind": kind, "external_id": ext_id, "title": item.get("title")})
            continue
        if row.status != "withdrawn":
            row.status = "withdrawn"
            session.flush()
        withdrawn.append(_interest_summary(row))

        linked_open = (
            session.query(CallbackRequest.callback_id)
            .join(
                CallbackLivePropertyInterest,
                CallbackLivePropertyInterest.callback_id == CallbackRequest.callback_id,
            )
            .filter(
                CallbackLivePropertyInterest.interest_id == row.interest_id,
                CallbackRequest.status.in_(OPEN_CALLBACK_STATUSES),
            )
            .all()
        )
        for (cb_id,) in linked_open:
            if cb_id not in open_callback_ids:
                open_callback_ids.append(cb_id)

    return {
        "withdrawn": withdrawn,
        "not_found": not_found,
        "open_callback_ids": open_callback_ids,
    }


def get_active_live_interests(
    session: Session,
    conversation_id: int,
) -> list[LeadLivePropertyInterest]:
    return (
        session.query(LeadLivePropertyInterest)
        .filter(
            LeadLivePropertyInterest.conversation_id == conversation_id,
            LeadLivePropertyInterest.status == "interested",
        )
        .order_by(LeadLivePropertyInterest.interest_id.asc())
        .all()
    )


def backfill_lead_on_interests(
    session: Session,
    conversation_id: int,
    lead_id: int,
) -> int:
    """Attach lead_id to existing conversation-scoped live interests."""
    rows = (
        session.query(LeadLivePropertyInterest)
        .filter(
            LeadLivePropertyInterest.conversation_id == conversation_id,
            LeadLivePropertyInterest.lead_id.is_(None),
        )
        .all()
    )
    for row in rows:
        row.lead_id = lead_id
    if rows:
        session.flush()
    return len(rows)


def link_callback_to_interests(
    session: Session,
    callback: CallbackRequest,
    interest_ids: Iterable[int],
    *,
    replace: bool = False,
) -> list[int]:
    """Associate validated conversation/lead-owned active live interests with an open callback."""
    if callback.status not in OPEN_CALLBACK_STATUSES:
        raise ValueError("Cannot modify live property associations on a closed callback")
    target_ids: list[int] = []
    for iid in interest_ids:
        interest = session.get(LeadLivePropertyInterest, iid)
        if interest is None:
            continue
        if interest.conversation_id != callback.conversation_id:
            raise ValueError("Cannot link live property interest from another conversation")
        if callback.lead_id is not None and interest.lead_id is not None and interest.lead_id != callback.lead_id:
            raise ValueError("Cannot link live property interest belonging to another lead")
        if interest.status != "interested":
            raise ValueError("Cannot link a withdrawn live property interest to a callback")
        if iid not in target_ids:
            target_ids.append(iid)

    if replace:
        existing_rows = (
            session.query(CallbackLivePropertyInterest)
            .filter(CallbackLivePropertyInterest.callback_id == callback.callback_id)
            .all()
        )
        for row in existing_rows:
            if row.interest_id not in target_ids:
                session.delete(row)
        session.flush()

    for iid in target_ids:
        existing = (
            session.query(CallbackLivePropertyInterest)
            .filter_by(callback_id=callback.callback_id, interest_id=iid)
            .one_or_none()
        )
        if existing is None:
            session.add(
                CallbackLivePropertyInterest(
                    callback_id=callback.callback_id,
                    interest_id=iid,
                )
            )
            session.flush()
    return target_ids
