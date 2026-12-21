# -*- coding: utf-8 -*-
"""Reusable Indian real-estate address and location normalization."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

_CANONICAL_CITIES: dict[str, tuple[str, str]] = {
    "bangalore": ("Bengaluru", "Karnataka"),
    "bengaluru": ("Bengaluru", "Karnataka"),
    "mumbai": ("Mumbai", "Maharashtra"),
    "bombay": ("Mumbai", "Maharashtra"),
    "navi mumbai": ("Navi Mumbai", "Maharashtra"),
    "thane": ("Thane", "Maharashtra"),
    "pune": ("Pune", "Maharashtra"),
    "poona": ("Pune", "Maharashtra"),
    "nashik": ("Nashik", "Maharashtra"),
    "nagpur": ("Nagpur", "Maharashtra"),
    "delhi": ("New Delhi", "Delhi"),
    "new delhi": ("New Delhi", "Delhi"),
    "gurgaon": ("Gurugram", "Haryana"),
    "gurugram": ("Gurugram", "Haryana"),
    "noida": ("Noida", "Uttar Pradesh"),
    "greater noida": ("Greater Noida", "Uttar Pradesh"),
    "ghaziabad": ("Ghaziabad", "Uttar Pradesh"),
    "faridabad": ("Faridabad", "Haryana"),
    "hyderabad": ("Hyderabad", "Telangana"),
    "secunderabad": ("Secunderabad", "Telangana"),
    "chennai": ("Chennai", "Tamil Nadu"),
    "madras": ("Chennai", "Tamil Nadu"),
    "kolkata": ("Kolkata", "West Bengal"),
    "calcutta": ("Kolkata", "West Bengal"),
    "ahmedabad": ("Ahmedabad", "Gujarat"),
    "surat": ("Surat", "Gujarat"),
    "vadodara": ("Vadodara", "Gujarat"),
    "jaipur": ("Jaipur", "Rajasthan"),
    "chandigarh": ("Chandigarh", "Chandigarh"),
    "kochi": ("Kochi", "Kerala"),
    "cochin": ("Kochi", "Kerala"),
    "lucknow": ("Lucknow", "Uttar Pradesh"),
    "indore": ("Indore", "Madhya Pradesh"),
    "bhopal": ("Bhopal", "Madhya Pradesh"),
    "coimbatore": ("Coimbatore", "Tamil Nadu"),
    "mysore": ("Mysuru", "Karnataka"),
    "mysuru": ("Mysuru", "Karnataka"),
    "mangalore": ("Mangaluru", "Karnataka"),
    "mangaluru": ("Mangaluru", "Karnataka"),
}

_STATE_NAMES: set[str] = {
    "karnataka",
    "maharashtra",
    "delhi",
    "haryana",
    "uttar pradesh",
    "telangana",
    "tamil nadu",
    "west bengal",
    "gujarat",
    "rajasthan",
    "chandigarh",
    "kerala",
    "madhya pradesh",
    "andhra pradesh",
    "goa",
    "punjab",
    "odisha",
    "bihar",
}

_CITY_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(_CANONICAL_CITIES.keys(), key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class NormalizedLocationQuery:
    """Normalized Indian location query with inferred geographical qualifiers."""

    normalized_query: str
    city: Optional[str] = None
    state: Optional[str] = None
    locality: Optional[str] = None
    project_name: Optional[str] = None
    country_qualified: bool = False


def canonical_indian_city(raw_city: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Return (canonical_city, state) for a supported Indian city alias."""
    if not raw_city or not raw_city.strip():
        return None, None
    key = " ".join(re.sub(r"[^a-z0-9\s]", " ", raw_city.lower()).split())
    pair = _CANONICAL_CITIES.get(key)
    if pair:
        return pair
    return raw_city.strip(), None


def _clean_segment(text: str) -> str:
    cleaned = re.sub(r"[;|]+", ",", text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.-")
    return cleaned


def normalize_indian_location_query(
    query: str,
    *,
    expected_city: Optional[str] = None,
    expected_locality: Optional[str] = None,
    expected_project_name: Optional[str] = None,
) -> NormalizedLocationQuery:
    """Normalize an Indian location/project query without inventing missing city context.

    Examples:
        "Whitefield, Bangalore" -> "Whitefield, Bengaluru, Karnataka, India"
        "Whitefield Bengaluru Karnataka" -> "Whitefield, Bengaluru, Karnataka, India"
        "Prestige Shantiniketan, Whitefield, Bengaluru" ->
            "Prestige Shantiniketan, Whitefield, Bengaluru, Karnataka, India"
    """
    raw = _clean_segment(query or "")
    if not raw:
        return NormalizedLocationQuery(normalized_query="")

    # If there are no commas and a known city appears at the end (e.g. "Whitefield Bengaluru Karnataka"),
    # split around the city token to preserve locality vs city cleanly.
    if "," not in raw:
        m_city = _CITY_PATTERN.search(raw)
        if m_city and m_city.start() > 0:
            prefix = raw[: m_city.start()].strip(" ,.-")
            suffix = raw[m_city.start() :].strip(" ,.-")
            # Split suffix into city and optional state/country
            suffix_words = suffix.split()
            matched_city_text = m_city.group(1)
            rest_after_city = raw[m_city.end() :].strip(" ,.-")
            parts = [prefix, matched_city_text]
            if rest_after_city:
                parts.extend(rest_after_city.split())
            raw = ", ".join(p for p in parts if p)

    raw_parts = [_clean_segment(p) for p in raw.split(",") if _clean_segment(p)]

    detected_city: Optional[str] = None
    detected_state: Optional[str] = None
    kept_parts: list[str] = []
    seen_lower: set[str] = set()

    for part in raw_parts:
        low = part.lower()
        if low == "india":
            continue
        if low in _STATE_NAMES:
            detected_state = part.title()
            continue
        canon_city, canon_state = canonical_indian_city(part)
        if canon_state is not None:
            detected_city = canon_city
            detected_state = canon_state
            if canon_city.lower() not in seen_lower:
                kept_parts.append(canon_city)
                seen_lower.add(canon_city.lower())
            continue
        if low not in seen_lower:
            kept_parts.append(part)
            seen_lower.add(low)

    if detected_city is None and expected_city and expected_city.strip():
        canon_city, canon_state = canonical_indian_city(expected_city)
        if canon_city:
            detected_city = canon_city
            if canon_state:
                detected_state = canon_state
            if canon_city.lower() not in seen_lower:
                kept_parts.append(canon_city)
                seen_lower.add(canon_city.lower())

    if detected_state and detected_state.lower() not in seen_lower:
        kept_parts.append(detected_state)
        seen_lower.add(detected_state.lower())

    country_qualified = False
    if detected_city and "india" not in seen_lower:
        kept_parts.append("India")
        country_qualified = True

    loc = expected_locality
    if not loc and kept_parts and detected_city and kept_parts[0].lower() != detected_city.lower():
        if not expected_project_name or kept_parts[0].lower() != expected_project_name.strip().lower():
            loc = kept_parts[0]

    return NormalizedLocationQuery(
        normalized_query=", ".join(kept_parts) if kept_parts else raw,
        city=detected_city,
        state=detected_state,
        locality=loc,
        project_name=expected_project_name.strip() if expected_project_name and expected_project_name.strip() else None,
        country_qualified=country_qualified,
    )
