# -*- coding: utf-8 -*-
"""Typed domain models, coordinate validation, and exceptions for location intelligence."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional, Tuple


class LocationPrecision(str, Enum):
    """Geographical precision of a resolved location or nearby-search origin."""

    PROPERTY = "property"
    PROJECT = "project"
    STREET = "street"
    LOCALITY = "locality"
    CITY = "city"
    UNKNOWN = "unknown"


class ResolutionStatus(str, Enum):
    """Outcome status of a location resolution request."""

    RESOLVED = "resolved"
    AMBIGUOUS = "ambiguous"
    UNRESOLVED = "unresolved"
    DISABLED = "disabled"
    ERROR = "error"


class DistanceType(str, Enum):
    """Explicit distance semantics (never misrepresent straight-line as travel distance)."""

    STRAIGHT_LINE_PROXIMITY = "straight_line_proximity"


class LocationIntelligenceError(Exception):
    """Base error for location intelligence operations."""


class LocationDisabledError(LocationIntelligenceError):
    """Location intelligence or requested provider is disabled or unconfigured."""


class LocationAuthError(LocationIntelligenceError):
    """Authentication or permission failure (HTTP 401/403)."""


class LocationRateLimitError(LocationIntelligenceError):
    """Rate limit or quota exceeded (HTTP 429)."""


class LocationTimeoutError(LocationIntelligenceError):
    """Upstream request timed out."""


class LocationNetworkError(LocationIntelligenceError):
    """Upstream transport/connection failure."""


class LocationResponseError(LocationIntelligenceError):
    """HTTP 4xx/5xx or malformed/invalid upstream payload."""

    def __init__(self, message: str, *, status_code: Optional[int] = None) -> None:
        self.status_code = status_code
        super().__init__(message)


class LocationBudgetExceededError(LocationIntelligenceError):
    """Conversation-level external location request budget exhausted."""


class UnsupportedAmenityCategoryError(LocationIntelligenceError):
    """Requested amenity category is not mapped to a verified provider category."""


_API_KEY_PARAM_RE = re.compile(r"([?&](?:apiKey|access_token)=)[^&\s]+", re.IGNORECASE)


def redact_secrets(text: str, secret: str = "") -> str:
    """Strip query-string credentials and exact secret values from text."""
    cleaned = _API_KEY_PARAM_RE.sub(r"\1[REDACTED]", str(text or ""))
    if secret and secret.strip():
        cleaned = cleaned.replace(secret.strip(), "[REDACTED]")
    return cleaned


def validate_coordinates(
    latitude: Any,
    longitude: Any,
) -> Tuple[Optional[float], Optional[float]]:
    """Validate latitude/longitude pairs, rejecting non-finite or out-of-range values.

    Preserves valid zero-valued coordinates (0.0, 0.0) and returns (None, None)
    when either coordinate is missing or invalid.
    """
    if (
        latitude is None
        or longitude is None
        or isinstance(latitude, bool)
        or isinstance(longitude, bool)
    ):
        return None, None
    try:
        lat = float(latitude)
        lon = float(longitude)
    except (TypeError, ValueError):
        return None, None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None, None
    if lat < -90.0 or lat > 90.0 or lon < -180.0 or lon > 180.0:
        return None, None
    return lat, lon


def validate_distance(raw_distance: Any) -> Optional[float]:
    """Return finite non-negative distance in metres, or None when missing/invalid."""
    if raw_distance is None or isinstance(raw_distance, bool):
        return None
    try:
        dist = float(raw_distance)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(dist) or dist < 0.0:
        return None
    return dist


@dataclass(frozen=True, slots=True)
class GeocodedLocation:
    """Normalized geocoding candidate with explicit precision and provider metadata."""

    formatted_address: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    name: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    country: Optional[str] = None
    postcode: Optional[str] = None
    locality: Optional[str] = None
    result_type: Optional[str] = None
    match_type: Optional[str] = None
    confidence: Optional[float] = None
    provider: str = ""
    provider_place_id: Optional[str] = None
    precision: LocationPrecision = LocationPrecision.UNKNOWN

    @property
    def has_coordinates(self) -> bool:
        return self.latitude is not None and self.longitude is not None


@dataclass(frozen=True, slots=True)
class LocationResolution:
    """Outcome of resolving a location, project, or property address."""

    status: ResolutionStatus
    query: str
    selected: Optional[GeocodedLocation] = None
    candidates: tuple[GeocodedLocation, ...] = field(default_factory=tuple)
    precision: LocationPrecision = LocationPrecision.UNKNOWN
    provider: str = ""
    cached: bool = False
    reason: Optional[str] = None


@dataclass(frozen=True, slots=True)
class NearbyPlace:
    """One nearby point of interest returned by a location provider."""

    name: Optional[str] = None
    category: Optional[str] = None
    address: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    distance_meters: Optional[float] = None
    provider: str = ""
    provider_place_id: Optional[str] = None


@dataclass(frozen=True, slots=True)
class NearbyResult:
    """Nearby facilities result retaining origin reference, precision, and distance type."""

    places: tuple[NearbyPlace, ...] = field(default_factory=tuple)
    category: str = ""
    origin: Optional[GeocodedLocation] = None
    origin_precision: LocationPrecision = LocationPrecision.UNKNOWN
    distance_type: DistanceType = DistanceType.STRAIGHT_LINE_PROXIMITY
    provider: str = ""
    radius_meters: int = 0
    cached: bool = False
    error: Optional[str] = None
