# -*- coding: utf-8 -*-
"""Official Geoapify Places v2 amenity category mapping and alias normalization."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from .models import UnsupportedAmenityCategoryError


@dataclass(frozen=True, slots=True)
class AmenityCategorySpec:
    """Normalized internal amenity category and its official Geoapify Places v2 ID."""

    canonical: str
    geoapify_category: str
    display_label: str


# Every Geoapify category below is verified against official Geoapify Places v2 docs:
# https://apidocs.geoapify.com/docs/places/
CANONICAL_AMENITY_CATEGORIES: Dict[str, AmenityCategorySpec] = {
    "hospitals": AmenityCategorySpec("hospitals", "healthcare.hospital", "Hospitals"),
    "clinics": AmenityCategorySpec("clinics", "healthcare.clinic_or_praxis", "Clinics"),
    "pharmacies": AmenityCategorySpec("pharmacies", "healthcare.pharmacy", "Pharmacies"),
    "schools": AmenityCategorySpec("schools", "education.school", "Schools"),
    "colleges": AmenityCategorySpec("colleges", "education.college", "Colleges"),
    "universities": AmenityCategorySpec("universities", "education.university", "Universities"),
    "metro_stations": AmenityCategorySpec("metro_stations", "public_transport.subway", "Metro Stations"),
    "railway_stations": AmenityCategorySpec("railway_stations", "public_transport.train", "Railway Stations"),
    "bus_stops": AmenityCategorySpec("bus_stops", "public_transport.bus", "Bus Stops"),
    "supermarkets": AmenityCategorySpec("supermarkets", "commercial.supermarket", "Supermarkets"),
    "shopping_malls": AmenityCategorySpec("shopping_malls", "commercial.shopping_mall", "Shopping Malls"),
    "parks": AmenityCategorySpec("parks", "leisure.park", "Parks"),
    "restaurants": AmenityCategorySpec("restaurants", "catering.restaurant", "Restaurants"),
    "banks": AmenityCategorySpec("banks", "service.financial.bank", "Banks"),
    "atms": AmenityCategorySpec("atms", "service.financial.atm", "ATMs"),
    "gyms": AmenityCategorySpec("gyms", "sport.fitness", "Gyms"),
}

_ALIASES: Dict[str, str] = {
    "hospital": "hospitals",
    "hospitals": "hospitals",
    "medical center": "hospitals",
    "medical centre": "hospitals",
    "clinic": "clinics",
    "clinics": "clinics",
    "doctor": "clinics",
    "pharmacy": "pharmacies",
    "pharmacies": "pharmacies",
    "chemist": "pharmacies",
    "medical store": "pharmacies",
    "school": "schools",
    "schools": "schools",
    "college": "colleges",
    "colleges": "colleges",
    "university": "universities",
    "universities": "universities",
    "metro": "metro_stations",
    "metro station": "metro_stations",
    "metro stations": "metro_stations",
    "subway": "metro_stations",
    "subway station": "metro_stations",
    "railway": "railway_stations",
    "railway station": "railway_stations",
    "railway stations": "railway_stations",
    "train station": "railway_stations",
    "bus": "bus_stops",
    "bus stop": "bus_stops",
    "bus stops": "bus_stops",
    "bus station": "bus_stops",
    "supermarket": "supermarkets",
    "supermarkets": "supermarkets",
    "grocery": "supermarkets",
    "grocery store": "supermarkets",
    "mall": "shopping_malls",
    "malls": "shopping_malls",
    "shopping mall": "shopping_malls",
    "shopping malls": "shopping_malls",
    "park": "parks",
    "parks": "parks",
    "garden": "parks",
    "restaurant": "restaurants",
    "restaurants": "restaurants",
    "dining": "restaurants",
    "bank": "banks",
    "banks": "banks",
    "atm": "atms",
    "atms": "atms",
    "gym": "gyms",
    "gyms": "gyms",
    "fitness": "gyms",
    "fitness center": "gyms",
    "fitness centre": "gyms",
}


def normalize_amenity_category(raw_category: str) -> AmenityCategorySpec:
    """Resolve a natural-language or canonical amenity name to a verified spec.

    Raises UnsupportedAmenityCategoryError rather than silently substituting an
    unrelated category.
    """
    if not isinstance(raw_category, str) or not raw_category.strip():
        raise UnsupportedAmenityCategoryError("Amenity category must be a non-empty string.")
    key = " ".join(raw_category.strip().lower().replace("_", " ").replace("-", " ").split())
    canonical = _ALIASES.get(key)
    if canonical is None:
        canonical = key.replace(" ", "_")
    spec = CANONICAL_AMENITY_CATEGORIES.get(canonical)
    if spec is None:
        raise UnsupportedAmenityCategoryError(
            f"Unsupported amenity category: {raw_category.strip()!r}"
        )
    return spec
