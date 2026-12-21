# -*- coding: utf-8 -*-
"""Conservative deterministic intent parser for unambiguous amenity-only turns."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from backend.services.location_intelligence.categories import normalize_amenity_category

# Safeguard exclusions: never intercept property discovery, internal building amenities,
# comparison, shortlist/interest, callback, consent, or requirement-update turns.
_PROPERTY_SEARCH_EXCLUSION_RE = re.compile(
    r"\b(?:"
    r"\d\s*bhk|bhk|1\s*rk|"
    r"apartment|apartments|flat|flats|house|houses|villa|villas|plot|plots|"
    r"propert(?:y|ies)\s+(?:near|in|around|under|below|above|with|for)|"
    r"buy|rent|lease|budget|crore|lakh|lakhs|under\s+rs|"
    r"don'?t\s+want|do\s+not\s+want|avoid|exclude"
    r")\b",
    re.IGNORECASE,
)
_INTERNAL_AMENITY_EXCLUSION_RE = re.compile(
    r"\b(?:"
    r"swimming\s+pool|club\s*house|power\s+backup|lift|elevator|"
    r"cctv|security|play\s+area|car\s+parking|parking|terrace|balcony|"
    r"does\s+(?:this|the)\s+(?:apartment|flat|property|project|building)\s+have|"
    r"amenities\s+(?:in|inside|within)\s+(?:this|the)\s+(?:apartment|flat|property|project|building)"
    r")\b",
    re.IGNORECASE,
)
_WORKFLOW_EXCLUSION_RE = re.compile(
    r"\b(?:"
    r"compare|comparison|cheapest|most\s+expensive|"
    r"save|shortlist|interested\s+in|withdraw|"
    r"callback|call\s+me|schedule|reschedule|cancel|"
    r"consent|register|phone|email|"
    r"change\s+my\s+preferred|update\s+my\s+(?:preferred|budget|requirement)|"
    r"tell\s+me\s+about\s+property\s+id\s+\d+|details\s+(?:of|for)\s+property"
    r")\b",
    re.IGNORECASE,
)

# Compositional amenity category tokens
_CATEGORY_PHRASES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("metro_stations", re.compile(r"\bmetro(?:\s+stations?)?\b", re.IGNORECASE)),
    ("railway_stations", re.compile(r"\b(?:railway|train)\s+stations?\b", re.IGNORECASE)),
    ("bus_stops", re.compile(r"\bbus\s+(?:stops?|stations?)\b", re.IGNORECASE)),
    ("shopping_malls", re.compile(r"\b(?:shopping\s+)?malls?\b", re.IGNORECASE)),
    ("hospitals", re.compile(r"\bhospitals?\b", re.IGNORECASE)),
    ("clinics", re.compile(r"\bclinics?\b", re.IGNORECASE)),
    ("pharmacies", re.compile(r"\b(?:pharmac(?:y|ies)|chemists?|medical\s+stores?)\b", re.IGNORECASE)),
    ("schools", re.compile(r"\bschools?\b", re.IGNORECASE)),
    ("colleges", re.compile(r"\bcolleges?\b", re.IGNORECASE)),
    ("universities", re.compile(r"\buniversit(?:y|ies)\b", re.IGNORECASE)),
    ("supermarkets", re.compile(r"\b(?:supermarkets?|grocery\s+stores?)\b", re.IGNORECASE)),
    ("parks", re.compile(r"\bparks?\b", re.IGNORECASE)),
    ("restaurants", re.compile(r"\brestaurants?\b", re.IGNORECASE)),
    ("banks", re.compile(r"\bbanks?\b", re.IGNORECASE)),
    ("atms", re.compile(r"\batms?\b", re.IGNORECASE)),
    ("gyms", re.compile(r"\bgyms?\b", re.IGNORECASE)),
)

_RADIUS_WORDS: dict[str, int] = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}

_RADIUS_RE = re.compile(
    r"\bwithin\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d+(?:\.\d+)?)\s*(kms?|kilometres?|kilometers?|m|metres?|meters?)\b",
    re.IGNORECASE,
)
_LIMIT_WORDS = {
    "one": 1, "1": 1,
    "two": 2, "2": 2,
    "three": 3, "3": 3,
    "four": 4, "4": 4,
    "five": 5, "5": 5,
    "six": 6, "6": 6,
    "seven": 7, "7": 7,
    "eight": 8, "8": 8,
    "nine": 9, "9": 9,
    "ten": 10, "10": 10,
}
_LIMIT_RE = re.compile(
    r"\b(?:nearest|closest|top)\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\b",
    re.IGNORECASE,
)
_EXPLICIT_PROP_ID_RE = re.compile(
    r"\b(?:property\s+id\s*(?:is\s*)?|id\s*(?:is\s*)?[:#]?\s*)(\d{3,10})\b",
    re.IGNORECASE,
)
_PROPERTY_REF_RE = re.compile(
    r"\b(?:near|nearby|around|close\s+to|by|from)\s+(?:the\s+)?"
    r"(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|last|"
    r"this\s+(?:specific\s+)?(?:property|apartment|flat|listing|home)|"
    r"that\s+(?:specific\s+)?(?:property|apartment|flat|listing|home)|"
    r"the\s+(?:property|apartment|flat|listing)\s+(?:you\s+)?(?:just\s+)?showed\s+me|"
    r"previously\s+viewed|"
    r"property\s*(?:number|no\.?|#)?\s*(?:\d{1,2}|one|two|three|four|five))"
    r"(?:\s+(?:property|listing|option|one))?\b",
    re.IGNORECASE,
)
_STANDALONE_DEICTIC_PROP_RE = re.compile(
    r"\b(?:this\s+(?:specific\s+)?(?:property|apartment|flat|listing)|"
    r"the\s+(?:apartment|flat|property|listing)\s+(?:you\s+)?(?:just\s+)?showed\s+me)\b",
    re.IGNORECASE,
)
_FALLBACK_ACCEPT_RE = re.compile(
    r"^(?:yes|yeah|yep|sure|okay|ok|please|go\s+ahead|show\s+(?:nearby\s+)?[a-z\s]*there)\b",
    re.IGNORECASE,
)
_FALLBACK_REJECT_RE = re.compile(
    r"^(?:no|nope|nah|only\s+this\s+property|never\s+mind|cancel)\b",
    re.IGNORECASE,
)
_PROJECT_PREFIX_RE = re.compile(
    r"^(?:Prestige|Brigade|Sobha|Godrej|Purva|Puravankara|Mantri|Embassy|"
    r"Salarpuria|Sattva|Total\s+Environment|Lodha|DLF|Oberoi|Tata|Adarsh|Assetz)\b",
    re.IGNORECASE,
)
_PLACE_CLAUSE_RE = re.compile(
    r"\b(?:near|around|close\s+to|in)\s+(?!within\b)([A-Za-z0-9][A-Za-z0-9\s,.'-]{1,100}?)\s*(?:\?|$|\bwithin\b)",
    re.IGNORECASE,
)
_NON_PLACE_FILLER_RE = re.compile(
    r"^(?:this\s+project|this\s+area|this\s+place|that\s+area|here|there|me|us|it|nearby|anywhere|somewhere|around\s+here)$",
    re.IGNORECASE,
)
_FOLLOWUP_ONLY_CUES_RE = re.compile(
    r"\b(?:what\s+about|how\s+about|and|any|are\s+there|is\s+there|show|within|again|nearby|nearest|closest|around\s+here)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class DeterministicAmenityIntent:
    """Parsed unambiguous amenity-only request ready for execute_nearby_amenities."""

    location: Optional[str] = None
    project_name: Optional[str] = None
    city: Optional[str] = None
    property_reference: Optional[str] = None
    categories: tuple[str, ...] = ()
    radius: int = 3000
    limit: int = 5
    use_context: bool = True
    fallback_decision: Optional[str] = None  # "accept" | "reject" | None


def _extract_categories(text: str) -> list[str]:
    found: list[str] = []
    for canon, pat in _CATEGORY_PHRASES:
        if pat.search(text):
            spec = normalize_amenity_category(canon)
            if spec.canonical not in found:
                found.append(spec.canonical)
    return found


def _extract_radius(text: str) -> Optional[int]:
    m = _RADIUS_RE.search(text)
    if not m:
        return None
    raw_num = m.group(1).lower()
    val = float(_RADIUS_WORDS[raw_num]) if raw_num in _RADIUS_WORDS else float(raw_num)
    unit = m.group(2).lower()
    metres = round(val * 1000.0) if unit.startswith("k") else round(val)
    return max(100, min(metres, 10000))


def _extract_limit(text: str) -> Optional[int]:
    m = _LIMIT_RE.search(text)
    if not m:
        return None
    tok = m.group(1).lower()
    num = _LIMIT_WORDS.get(tok)
    if num is None and tok.isdigit():
        num = int(tok)
    if num is None:
        return None
    return max(1, min(num, 10))


def parse_deterministic_amenity_intent(
    incoming_message: str,
    *,
    prior_location_context: Optional[dict[str, Any]] = None,
    has_displayed_properties: bool = False,
) -> Optional[DeterministicAmenityIntent]:
    """Return a DeterministicAmenityIntent only when the amenity-only intent is unambiguous."""
    text = " ".join((incoming_message or "").split())
    if not text or len(text) > 220:
        return None

    # Strict safeguard exclusions (strip deictic "this apartment"/"this flat" before property-search check)
    text_for_search_check = _STANDALONE_DEICTIC_PROP_RE.sub("", text)
    if _PROPERTY_SEARCH_EXCLUSION_RE.search(text_for_search_check):
        return None
    if _INTERNAL_AMENITY_EXCLUSION_RE.search(text):
        return None
    if _WORKFLOW_EXCLUSION_RE.search(text):
        return None

    categories = _extract_categories(text)
    radius = _extract_radius(text)
    limit = _extract_limit(text) or 5

    # 0. Pending locality fallback confirmation ("Yes" / "Sure" / "No" / "Only this property")
    if isinstance(prior_location_context, dict) and prior_location_context.get("status") == "pending_locality_fallback":
        if _FALLBACK_ACCEPT_RE.search(text) and not _STANDALONE_DEICTIC_PROP_RE.search(text) and not _EXPLICIT_PROP_ID_RE.search(text):
            fb_loc = str(prior_location_context.get("fallback_locality") or "").strip()
            if fb_loc:
                fb_cats = categories or [str(c) for c in (prior_location_context.get("categories") or []) if str(c).strip()] or ["hospitals"]
                fb_rad = radius or int(prior_location_context.get("radius") or 3000)
                return DeterministicAmenityIntent(
                    location=fb_loc,
                    categories=tuple(fb_cats),
                    radius=fb_rad,
                    limit=limit,
                    use_context=False,
                    fallback_decision="accept",
                )
        if _FALLBACK_REJECT_RE.search(text) and not categories and not _EXPLICIT_PROP_ID_RE.search(text):
            return DeterministicAmenityIntent(
                fallback_decision="reject",
                use_context=False,
            )

    # A. Explicit property ID authorized within conversation ("property ID 18189")
    m_pid = _EXPLICIT_PROP_ID_RE.search(text)
    if m_pid and categories:
        return DeterministicAmenityIntent(
            property_reference=m_pid.group(1),
            categories=tuple(categories),
            radius=radius or 3000,
            limit=limit,
            use_context=False,
        )

    # B & C. Explicit ordinal or deictic property reference ("nearby this property", "near the second property")
    m_prop = _PROPERTY_REF_RE.search(text)
    if m_prop and categories:
        if not has_displayed_properties:
            return None
        return DeterministicAmenityIntent(
            property_reference=m_prop.group(1).strip(),
            categories=tuple(categories),
            radius=radius or 3000,
            limit=limit,
            use_context=False,
        )
    if _STANDALONE_DEICTIC_PROP_RE.search(text) and categories:
        if not has_displayed_properties:
            return None
        return DeterministicAmenityIntent(
            property_reference="this property",
            categories=tuple(categories),
            radius=radius or 3000,
            limit=limit,
            use_context=False,
        )

    # 2. Explicit place clause (e.g. "What hospitals are near Whitefield, Bengaluru?")
    m_place = _PLACE_CLAUSE_RE.search(text)
    if m_place and categories:
        place_raw = m_place.group(1).strip(" ,.-?")
        if _NON_PLACE_FILLER_RE.match(place_raw):
            place_raw = ""
        else:
            place_raw = re.sub(
                r"\b(?:this\s+project|this\s+area|around\s+here|here|there)\b",
                "",
                place_raw,
                flags=re.IGNORECASE,
            ).strip(" ,.-?")
        if not place_raw and prior_location_context:
            # e.g. "Are there pharmacies around this project?" or "Any metro around here?"
            return DeterministicAmenityIntent(
                categories=tuple(categories),
                radius=radius or int(prior_location_context.get("radius") or 3000),
                limit=limit,
                use_context=True,
            )
        if place_raw:
            parts = [p.strip() for p in place_raw.split(",") if p.strip()]
            if parts and _PROJECT_PREFIX_RE.search(parts[0]):
                proj = parts[0]
                loc = parts[1] if len(parts) >= 3 else (parts[1] if len(parts) == 2 else None)
                city = parts[2] if len(parts) >= 3 else None
                return DeterministicAmenityIntent(
                    project_name=proj,
                    location=loc,
                    city=city,
                    categories=tuple(categories),
                    radius=radius or 3000,
                    limit=limit,
                    use_context=False,
                )
            return DeterministicAmenityIntent(
                location=place_raw,
                categories=tuple(categories),
                radius=radius or 3000,
                limit=limit,
                use_context=False,
            )

    # 3. Contextual follow-ups (category-only, radius-only, or category+radius)
    if isinstance(prior_location_context, dict) and prior_location_context.get("status") in {
        "resolved",
        "pending_clarification",
    }:
        if categories or radius is not None:
            # Ensure no unparsed place name is lurking after "near"/"in"/"around"
            m_after = re.search(r"\b(?:near|around|close\s+to|in)\s+([A-Z][A-Za-z0-9\s,.'-]+)", text)
            if not m_after or _NON_PLACE_FILLER_RE.match(m_after.group(1).strip(" ,.-?")):
                prior_cats = prior_location_context.get("categories") or []
                eff_cats = categories or [str(c) for c in prior_cats if str(c).strip()] or ["hospitals", "schools", "metro_stations"]
                eff_radius = radius if radius is not None else int(prior_location_context.get("radius") or 3000)
                if _FOLLOWUP_ONLY_CUES_RE.search(text) or len(text.split()) <= 10:
                    return DeterministicAmenityIntent(
                        categories=tuple(eff_cats),
                        radius=eff_radius,
                        limit=limit,
                        use_context=True,
                    )

    return None
