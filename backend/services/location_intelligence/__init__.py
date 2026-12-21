# -*- coding: utf-8 -*-
"""Provider-independent location intelligence package."""

from .categories import (
    CANONICAL_AMENITY_CATEGORIES,
    AmenityCategorySpec,
    normalize_amenity_category,
)
from .geoapify_provider import GeoapifyProvider
from .models import (
    DistanceType,
    GeocodedLocation,
    LocationAuthError,
    LocationBudgetExceededError,
    LocationDisabledError,
    LocationIntelligenceError,
    LocationNetworkError,
    LocationPrecision,
    LocationRateLimitError,
    LocationResolution,
    LocationResponseError,
    LocationTimeoutError,
    NearbyPlace,
    NearbyResult,
    ResolutionStatus,
    UnsupportedAmenityCategoryError,
    redact_secrets,
    validate_coordinates,
    validate_distance,
)
from .precision import classify_precision, normalize_city_name, select_best_candidate
from .runtime import close_location_service, get_location_service, reset_location_service
from .service import BoundedTTLCache, LocationIntelligenceService, LocationRequestBudget

__all__ = [
    "AmenityCategorySpec",
    "BoundedTTLCache",
    "CANONICAL_AMENITY_CATEGORIES",
    "DistanceType",
    "GeoapifyProvider",
    "GeocodedLocation",
    "LocationAuthError",
    "LocationBudgetExceededError",
    "LocationDisabledError",
    "LocationIntelligenceError",
    "LocationIntelligenceService",
    "LocationNetworkError",
    "LocationPrecision",
    "LocationRateLimitError",
    "LocationRequestBudget",
    "LocationResolution",
    "LocationResponseError",
    "LocationTimeoutError",
    "NearbyPlace",
    "NearbyResult",
    "ResolutionStatus",
    "UnsupportedAmenityCategoryError",
    "classify_precision",
    "close_location_service",
    "get_location_service",
    "normalize_amenity_category",
    "normalize_city_name",
    "redact_secrets",
    "reset_location_service",
    "select_best_candidate",
    "validate_coordinates",
    "validate_distance",
]
