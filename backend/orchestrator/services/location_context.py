# -*- coding: utf-8 -*-
"""Conversation-scoped location context persistence and property evidence resolution."""

from __future__ import annotations

import re
from typing import Any, Optional

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from backend.models import Conversation, Message as MessageModel
from backend.services.location_intelligence.models import (
    GeocodedLocation,
    LocationPrecision,
    ResolutionStatus,
    validate_coordinates,
)
from backend.services.location_intelligence.precision import normalize_city_name

LOCATION_CONTEXT_KEY = "_location_context"

_ORDINAL_MAP: dict[str, int] = {
    "first": 1,
    "1st": 1,
    "one": 1,
    "1": 1,
    "second": 2,
    "2nd": 2,
    "two": 2,
    "2": 2,
    "third": 3,
    "3rd": 3,
    "three": 3,
    "3": 3,
    "fourth": 4,
    "4th": 4,
    "four": 4,
    "4": 4,
    "fifth": 5,
    "5th": 5,
    "five": 5,
    "5": 5,
    "sixth": 6,
    "6th": 6,
    "six": 6,
    "6": 6,
    "seventh": 7,
    "7th": 7,
    "seven": 7,
    "7": 7,
    "eighth": 8,
    "8th": 8,
    "eight": 8,
    "8": 8,
    "ninth": 9,
    "9th": 9,
    "nine": 9,
    "9": 9,
    "tenth": 10,
    "10th": 10,
    "ten": 10,
    "10": 10,
}

_ORDINAL_REF_RE = re.compile(
    r"\b(?:(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|seventh|7th|eighth|8th|ninth|9th|tenth|10th)"
    r"|(?:property|option|listing)\s*(?:number|no\.?|#)?\s*(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten))\b",
    re.IGNORECASE,
)
_LAST_REF_RE = re.compile(r"\b(?:last|final)\b", re.IGNORECASE)
_CONTEXTUAL_SINGLE_RE = re.compile(
    r"\b(?:this|that|it|"
    r"this\s+(?:specific\s+)?(?:property|listing|flat|apartment|home|one)|"
    r"that\s+(?:specific\s+)?(?:property|listing|flat|apartment|home|one)|"
    r"the\s+(?:property|listing|flat|apartment)\s+(?:you\s+)?(?:just\s+)?showed\s+me|"
    r"previously\s+viewed|discussed\s+earlier|earlier\s+property)\b",
    re.IGNORECASE,
)
_EXPLICIT_ID_RE = re.compile(r"\b(?:property\s+id\s*(?:is\s*)?|id\s*(?:is\s*)?[:#]?\s*)(\d{3,10})\b", re.IGNORECASE)


def strip_internal_requirement_keys(raw: Any) -> dict[str, Any]:
    """Return customer requirements without internal underscore-prefixed keys."""
    if not isinstance(raw, dict):
        return {}
    return {
        k: v
        for k, v in raw.items()
        if not str(k).startswith("_")
    }


def get_location_context(
    session: Session,
    conversation_id: Optional[int],
) -> Optional[dict[str, Any]]:
    """Read the persisted conversation-scoped location context, if any."""
    if not conversation_id:
        return None
    conversation = session.get(Conversation, conversation_id)
    if conversation is None or not isinstance(conversation.temp_requirements, dict):
        return None
    ctx = conversation.temp_requirements.get(LOCATION_CONTEXT_KEY)
    return dict(ctx) if isinstance(ctx, dict) else None


def save_location_context(
    session: Session,
    conversation_id: Optional[int],
    ctx: dict[str, Any],
) -> None:
    """Persist conversation-scoped location context without mutating customer requirements."""
    if not conversation_id or not isinstance(ctx, dict):
        return
    conversation = session.get(Conversation, conversation_id)
    if conversation is None:
        return
    current = dict(conversation.temp_requirements) if isinstance(conversation.temp_requirements, dict) else {}
    current[LOCATION_CONTEXT_KEY] = dict(ctx)
    conversation.temp_requirements = current
    flag_modified(conversation, "temp_requirements")
    session.commit()


def mark_locality_fallback_pending(
    session: Optional[Session],
    conversation_id: Optional[int],
    *,
    fallback_locality: str,
    categories: list[str],
    radius: int,
    property_id: Optional[str] = None,
) -> None:
    """Persist pending locality fallback confirmation when property evidence is city-only."""
    if session is None or not conversation_id or not fallback_locality.strip():
        return
    save_location_context(
        session,
        conversation_id,
        {
            "status": "pending_locality_fallback",
            "fallback_locality": fallback_locality.strip(),
            "categories": list(categories),
            "radius": int(radius),
            "property_id": property_id,
        },
    )


def clear_location_context(
    session: Optional[Session],
    conversation_id: Optional[int],
) -> None:
    """Clear pending/active location context without altering customer requirements."""
    if session is None or not conversation_id:
        return
    save_location_context(session, conversation_id, {"status": "cleared"})


def get_associated_search_locality(
    session: Optional[Session],
    conversation_id: Optional[int],
) -> Optional[str]:
    """Return the sub-locality from the latest property search in this conversation, if any."""
    if session is None or not conversation_id:
        return None
    rows = (
        session.query(MessageModel.tool_name, MessageModel.tool_arguments)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.role == "tool",
            MessageModel.tool_name.in_(("search_properties", "search_live_properties")),
        )
        .order_by(MessageModel.message_id.desc())
        .all()
    )
    for _tname, args in rows:
        if isinstance(args, dict):
            loc = str(args.get("location") or "").strip()
            if loc and normalize_city_name(loc) not in {"bengaluru", "bangalore", "mumbai", "pune", "delhi", "new delhi", "hyderabad", "chennai", "kolkata", "ahmedabad"}:
                return loc
    return None


def mark_location_context_pending(
    session: Optional[Session],
    conversation_id: Optional[int],
    pending_query: str,
) -> None:
    """Clear active coordinates when an explicit new location fails so follow-ups cannot reuse old coords."""
    if session is None or not conversation_id:
        return
    save_location_context(
        session,
        conversation_id,
        {
            "status": "pending_clarification",
            "pending_query": pending_query,
        },
    )


def origin_from_location_context(ctx: Optional[dict[str, Any]]) -> Optional[GeocodedLocation]:
    """Reconstruct a verified GeocodedLocation from persisted context, if valid."""
    if not isinstance(ctx, dict):
        return None
    if ctx.get("status") != ResolutionStatus.RESOLVED.value:
        return None
    lat, lon = validate_coordinates(ctx.get("latitude"), ctx.get("longitude"))
    if lat is None or lon is None:
        return None
    raw_prec = str(ctx.get("precision") or "unknown").lower()
    try:
        precision = LocationPrecision(raw_prec)
    except ValueError:
        precision = LocationPrecision.UNKNOWN
    if precision in {LocationPrecision.CITY, LocationPrecision.UNKNOWN}:
        return None
    return GeocodedLocation(
        formatted_address=ctx.get("formatted_address"),
        latitude=lat,
        longitude=lon,
        name=ctx.get("project_name") or ctx.get("locality") or ctx.get("query"),
        city=ctx.get("city"),
        locality=ctx.get("locality"),
        provider=str(ctx.get("provider") or "geoapify"),
        precision=precision,
    )


def build_location_context_payload(
    *,
    query: str,
    origin: GeocodedLocation,
    categories: list[str],
    radius: int,
    property_reference: Optional[str] = None,
    property_id: Optional[str] = None,
    property_title: Optional[str] = None,
    project_name: Optional[str] = None,
) -> dict[str, Any]:
    """Build a serializable location context snapshot for Conversation.temp_requirements."""
    return {
        "status": ResolutionStatus.RESOLVED.value,
        "query": query,
        "city": origin.city,
        "locality": origin.locality,
        "project_name": project_name or (
            origin.name if origin.precision in {LocationPrecision.PROJECT, LocationPrecision.PROPERTY} else None
        ),
        "property_reference": property_reference,
        "property_id": property_id,
        "property_title": property_title,
        "precision": origin.precision.value,
        "latitude": origin.latitude,
        "longitude": origin.longitude,
        "formatted_address": origin.formatted_address,
        "categories": list(categories),
        "radius": int(radius),
        "provider": origin.provider,
    }


def _extract_latest_displayed_properties(
    session: Session,
    conversation_id: int,
) -> tuple[list[dict[str, Any]], tuple[int, ...], str]:
    """Return the latest displayed property batch (live or demo) and last referenced indices."""
    rows = (
        session.query(MessageModel.message_id, MessageModel.tool_name, MessageModel.tool_result)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.tool_name.in_(
                ("search_live_properties", "search_properties", "get_property_details", "live_property_reference")
            ),
        )
        .order_by(MessageModel.message_id.desc())
        .all()
    )

    last_ref_indices: tuple[int, ...] = ()
    for _mid, tname, res in rows:
        if tname == "live_property_reference" and isinstance(res, dict):
            idxs = res.get("indices")
            if isinstance(idxs, list) and all(isinstance(i, int) for i in idxs):
                last_ref_indices = tuple(idxs)
            break

    for _mid, tname, res in rows:
        if not isinstance(res, dict):
            continue
        if tname == "search_live_properties":
            if res.get("error"):
                continue
            items = [dict(it) for it in (res.get("items") or []) if isinstance(it, dict)][:5]
            if items:
                evidence_by_key = {
                    (ev.get("provider"), str(ev.get("external_id") or "")): ev
                    for ev in (res.get("_evidence") or [])
                    if isinstance(ev, dict)
                }
                for it in items:
                    ev = evidence_by_key.get((it.get("provider"), str(it.get("external_id") or "")))
                    if ev:
                        for k, v in ev.items():
                            it.setdefault(k, v)
                return items, last_ref_indices, "live"
        elif tname == "search_properties":
            if res.get("error"):
                continue
            raw_items = res.get("items") or res.get("properties") or res.get("results") or []
            items = [dict(it) for it in raw_items if isinstance(it, dict)][:5]
            if items:
                return items, last_ref_indices, "demo"
        elif tname == "get_property_details":
            if res.get("error"):
                continue
            prop = res.get("property") if isinstance(res.get("property"), dict) else res
            if isinstance(prop, dict) and (prop.get("property_id") or prop.get("title") or prop.get("locality") or prop.get("location")):
                return [dict(prop)], (1,), "demo"

    return [], last_ref_indices, "none"


def _parse_reference_index(
    property_reference: Optional[str],
    total: int,
    last_ref_indices: tuple[int, ...],
) -> tuple[Optional[int], Optional[str], Optional[str]]:
    """Return (1-based index, explicit_id, error_status)."""
    ref = (property_reference or "").strip()
    if not ref:
        if total == 1:
            return 1, None, None
        if len(last_ref_indices) == 1 and 1 <= last_ref_indices[0] <= total:
            return last_ref_indices[0], None, None
        return None, None, "ambiguous_reference"

    m = _ORDINAL_REF_RE.search(ref)
    if m:
        token = (m.group(1) or m.group(2) or "").lower()
        idx = _ORDINAL_MAP.get(token)
        if idx is None and token.isdigit():
            idx = int(token)
        if idx is not None:
            if idx < 1 or idx > total:
                return None, None, "out_of_range"
            return idx, None, None

    if _LAST_REF_RE.search(ref):
        return total, None, None

    m_id = _EXPLICIT_ID_RE.search(ref)
    if m_id and not _CONTEXTUAL_SINGLE_RE.search(ref):
        return None, m_id.group(1), None

    if _CONTEXTUAL_SINGLE_RE.search(ref):
        if total == 1:
            return 1, None, None
        if len(last_ref_indices) == 1 and 1 <= last_ref_indices[0] <= total:
            return last_ref_indices[0], None, None
        return None, None, "ambiguous_reference"

    return None, ref, None


def _property_summary(prop: dict[str, Any], index: Optional[int] = None) -> dict[str, Any]:
    return {
        "index": index,
        "property_id": str(prop.get("property_id") or prop.get("external_id") or ""),
        "title": prop.get("title") or prop.get("project_name") or prop.get("location") or "Property",
        "project_name": prop.get("project_name"),
        "locality": prop.get("locality") or prop.get("micro_market") or prop.get("location"),
        "city": prop.get("city"),
        "provider": prop.get("provider"),
    }


def _evaluate_property_evidence(
    prop: dict[str, Any],
    *,
    index: Optional[int] = None,
    fallback_city: Optional[str] = None,
) -> dict[str, Any]:
    summary = _property_summary(prop, index=index)
    city = (prop.get("city") or fallback_city or "").strip() or None
    locality = (prop.get("locality") or prop.get("micro_market") or prop.get("location") or "").strip() or None
    project_name = (prop.get("project_name") or "").strip() or None
    address = (prop.get("address") or prop.get("full_address") or prop.get("street_address") or "").strip() or None

    # 1. Verified property coordinates
    lat, lon = validate_coordinates(prop.get("latitude"), prop.get("longitude"))
    if lat is not None and lon is not None:
        raw_prec = str(prop.get("location_precision") or prop.get("precision") or "").lower()
        if raw_prec not in {"city", "unknown"}:
            prec = LocationPrecision.PROPERTY if raw_prec in {"", "property"} else LocationPrecision.PROJECT
            origin = GeocodedLocation(
                formatted_address=address or ", ".join(p for p in (project_name or summary["title"], locality, city) if p),
                latitude=lat,
                longitude=lon,
                name=project_name or summary["title"],
                city=city,
                locality=locality,
                provider=str(prop.get("provider") or "listing"),
                precision=prec,
            )
            return {
                "status": "direct_coords",
                "origin": origin,
                "property": summary,
            }

    # 2. Full address distinct from bare city/locality
    if address and city and normalize_city_name(address) != normalize_city_name(city):
        query = address if normalize_city_name(city) in normalize_city_name(address) else f"{address}, {city}"
        return {
            "status": "geocode_query",
            "query": query,
            "expected_city": city,
            "expected_project_name": project_name,
            "property": summary,
        }

    # 3. Project / building name + city (and optional locality)
    if project_name and city:
        return {
            "status": "project_query",
            "project_name": project_name,
            "locality": locality if (locality and normalize_city_name(locality) != normalize_city_name(city)) else None,
            "expected_city": city,
            "property": summary,
        }

    # 4. Confirmed sub-locality distinct from city
    if locality and city and normalize_city_name(locality) != normalize_city_name(city):
        return {
            "status": "locality_fallback",
            "query": f"{locality}, {city}",
            "locality": locality,
            "expected_city": city,
            "property": summary,
        }

    # 5. Insufficient / city-only evidence: never fabricate or geocode city centroid
    return {
        "status": "insufficient_evidence",
        "property": summary,
        "reason": (
            "This property listing only provides a city-level location without a verified "
            "street address, project name, or sub-locality, so I cannot determine exact nearby amenities."
        ),
    }


def _find_conversation_property_by_id(
    session: Session,
    conversation_id: int,
    explicit_id: str,
) -> Optional[dict[str, Any]]:
    """Find a property by ID ONLY among properties already shown in this conversation."""
    rows = (
        session.query(MessageModel.tool_name, MessageModel.tool_result)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.tool_name.in_(("search_live_properties", "search_properties", "get_property_details")),
        )
        .order_by(MessageModel.message_id.desc())
        .all()
    )
    for tname, res in rows:
        if not isinstance(res, dict) or res.get("error"):
            continue
        if tname == "get_property_details":
            prop = res.get("property") if isinstance(res.get("property"), dict) else res
            if isinstance(prop, dict) and str(prop.get("property_id") or "") == explicit_id:
                return dict(prop)
        elif tname == "search_properties":
            for item in res.get("items") or res.get("properties") or res.get("results") or []:
                if isinstance(item, dict) and str(item.get("property_id") or "") == explicit_id:
                    return dict(item)
        elif tname == "search_live_properties":
            evidence_by_key = {
                (ev.get("provider"), str(ev.get("external_id") or "")): ev
                for ev in (res.get("_evidence") or [])
                if isinstance(ev, dict)
            }
            for item in (res.get("items") or [])[:5]:
                if isinstance(item, dict) and str(item.get("external_id") or item.get("property_id") or "") == explicit_id:
                    merged = dict(item)
                    ev = evidence_by_key.get((item.get("provider"), str(item.get("external_id") or "")))
                    if ev:
                        for k, v in ev.items():
                            merged.setdefault(k, v)
                    return merged
    return None


def resolve_property_location_evidence(
    session: Session,
    conversation_id: Optional[int],
    *,
    property_reference: Optional[str] = None,
    expected_city: Optional[str] = None,
) -> dict[str, Any]:
    """Resolve a referenced property from conversation memory into geocoding evidence."""
    if not conversation_id:
        return {
            "status": "no_properties",
            "reason": "No conversation properties are available to reference yet. Please specify a locality or project name.",
        }

    displayed, last_ref_indices, _source = _extract_latest_displayed_properties(session, conversation_id)

    idx, explicit_id, err = _parse_reference_index(
        property_reference,
        len(displayed),
        last_ref_indices,
    )

    if explicit_id:
        # Check displayed items first
        for pos, item in enumerate(displayed, start=1):
            item_id = str(item.get("property_id") or item.get("external_id") or "")
            if item_id and item_id == explicit_id:
                return _evaluate_property_evidence(item, index=pos, fallback_city=expected_city)
        # Check earlier properties shown in THIS conversation only (never cross-conversation or unshown DB rows)
        conv_prop = _find_conversation_property_by_id(session, conversation_id, explicit_id)
        if conv_prop is not None:
            return _evaluate_property_evidence(conv_prop, fallback_city=expected_city)
        return {
            "status": "property_not_in_conversation",
            "reason": (
                f"Property '{explicit_id}' was not shown in this conversation. "
                "Please reference one of the properties shown here or specify a locality."
            ),
        }

    if not displayed:
        return {
            "status": "no_properties",
            "reason": "No properties have been shown in this conversation yet. Please specify a locality, landmark, or project name.",
        }

    if err == "out_of_range":
        return {
            "status": "out_of_range",
            "count": len(displayed),
            "reason": f"I only have {len(displayed)} properties in the latest list. Please choose a number between 1 and {len(displayed)}.",
        }

    if err == "ambiguous_reference":
        options = [
            f"{pos}. {_property_summary(it, index=pos)['title']}"
            for pos, it in enumerate(displayed[:5], start=1)
        ]
        return {
            "status": "ambiguous_reference",
            "count": len(displayed),
            "candidates": options,
            "reason": (
                "Which property would you like me to check nearby amenities for? "
                "Please mention its number (for example, the first or second property)."
            ),
        }

    if idx is not None:
        return _evaluate_property_evidence(displayed[idx - 1], index=idx, fallback_city=expected_city)

    return {
        "status": "ambiguous_reference",
        "count": len(displayed),
        "reason": "Please specify which property (such as the first or second listing) or name the locality.",
    }
