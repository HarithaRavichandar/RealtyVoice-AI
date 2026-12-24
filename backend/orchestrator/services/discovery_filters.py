# -*- coding: utf-8 -*-
"""Deterministic natural-language advanced filter extraction and source-link resolution."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Dict, Mapping, Optional, Sequence, Set, Tuple

_WORD_NUMBERS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
}

_ORDINAL_WORDS = {
    "first": 1,
    "1st": 1,
    "second": 2,
    "2nd": 2,
    "third": 3,
    "3rd": 3,
    "fourth": 4,
    "4th": 4,
    "fifth": 5,
    "5th": 5,
}


def _parse_int_token(token: str) -> Optional[int]:
    low = token.strip().lower()
    if low in _WORD_NUMBERS:
        return _WORD_NUMBERS[low]
    if low.isdigit():
        return int(low)
    return None


def extract_advanced_filter_updates(
    text: str,
    current_reqs: Optional[Mapping[str, Any]] = None,
) -> Tuple[Dict[str, Any], Set[str]]:
    """Extract additive filter updates and explicit filter removals from user text."""
    if not text or not text.strip():
        return {}, set()

    updates: Dict[str, Any] = {}
    cleared: Set[str] = set()
    low = text.lower()

    # Explicit clearing of furnishing restriction
    if re.search(
        r"\b(?:remove|clear|drop|ignore|without)\s+(?:the\s+)?furnishing(?:\s+restriction|\s+filter)?\b|"
        r"\bany\s+furnishing\b",
        low,
    ):
        cleared.add("furnishing")
    elif re.search(r"\bsemi[-\s]?furnished\s+is\s+(?:also\s+)?fine\b|\bfurnished\s+or\s+semi[-\s]?furnished\b", low):
        updates["furnishing"] = "furnished_or_semi"
    elif re.search(r"\bfully\s+furnished\b", low):
        updates["furnishing"] = "fully_furnished"
    elif re.search(r"\bsemi[-\s]?furnished\b", low):
        updates["furnishing"] = "semi_furnished"
    elif re.search(r"\bunfurnished\b", low):
        updates["furnishing"] = "unfurnished"
    elif re.search(r"\bbare\s+shell\b", low):
        updates["furnishing"] = "bare_shell"
    elif re.search(r"\bfurnished\b", low):
        updates["furnishing"] = "furnished"

    # Bathrooms / balconies
    m_bath = re.search(
        r"\b(?:at\s+least|min(?:imum)?)\s+(one|two|three|four|five|six|\d+)\s+bath(?:room)?s?\b|"
        r"\b(\d+)\s*\+\s*bath(?:room)?s?\b",
        low,
    )
    if m_bath:
        val = _parse_int_token(m_bath.group(1) or m_bath.group(2))
        if val is not None and val > 0:
            updates["min_bathrooms"] = val

    m_balc = re.search(
        r"\b(?:at\s+least|min(?:imum)?)\s+(one|two|three|four|five|six|\d+)\s+balcon(?:y|ies)\b|"
        r"\b(\d+)\s*\+\s*balcon(?:y|ies)\b",
        low,
    )
    if m_balc:
        val = _parse_int_token(m_balc.group(1) or m_balc.group(2))
        if val is not None and val > 0:
            updates["min_balconies"] = val

    # Carpet area / super area
    m_carpet = re.search(
        r"\b(?:above|over|at\s+least|min(?:imum)?|>)\s*([\d,]+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|square\s+feet)\s*(?:of\s+)?carpet\s+area\b|"
        r"\bcarpet\s+area\s+(?:above|over|at\s+least|min(?:imum)?|>=?)\s*([\d,]+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|square\s+feet)\b|"
        r"\b(?:at\s+least|min(?:imum)?)\s+carpet\s+area\s+(?:of\s+)?([\d,]+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|square\s+feet)\b",
        low,
    )
    if m_carpet:
        raw_num = (m_carpet.group(1) or m_carpet.group(2) or m_carpet.group(3)).replace(",", "")
        updates["min_carpet_area_sqft"] = str(Decimal(raw_num))

    m_super = re.search(
        r"\b(?:above|over|at\s+least|min(?:imum)?|>)\s*([\d,]+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|square\s+feet)\s*(?:of\s+)?super\s+area\b|"
        r"\bsuper\s+area\s+(?:above|over|at\s+least|min(?:imum)?|>=?)\s*([\d,]+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|square\s+feet)\b|"
        r"\b(?:at\s+least|min(?:imum)?)\s+super\s+area\s+(?:of\s+)?([\d,]+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|square\s+feet)\b",
        low,
    )
    if m_super:
        raw_num = (m_super.group(1) or m_super.group(2) or m_super.group(3)).replace(",", "")
        updates["min_super_area_sqft"] = str(Decimal(raw_num))

    # Floor preference
    if re.search(r"\bground\s+floor\b", low):
        updates["floor_preference"] = "ground"
    elif re.search(r"\blower\s+floors?\b", low):
        updates["floor_preference"] = "lower"
    elif re.search(r"\bmiddle\s+floors?\b", low):
        updates["floor_preference"] = "middle"
    elif re.search(r"\b(?:higher|upper|top)\s+floors?\b", low):
        updates["floor_preference"] = "higher"

    # Parking
    if re.search(r"\b(?:covered|open|car)\s+parking\b|\bwith\s+parking\b", low):
        updates["parking_required"] = True

    # Facing
    m_face = re.search(r"\b(north[-\s]?east|north[-\s]?west|south[-\s]?east|south[-\s]?west|north|south|east|west)[-\s]+facing\b", low)
    if m_face:
        updates["facing"] = re.sub(r"[-\s]+", "_", m_face.group(1).strip())

    # Transaction / historical possession
    if re.search(r"\bresale\b", low):
        updates["transaction_type"] = "resale"
    elif re.search(r"\bnew\s+property\b", low):
        updates["transaction_type"] = "new_property"

    if re.search(r"\bhistorical\s+ready\s+to\s+move\b", low):
        updates["historical_possession_status"] = "ready_to_move"

    # Location switch preserving other requirements
    m_loc_switch = re.search(
        r"\bchange\s+(?:the\s+)?location\s+to\s+([A-Za-z0-9\s,\-]+?)(?:\s+but\s+keep|\s+and\s+keep|[.,]|$)",
        text,
        flags=re.IGNORECASE,
    )
    if m_loc_switch:
        updates["location"] = re.sub(r"\s+", " ", m_loc_switch.group(1)).strip(" ,.")

    # Budget increase/update (e.g. "Increase the/my budget to ₹90 lakh")
    m_budget = re.search(
        r"\b(?:increase|raise|set|update)\s+(?:the\s+|my\s+)?budget\s+to\s+(?:₹|rs\.?|inr)?\s*([\d,]+(?:\.\d+)?)\s*(cr(?:ore)?s?|lac?s?|lakhs?|l)\b",
        low,
    )
    if m_budget:
        val = Decimal(m_budget.group(1).replace(",", ""))
        unit = m_budget.group(2)
        if unit.startswith("cr"):
            val *= Decimal("10000000")
        else:
            val *= Decimal("100000")
        updates["budget_max"] = str(int(val))

    return updates, cleared


def detect_ambiguous_area_request(text: str) -> Optional[dict[str, Any]]:
    """Detect area constraints that are exact or ambiguous between exact and minimum."""
    if not text or not text.strip():
        return None
    low = text.lower()
    # Unambiguous minimum/greater-than area phrasing is not ambiguous.
    if re.search(
        r"\b(?:above|over|at\s+least|min(?:imum)?|>=?)\s*[\d,]+(?:\.\d+)?\s*(?:sq\.?\s*ft|sqft|square\s+feet)\b",
        low,
    ) or re.search(
        r"\b(?:above|over|at\s+least|min(?:imum)?|>=?)\s+(?:of\s+)?(?:carpet|super)\s+area\b|"
        r"\b(?:carpet|super)\s+area\s+(?:above|over|at\s+least|min(?:imum)?|>=?)\b",
        low,
    ):
        return None

    m_exact = re.search(
        r"\bexact(?:ly)?\s+([\d,]+(?:\.\d+)?)\s*(?:sq\.?\s*ft|sqft|square\s+feet)?(?:\s+(?:of\s+)?(carpet|super)\s+area)?\b|"
        r"\bexact\s+(carpet|super)\s+area\s+(?:of\s+)?([\d,]+(?:\.\d+)?)\b",
        low,
    )
    if m_exact:
        val = m_exact.group(1) or m_exact.group(4)
        kind = m_exact.group(2) or m_exact.group(3) or "area"
        return {"kind": "exact", "area_type": kind, "value": val}

    m_ambig = re.search(
        r"\b(?:a\s+)?(carpet|super)\s+area\s+(?:of\s+)?([\d,]+(?:\.\d+)?)(?:\s*(?:sq\.?\s*ft|sqft|square\s+feet))?\b",
        low,
    )
    if m_ambig:
        return {"kind": "ambiguous", "area_type": m_ambig.group(1), "value": m_ambig.group(2)}

    return None


def resolve_conversation_property_reference(
    text: str,
    active_items: Sequence[Mapping[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Shared conversation-scoped resolver for explicit property IDs and ordinals."""
    if not text or not text.strip():
        return None
    low = text.lower()

    # 1. Explicit property IDs retain precedence.
    m_id = re.search(r"\bproperty\s*(?:id\s*)?#?\s*(\d{2,})\b|#(\d{2,})\b", low)
    if m_id:
        explicit_id = int(m_id.group(1) or m_id.group(2))
        for idx, item in enumerate(active_items, 1):
            pid = item.get("property_id") or item.get("listing_id")
            if pid is not None and str(pid) == str(explicit_id):
                return {"found": True, "position": idx, "property_id": pid, "item": item}
        return {"found": False, "position": None, "property_id": explicit_id, "item": None}

    # 2. Ordinal references against the latest displayed ordered snapshot.
    pos: Optional[int] = None
    for word, idx in _ORDINAL_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            pos = idx
            break
    if pos is None and re.search(r"\blast\b", low) and active_items:
        pos = len(active_items)
    if pos is None:
        m_num = re.search(r"\bproperty\s+(\d+)\b", low)
        if m_num:
            pos = int(m_num.group(1))
    if pos is None:
        pos = 1

    if not active_items or pos < 1 or pos > len(active_items):
        return {"found": False, "position": pos, "property_id": None, "item": None}

    item = active_items[pos - 1]
    pid = item.get("property_id") or item.get("listing_id")
    return {"found": True, "position": pos, "property_id": pid, "item": item}


def resolve_source_navigation_request(
    text: str,
    active_items: Sequence[Mapping[str, Any]],
) -> Optional[Dict[str, Any]]:
    """Resolve conversation-scoped source-link / open-listing requests without inventing URLs."""
    if not text or not text.strip():
        return None
    low = text.lower()
    if not re.search(
        r"\b(?:open|take\s+me\s+to|visit|original\s+listing|original\s+source|show\s+(?:this|the)\s+property\s+on)\b",
        low,
    ):
        return None

    resolved = resolve_conversation_property_reference(text, active_items)
    if not resolved or not resolved["found"]:
        pos = resolved["position"] if resolved else None
        return {
            "found": False,
            "position": pos,
            "message": "I could not find that property in the current conversation results.",
        }

    pos = resolved["position"]
    item = resolved["item"]
    inventory = str(item.get("inventory") or "").lower()
    raw_url = item.get("url")
    pid = resolved["property_id"]
    raw_title = (
        item.get("title")
        or item.get("project_name_normalized")
        or item.get("project_name")
        or item.get("normalized_title")
    )
    if not raw_title:
        cfg = str(item.get("configuration") or "").strip()
        ptype = str(item.get("property_type") or "").strip()
        if ptype.lower() == "flat":
            ptype = "Apartment"
        loc_parts = [
            str(p).strip()
            for p in (item.get("sub_locality"), item.get("locality"), item.get("location"))
            if p and str(p).strip()
        ]
        # Avoid repeating city if locality already contains it
        loc_str = ", ".join(dict.fromkeys(loc_parts[:2]))
        head = " ".join(p for p in (cfg, ptype) if p)
        if head and loc_str:
            raw_title = f"{head} in {loc_str}"
        elif head:
            raw_title = head
        else:
            raw_title = f"Property #{pos}"
    title = f"{raw_title} (Property ID {pid})" if pid and str(pid) not in str(raw_title) else str(raw_title)
    source = item.get("source") or item.get("source_name")

    if inventory != "live":
        return {
            "found": True,
            "position": pos,
            "property_id": pid,
            "url": None,
            "source": source,
            "title": title,
            "message": (
                f"{title} is a historical dataset record, so a live listing redirect link is unavailable."
            ),
        }

    if isinstance(raw_url, str) and raw_url.lower().startswith(("http://", "https://")):
        return {
            "found": True,
            "position": pos,
            "url": raw_url,
            "source": source,
            "listing_id": item.get("listing_id"),
            "title": title,
            "message": f"Original listing on {source or 'provider'}: [View Original Listing]({raw_url})",
        }

    return {
        "found": True,
        "position": pos,
        "url": None,
        "source": source,
        "title": title,
        "message": f"No verified original listing URL was provided by {source or 'the provider'} for Property #{pos}.",
    }
