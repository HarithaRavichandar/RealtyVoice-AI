# -*- coding: utf-8 -*-
"""Geographical precision classification and candidate validation rules."""

from __future__ import annotations

import math
import re
from typing import Optional, Sequence

from .models import (
    GeocodedLocation,
    LocationPrecision,
    LocationResolution,
    ResolutionStatus,
)

_CITY_ALIASES: dict[str, str] = {
    "bangalore": "bengaluru",
    "bengaluru": "bengaluru",
    "gurgaon": "gurugram",
    "gurugram": "gurugram",
    "bombay": "mumbai",
    "mumbai": "mumbai",
    "new delhi": "delhi",
    "delhi": "delhi",
    "calcutta": "kolkata",
    "kolkata": "kolkata",
    "madras": "chennai",
    "chennai": "chennai",
    "poona": "pune",
    "pune": "pune",
}

_STOP_WORDS = {"in", "at", "near", "bangalore", "bengaluru", "india", "road", "rd"}


def normalize_city_name(city: Optional[str]) -> str:
    """Normalize Indian city aliases (e.g. Bangalore <-> Bengaluru)."""
    if not city:
        return ""
    cleaned = " ".join(re.sub(r"[^a-z0-9\s]", " ", city.lower()).split())
    return _CITY_ALIASES.get(cleaned, cleaned)


def _tokens(text: Optional[str]) -> set[str]:
    if not text:
        return set()
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) >= 2 and t not in _STOP_WORDS}


def cities_consistent(expected_city: Optional[str], candidate_city: Optional[str]) -> bool:
    """Return True if candidate_city matches expected_city (with alias support)."""
    if not expected_city or not expected_city.strip():
        return True
    if not candidate_city or not candidate_city.strip():
        return False
    return normalize_city_name(expected_city) == normalize_city_name(candidate_city)


def classify_precision(
    candidate: GeocodedLocation,
    *,
    requested_query: str = "",
    expected_city: Optional[str] = None,
    expected_project_name: Optional[str] = None,
) -> LocationPrecision:
    """Classify geographical precision without relying on confidence alone."""
    if not candidate.has_coordinates:
        return LocationPrecision.UNKNOWN

    if expected_city and not cities_consistent(expected_city, candidate.city):
        return LocationPrecision.UNKNOWN

    rtype = (candidate.result_type or "").strip().lower()
    mtype = (candidate.match_type or "").strip().lower()

    if rtype in {"building", "house", "address"} and mtype == "full_match":
        return LocationPrecision.PROPERTY

    if rtype in {"suburb", "district", "quarter", "neighbourhood"}:
        if mtype in {"full_match", "match_by_city_or_district"}:
            return LocationPrecision.LOCALITY
        return LocationPrecision.UNKNOWN

    if rtype == "street":
        if mtype == "full_match":
            return LocationPrecision.STREET
        return LocationPrecision.UNKNOWN

    if rtype == "city":
        return LocationPrecision.CITY

    if rtype == "amenity":
        # Inner-part amenity matches (e.g. Electronic City, Bengaluru -> amenity + inner_part)
        # must NOT be accepted as accurate locality centres.
        if mtype == "inner_part":
            return LocationPrecision.UNKNOWN
        if mtype == "full_match":
            # Named project requires full distinctive identity consistency so similar
            # project names (e.g. "Prestige Lakeside" vs "Prestige Shantiniketan")
            # cannot falsely match on a shared builder prefix.
            cand_tokens = _tokens(candidate.name) | _tokens(candidate.formatted_address)
            if expected_project_name and expected_project_name.strip():
                proj_tokens = _tokens(expected_project_name)
                if proj_tokens and proj_tokens.issubset(cand_tokens):
                    return LocationPrecision.PROJECT
                return LocationPrecision.UNKNOWN
            cand_name_tokens = _tokens(candidate.name)
            query_tokens = _tokens(requested_query)
            if cand_name_tokens and query_tokens and cand_name_tokens.issubset(query_tokens):
                return LocationPrecision.PROJECT
        return LocationPrecision.UNKNOWN

    return LocationPrecision.UNKNOWN


def _haversine_meters(a: GeocodedLocation, b: GeocodedLocation) -> float:
    if not (a.has_coordinates and b.has_coordinates):
        return 0.0
    lat1, lon1 = math.radians(a.latitude), math.radians(a.longitude)  # type: ignore[arg-type]
    lat2, lon2 = math.radians(b.latitude), math.radians(b.longitude)  # type: ignore[arg-type]
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6_371_000.0 * 2.0 * math.asin(math.sqrt(min(1.0, h)))


def select_best_candidate(
    candidates: Sequence[GeocodedLocation],
    *,
    query: str,
    expected_city: Optional[str] = None,
    expected_project_name: Optional[str] = None,
    provider: str = "",
) -> LocationResolution:
    """Validate candidates, detect ambiguity, and select the best precise match."""
    if not candidates:
        return LocationResolution(
            status=ResolutionStatus.UNRESOLVED,
            query=query,
            candidates=(),
            precision=LocationPrecision.UNKNOWN,
            provider=provider,
            reason="No geocoding candidates returned.",
        )

    precision_rank = {
        LocationPrecision.PROPERTY: 5,
        LocationPrecision.PROJECT: 4,
        LocationPrecision.STREET: 3,
        LocationPrecision.LOCALITY: 2,
        LocationPrecision.CITY: 1,
        LocationPrecision.UNKNOWN: 0,
    }

    scored: list[tuple[int, float, GeocodedLocation]] = []
    enriched: list[GeocodedLocation] = []
    for cand in candidates:
        prec = classify_precision(
            cand,
            requested_query=query,
            expected_city=expected_city,
            expected_project_name=expected_project_name,
        )
        updated = GeocodedLocation(
            formatted_address=cand.formatted_address,
            latitude=cand.latitude,
            longitude=cand.longitude,
            name=cand.name,
            city=cand.city,
            state=cand.state,
            country=cand.country,
            postcode=cand.postcode,
            locality=cand.locality,
            result_type=cand.result_type,
            match_type=cand.match_type,
            confidence=cand.confidence,
            provider=cand.provider or provider,
            provider_place_id=cand.provider_place_id,
            precision=prec,
        )
        enriched.append(updated)
        if prec != LocationPrecision.UNKNOWN:
            conf = float(updated.confidence) if updated.confidence is not None else 0.0
            scored.append((precision_rank[prec], conf, updated))

    if not scored:
        return LocationResolution(
            status=ResolutionStatus.UNRESOLVED,
            query=query,
            candidates=tuple(enriched),
            precision=LocationPrecision.UNKNOWN,
            provider=provider,
            reason="No candidate met geographical precision and city validation rules.",
        )

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    top_rank, top_conf, top_cand = scored[0]

    # Project queries must not silently downgrade to locality-only results without permission.
    if (
        expected_project_name
        and expected_project_name.strip()
        and top_cand.precision in {LocationPrecision.LOCALITY, LocationPrecision.CITY}
    ):
        return LocationResolution(
            status=ResolutionStatus.UNRESOLVED,
            query=query,
            candidates=tuple(enriched),
            precision=LocationPrecision.UNKNOWN,
            provider=provider,
            reason="project_downgrade_requires_confirmation",
        )

    # Ambiguity detection: another valid candidate at the same precision rank with
    # nearly identical confidence (>= top - 0.05) located > 1,500m away.
    for rank, conf, other in scored[1:]:
        if rank == top_rank and (top_conf - conf) <= 0.05:
            if _haversine_meters(top_cand, other) > 1500.0:
                return LocationResolution(
                    status=ResolutionStatus.AMBIGUOUS,
                    query=query,
                    selected=None,
                    candidates=tuple(enriched),
                    precision=LocationPrecision.UNKNOWN,
                    provider=provider,
                    reason="Multiple distinct locations matched with similar confidence.",
                )

    return LocationResolution(
        status=ResolutionStatus.RESOLVED,
        query=query,
        selected=top_cand,
        candidates=tuple(enriched),
        precision=top_cand.precision,
        provider=provider,
        reason=None,
    )
