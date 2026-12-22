# -*- coding: utf-8 -*-
"""Offline, deterministic, versioned historical property enrichment pipeline."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from ..models.property import Property
from ..models.property_enrichment import PropertyEnrichment
from .schema_upgrades import ensure_property_enrichments_table

EXTRACTION_VERSION = "7i53.v3"

PROVENANCE_VALID = "VALID"
PROVENANCE_MISSING = "MISSING"
PROVENANCE_UNRECOGNIZED = "UNRECOGNIZED"
PROVENANCE_INVALID = "INVALID"
PROVENANCE_AMBIGUOUS = "AMBIGUOUS"
PROVENANCE_CONFLICTING = "CONFLICTING"

SYNTHETIC_SOURCE_NAMES = frozenset({"synthetic", "synthetic_demo", "demo"})

PROTECTED_DATABASE_FILENAMES = frozenset(
    {
        "phase7g_manual_acceptance.db",
        "phase7h_visual_review.db",
        "phase7i41_manual_browser.db",
        "manual_test.db",
        "realtyvoice.db",
        "realtyvoice_test.db",
    }
)

_PLACEHOLDER_STRINGS = frozenset(
    {
        "",
        "none",
        "null",
        "nil",
        "n/a",
        "na",
        "nan",
        "-",
        "--",
        "---",
        "not available",
        "not_available",
        "notapplicable",
        "not applicable",
        "tbd",
    }
)

_FURNISHING_MAP = {
    "fully furnished": "fully_furnished",
    "fully_furnished": "fully_furnished",
    "fully-furnished": "fully_furnished",
    "furnished": "furnished",
    "semi-furnished": "semi_furnished",
    "semi furnished": "semi_furnished",
    "semi_furnished": "semi_furnished",
    "semifurnished": "semi_furnished",
    "unfurnished": "unfurnished",
    "un-furnished": "unfurnished",
    "un furnished": "unfurnished",
    "bare shell": "bare_shell",
    "bare_shell": "bare_shell",
    "bare-shell": "bare_shell",
    "raw": "bare_shell",
    "unknown": "unknown",
}

_OWNERSHIP_MAP = {
    "freehold": "freehold",
    "leasehold": "leasehold",
    "co-operative society": "cooperative_society",
    "cooperative society": "cooperative_society",
    "co operative society": "cooperative_society",
    "power of attorney": "power_of_attorney",
    "poa": "power_of_attorney",
}

_TRANSACTION_MAP = {
    "resale": "resale",
    "new property": "new_property",
    "new booking": "new_property",
    "new": "new_property",
    "rent/lease": "rent_lease",
    "rent": "rent_lease",
    "lease": "rent_lease",
    "other": "other",
}

_POSSESSION_MAP = {
    "ready to move": "ready_to_move",
    "ready_to_move": "ready_to_move",
    "under construction": "under_construction",
    "under_construction": "under_construction",
}

_FACING_MAP = {
    "north": "north",
    "n": "north",
    "south": "south",
    "s": "south",
    "east": "east",
    "e": "east",
    "west": "west",
    "w": "west",
    "north east": "north_east",
    "northeast": "north_east",
    "ne": "north_east",
    "north west": "north_west",
    "northwest": "north_west",
    "nw": "north_west",
    "south east": "south_east",
    "southeast": "south_east",
    "se": "south_east",
    "south west": "south_west",
    "southwest": "south_west",
    "sw": "south_west",
}

_AREA_FACTORS: dict[str, tuple[str, Decimal]] = {
    "sqft": ("sqft", Decimal("1")),
    "sq ft": ("sqft", Decimal("1")),
    "sq.ft": ("sqft", Decimal("1")),
    "sq.ft.": ("sqft", Decimal("1")),
    "sft": ("sqft", Decimal("1")),
    "square feet": ("sqft", Decimal("1")),
    "square foot": ("sqft", Decimal("1")),
    "sqm": ("sqm", Decimal("10.7639104167")),
    "sq m": ("sqm", Decimal("10.7639104167")),
    "sq.m": ("sqm", Decimal("10.7639104167")),
    "sq.m.": ("sqm", Decimal("10.7639104167")),
    "sqmt": ("sqm", Decimal("10.7639104167")),
    "square meter": ("sqm", Decimal("10.7639104167")),
    "square meters": ("sqm", Decimal("10.7639104167")),
    "square metre": ("sqm", Decimal("10.7639104167")),
    "square metres": ("sqm", Decimal("10.7639104167")),
    "sqyd": ("sqyd", Decimal("9")),
    "sq yd": ("sqyd", Decimal("9")),
    "sq.yd": ("sqyd", Decimal("9")),
    "sq.yd.": ("sqyd", Decimal("9")),
    "sqyrd": ("sqyd", Decimal("9")),
    "square yard": ("sqyd", Decimal("9")),
    "square yards": ("sqyd", Decimal("9")),
    "acre": ("acres", Decimal("43560")),
    "acres": ("acres", Decimal("43560")),
    "cent": ("cents", Decimal("435.6")),
    "cents": ("cents", Decimal("435.6")),
}

_QUANTIZE_2 = Decimal("0.01")


def _clean_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return _clean_whitespace(value).lower() in _PLACEHOLDER_STRINGS
    return False


def _parse_metadata(raw_metadata: Any) -> tuple[dict[str, Any], list[str]]:
    if raw_metadata is None:
        return {}, []
    if isinstance(raw_metadata, dict):
        return dict(raw_metadata), []
    if isinstance(raw_metadata, str):
        stripped = raw_metadata.strip()
        if not stripped:
            return {}, []
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            return {}, ["malformed_raw_source_metadata"]
        if isinstance(parsed, dict):
            return parsed, []
        return {}, ["non_object_raw_source_metadata"]
    return {}, ["unsupported_raw_source_metadata_type"]


def compute_source_fingerprint(prop_row: Property) -> str:
    """Compute a deterministic SHA-256 fingerprint of the property's source inputs."""
    raw_meta = prop_row.raw_source_metadata
    if isinstance(raw_meta, dict):
        canonical_meta: Any = raw_meta
    elif isinstance(raw_meta, str):
        try:
            canonical_meta = json.loads(raw_meta)
        except (ValueError, TypeError):
            canonical_meta = raw_meta
    else:
        canonical_meta = None

    payload = {
        "project_name": prop_row.project_name,
        "location": prop_row.location,
        "property_type": prop_row.property_type,
        "configuration": prop_row.configuration,
        "listing_price": str(prop_row.listing_price) if prop_row.listing_price is not None else None,
        "price_min": str(prop_row.price_min) if prop_row.price_min is not None else None,
        "price_max": str(prop_row.price_max) if prop_row.price_max is not None else None,
        "availability_status": prop_row.availability_status,
        "source_name": prop_row.source_name,
        "source_record_id": prop_row.source_record_id,
        "raw_source_metadata": canonical_meta,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def normalize_title(raw: Any) -> tuple[Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, PROVENANCE_MISSING, []
    if not isinstance(raw, str):
        return None, PROVENANCE_INVALID, ["invalid_title_type"]
    cleaned = _clean_whitespace(raw)
    if not cleaned:
        return None, PROVENANCE_MISSING, []
    return cleaned, PROVENANCE_VALID, []


def normalize_furnishing(raw: Any) -> tuple[Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, PROVENANCE_MISSING, []
    if not isinstance(raw, str):
        return None, PROVENANCE_INVALID, ["invalid_furnishing_type"]
    key = _clean_whitespace(raw).lower()
    mapped = _FURNISHING_MAP.get(key)
    if mapped is not None:
        return mapped, PROVENANCE_VALID, []
    return None, PROVENANCE_UNRECOGNIZED, [f"unrecognized_furnishing:{key}"]


def parse_count_field(raw: Any, field_name: str) -> tuple[Optional[int], bool, str, list[str]]:
    """Parse integer or open-ended ('> 10', '4+') counts while rejecting booleans/negatives."""
    if isinstance(raw, bool):
        return None, False, PROVENANCE_INVALID, [f"boolean_not_allowed:{field_name}"]
    if _is_placeholder(raw):
        return None, False, PROVENANCE_MISSING, []

    if isinstance(raw, int):
        if raw < 0:
            return None, False, PROVENANCE_INVALID, [f"negative_count:{field_name}"]
        return raw, False, PROVENANCE_VALID, []

    if isinstance(raw, float):
        if not math.isfinite(raw) or raw < 0 or not raw.is_integer():
            return None, False, PROVENANCE_INVALID, [f"invalid_float_count:{field_name}"]
        return int(raw), False, PROVENANCE_VALID, []

    if not isinstance(raw, str):
        return None, False, PROVENANCE_INVALID, [f"invalid_count_type:{field_name}"]

    cleaned = _clean_whitespace(raw)
    if cleaned.lower() in {"true", "false"}:
        return None, False, PROVENANCE_INVALID, [f"boolean_not_allowed:{field_name}"]

    open_gt = re.fullmatch(r">\s*(\d+)", cleaned)
    if open_gt:
        return int(open_gt.group(1)) + 1, True, PROVENANCE_VALID, []

    open_plus = re.fullmatch(r"(\d+)\s*\+", cleaned)
    if open_plus:
        return int(open_plus.group(1)), True, PROVENANCE_VALID, []

    if re.fullmatch(r"-\d+", cleaned):
        return None, False, PROVENANCE_INVALID, [f"negative_count:{field_name}"]

    if re.fullmatch(r"\d+", cleaned):
        return int(cleaned), False, PROVENANCE_VALID, []

    return None, False, PROVENANCE_INVALID, [f"malformed_count:{field_name}:{cleaned}"]


def _parse_single_floor_token(token: str) -> tuple[Optional[int], Optional[str], Optional[str]]:
    low = _clean_whitespace(token).lower()
    if low in {"ground", "g", "ground floor"}:
        return 0, "ground", None
    if low in {"lower basement", "lb"}:
        return -2, "lower_basement", None
    if low in {"upper basement", "ub"}:
        return -1, "upper_basement", None
    if low in {"basement", "b"}:
        return -1, "basement", None
    if low in {"stilt"}:
        return 0, "stilt", None
    if low in {"mezzanine"}:
        return None, "mezzanine", None
    if low in {"penthouse"}:
        return None, "penthouse", None
    if low in {"top"}:
        return None, "top", None
    if re.fullmatch(r"\d+", low):
        val = int(low)
        cat = "ground" if val == 0 else "numbered"
        return val, cat, None
    if re.fullmatch(r"-\d+", low):
        return None, None, "negative_floor_number"
    return None, None, "unrecognized_floor_token"


def normalize_floor(
    raw: Any,
) -> tuple[Optional[int], Optional[int], Optional[str], Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, None, None, None, PROVENANCE_MISSING, []
    if isinstance(raw, bool):
        return None, None, None, None, PROVENANCE_INVALID, ["boolean_not_allowed:floor"]
    if isinstance(raw, int):
        if raw < 0:
            return None, None, None, str(raw), PROVENANCE_INVALID, ["negative_floor_number"]
        cat = "ground" if raw == 0 else "numbered"
        return raw, None, cat, str(raw), PROVENANCE_VALID, []
    if not isinstance(raw, str):
        return None, None, None, None, PROVENANCE_INVALID, ["invalid_floor_type"]

    cleaned = _clean_whitespace(raw)
    match = re.fullmatch(r"(.+?)\s+(?:out\s+of|of)\s+(.+)", cleaned, flags=re.IGNORECASE)
    if match:
        floor_part, total_part = match.group(1), match.group(2)
        floor_num, floor_cat, floor_err = _parse_single_floor_token(floor_part)
        total_cleaned = _clean_whitespace(total_part)
        if not re.fullmatch(r"\d+", total_cleaned):
            return None, None, None, cleaned, PROVENANCE_INVALID, ["invalid_total_floors"]
        total_floors = int(total_cleaned)
        if total_floors <= 0:
            return None, None, None, cleaned, PROVENANCE_INVALID, ["non_positive_total_floors"]
        if floor_err == "negative_floor_number":
            return None, None, None, cleaned, PROVENANCE_INVALID, ["negative_floor_number"]
        if floor_err == "unrecognized_floor_token":
            return None, total_floors, None, cleaned, PROVENANCE_UNRECOGNIZED, [f"unrecognized_floor:{cleaned}"]
        if floor_num is not None and floor_num > total_floors:
            return (
                floor_num,
                total_floors,
                floor_cat,
                cleaned,
                PROVENANCE_CONFLICTING,
                ["floor_exceeds_total_floors"],
            )
        return floor_num, total_floors, floor_cat, cleaned, PROVENANCE_VALID, []

    floor_num, floor_cat, floor_err = _parse_single_floor_token(cleaned)
    if floor_err == "negative_floor_number":
        return None, None, None, cleaned, PROVENANCE_INVALID, ["negative_floor_number"]
    if floor_err == "unrecognized_floor_token":
        return None, None, None, cleaned, PROVENANCE_UNRECOGNIZED, [f"unrecognized_floor:{cleaned}"]
    return floor_num, None, floor_cat, cleaned, PROVENANCE_VALID, []


def normalize_area(
    raw: Any,
    field_name: str,
) -> tuple[Optional[Decimal], Optional[str], Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, None, None, PROVENANCE_MISSING, []
    if isinstance(raw, bool):
        return None, None, None, PROVENANCE_INVALID, [f"boolean_not_allowed:{field_name}"]
    if isinstance(raw, (int, float)):
        if isinstance(raw, float) and not math.isfinite(raw):
            return None, None, None, PROVENANCE_INVALID, [f"invalid_area_number:{field_name}"]
        if raw <= 0:
            return None, str(raw), None, PROVENANCE_INVALID, [f"non_positive_area:{field_name}"]
        return None, str(raw), None, PROVENANCE_AMBIGUOUS, [f"missing_area_unit:{field_name}"]
    if not isinstance(raw, str):
        return None, None, None, PROVENANCE_INVALID, [f"invalid_area_type:{field_name}"]

    cleaned = _clean_whitespace(raw)
    match = re.fullmatch(r"([+-]?[\d,]+(?:\.\d+)?)\s*(.*)", cleaned)
    if not match:
        return None, cleaned, None, PROVENANCE_INVALID, [f"malformed_area:{field_name}:{cleaned}"]

    num_str = match.group(1).replace(",", "")
    unit_raw = _clean_whitespace(match.group(2)).lower()
    try:
        num_val = Decimal(num_str)
    except InvalidOperation:
        return None, cleaned, None, PROVENANCE_INVALID, [f"malformed_area_number:{field_name}:{cleaned}"]

    if num_val <= 0:
        return None, cleaned, None, PROVENANCE_INVALID, [f"non_positive_area:{field_name}"]

    if not unit_raw:
        return None, cleaned, None, PROVENANCE_AMBIGUOUS, [f"missing_area_unit:{field_name}"]

    factor_entry = _AREA_FACTORS.get(unit_raw)
    if factor_entry is None:
        return None, cleaned, unit_raw, PROVENANCE_UNRECOGNIZED, [f"unrecognized_area_unit:{field_name}:{unit_raw}"]

    canonical_unit, factor = factor_entry
    sqft = (num_val * factor).quantize(_QUANTIZE_2, rounding=ROUND_HALF_UP)
    return sqft, cleaned, canonical_unit, PROVENANCE_VALID, []


def normalize_parking(raw: Any) -> tuple[Optional[int], Optional[str], str, list[str]]:
    if isinstance(raw, bool):
        return None, None, PROVENANCE_INVALID, ["boolean_not_allowed:parking"]
    if _is_placeholder(raw):
        return None, None, PROVENANCE_MISSING, []
    if isinstance(raw, int):
        if raw < 0:
            return None, None, PROVENANCE_INVALID, ["negative_parking_count"]
        if raw == 0:
            return 0, "none", PROVENANCE_VALID, []
        return raw, "unspecified", PROVENANCE_VALID, []
    if not isinstance(raw, str):
        return None, None, PROVENANCE_INVALID, ["invalid_parking_type"]

    cleaned = _clean_whitespace(raw).strip(",").strip()
    if _is_placeholder(cleaned):
        return None, None, PROVENANCE_MISSING, []

    low = cleaned.lower()
    if low in {"0", "no", "no parking", "none available"}:
        return 0, "none", PROVENANCE_VALID, []

    parts = [p.strip() for p in low.split(",") if p.strip()]
    total_count = 0
    saw_count = False
    types_seen: set[str] = set()

    for part in parts:
        m = re.fullmatch(r"(\d+)\s*(covered|open)?", part)
        if m:
            cnt = int(m.group(1))
            ptype = m.group(2) or "unspecified"
            total_count += cnt
            saw_count = True
            types_seen.add(ptype)
            continue
        if part in {"covered", "open"}:
            types_seen.add(part)
            continue
        return None, None, PROVENANCE_UNRECOGNIZED, [f"unrecognized_parking:{cleaned}"]

    if not types_seen:
        return None, None, PROVENANCE_UNRECOGNIZED, [f"unrecognized_parking:{cleaned}"]

    if "covered" in types_seen and "open" in types_seen:
        parking_type = "combined"
    elif "covered" in types_seen:
        parking_type = "covered"
    elif "open" in types_seen:
        parking_type = "open"
    else:
        parking_type = "unspecified"

    if saw_count and total_count == 0:
        parking_type = "none"

    return (total_count if saw_count else None), parking_type, PROVENANCE_VALID, []


def normalize_facing(raw: Any) -> tuple[Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, PROVENANCE_MISSING, []
    if not isinstance(raw, str):
        return None, PROVENANCE_INVALID, ["invalid_facing_type"]
    normalized = _clean_whitespace(re.sub(r"[-_/]+", " ", raw)).lower()
    mapped = _FACING_MAP.get(normalized)
    if mapped is not None:
        return mapped, PROVENANCE_VALID, []
    return None, PROVENANCE_UNRECOGNIZED, [f"unrecognized_facing:{normalized}"]


def normalize_overlooking(raw: Any) -> tuple[Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, PROVENANCE_MISSING, []
    if not isinstance(raw, str):
        return None, PROVENANCE_INVALID, ["invalid_overlooking_type"]
    tokens = [_clean_whitespace(t) for t in raw.split(",") if not _is_placeholder(t)]
    if not tokens:
        return None, PROVENANCE_MISSING, []
    return ", ".join(tokens), PROVENANCE_VALID, []


def normalize_ownership(raw: Any) -> tuple[Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, PROVENANCE_MISSING, []
    if not isinstance(raw, str):
        return None, PROVENANCE_INVALID, ["invalid_ownership_type"]
    key = _clean_whitespace(raw).lower()
    mapped = _OWNERSHIP_MAP.get(key)
    if mapped is not None:
        return mapped, PROVENANCE_VALID, []
    return None, PROVENANCE_UNRECOGNIZED, [f"unrecognized_ownership:{key}"]


def normalize_transaction(raw: Any) -> tuple[Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, PROVENANCE_MISSING, []
    if not isinstance(raw, str):
        return None, PROVENANCE_INVALID, ["invalid_transaction_type"]
    key = _clean_whitespace(raw).lower()
    mapped = _TRANSACTION_MAP.get(key)
    if mapped is not None:
        return mapped, PROVENANCE_VALID, []
    return None, PROVENANCE_UNRECOGNIZED, [f"unrecognized_transaction:{key}"]


def normalize_possession_status(raw: Any) -> tuple[Optional[str], str, list[str]]:
    if _is_placeholder(raw):
        return None, PROVENANCE_MISSING, []
    if not isinstance(raw, str):
        return None, PROVENANCE_INVALID, ["invalid_possession_status_type"]
    key = _clean_whitespace(raw).lower()
    mapped = _POSSESSION_MAP.get(key)
    if mapped is not None:
        return mapped, PROVENANCE_VALID, []
    return None, PROVENANCE_UNRECOGNIZED, [f"unrecognized_possession_status:{key}"]


def validate_rate_per_sqft(
    raw_rate: Any,
    listing_price: Any,
    carpet_sqft: Optional[Decimal],
    super_sqft: Optional[Decimal],
) -> tuple[Optional[Decimal], str, list[str]]:
    """Validate 'Price (in rupees)' as a historical rate per sqft against listing_price and area."""
    if _is_placeholder(raw_rate):
        return None, PROVENANCE_MISSING, []
    if isinstance(raw_rate, bool):
        return None, PROVENANCE_INVALID, ["boolean_not_allowed:historical_rate_per_sqft"]

    if isinstance(raw_rate, (int, float)):
        if isinstance(raw_rate, float) and not math.isfinite(raw_rate):
            return None, PROVENANCE_INVALID, ["invalid_rate_number"]
        rate_str = str(raw_rate)
    elif isinstance(raw_rate, str):
        rate_str = _clean_whitespace(raw_rate).replace(",", "")
        rate_str = re.sub(r"^(?:rs\.?|inr|₹)\s*", "", rate_str, flags=re.IGNORECASE)
    else:
        return None, PROVENANCE_INVALID, ["invalid_rate_type"]

    try:
        rate = Decimal(rate_str).quantize(_QUANTIZE_2, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return None, PROVENANCE_INVALID, [f"malformed_rate:{raw_rate}"]

    if rate <= 0:
        return None, PROVENANCE_INVALID, ["non_positive_rate"]

    price_dec: Optional[Decimal] = None
    if listing_price is not None:
        try:
            price_dec = Decimal(str(listing_price))
        except InvalidOperation:
            price_dec = None

    area_dec = super_sqft if super_sqft is not None else carpet_sqft

    if price_dec is not None and price_dec > 0 and area_dec is not None and area_dec > 0:
        if area_dec > Decimal("50"):
            rate_to_total_ratio = rate / price_dec
            if Decimal("0.80") <= rate_to_total_ratio <= Decimal("1.25"):
                return None, PROVENANCE_CONFLICTING, ["rate_matches_total_price_not_per_sqft"]

        matches_super = False
        matches_carpet = False
        if super_sqft is not None and super_sqft > 0:
            super_ratio = (rate * super_sqft) / price_dec
            matches_super = Decimal("0.85") <= super_ratio <= Decimal("1.15")
        if carpet_sqft is not None and carpet_sqft > 0:
            carpet_ratio = (rate * carpet_sqft) / price_dec
            matches_carpet = Decimal("0.85") <= carpet_ratio <= Decimal("1.15")

        if matches_super or matches_carpet:
            return rate, PROVENANCE_VALID, []

        implied_total = rate * area_dec
        implied_ratio = implied_total / price_dec
        if Decimal("0.40") <= implied_ratio <= Decimal("2.50"):
            return rate, PROVENANCE_AMBIGUOUS, ["rate_area_basis_unverified"]
        return None, PROVENANCE_CONFLICTING, ["rate_area_price_mismatch"]

    if price_dec is not None and price_dec > 0 and rate >= price_dec * Decimal("0.50"):
        return None, PROVENANCE_AMBIGUOUS, ["rate_suspiciously_high_vs_listing_price"]

    return rate, PROVENANCE_AMBIGUOUS, ["rate_insufficient_area_evidence"]


_CITY_ALIASES = {
    "bengaluru": "Bangalore",
    "bangalore": "Bangalore",
    "new delhi": "New Delhi",
    "new-delhi": "New Delhi",
    "delhi": "Delhi",
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "bombay": "Mumbai",
    "mumbai": "Mumbai",
    "madras": "Chennai",
    "chennai": "Chennai",
    "calcutta": "Kolkata",
    "kolkata": "Kolkata",
    "poona": "Pune",
    "pune": "Pune",
    "trivandrum": "Thiruvananthapuram",
    "cochin": "Kochi",
}

_PROXIMITY_CLAUSE_RE = re.compile(
    r"(?:\b(?:prominent\s+landmarks|landmarks\s+in\s+(?:and\s+around|the\s+vicinity)|"
    r"neighbouring\s+landmarks|neighboring\s+landmarks|significant\s+landmarks\s+like|"
    r"close\s+proximity\s+to|very\s+close\s+to|close\s+to|near|nearby|adjacent\s+to|"
    r"opposite\s+to|beside|walking\s+distance|easy\s+access\s+to|connected\s+to|"
    r"connectivity\s+to|within\s+\d+(?:\.\d+)?\s*(?:km|kms|m|mins?|minutes?|hrs?|hours?)\s+(?:from|of|to)|"
    r"away\s+from)\b)",
    re.IGNORECASE,
)

_GENERIC_PROJECT_WORDS = frozenset(
    {
        "choice property",
        "prime location",
        "prime spot",
        "prime spots",
        "renown township",
        "renowned township",
        "contemporary living",
        "reputed builder",
        "prestigious project",
        "residential project",
        "housing society",
        "gated community",
        "apartment",
        "apartments",
        "flat",
        "flats",
        "property",
        "properties",
        "site",
        "township",
        "complex",
        "society",
        "project",
    }
)

_STANDALONE_PROMO_ADJECTIVES = frozenset(
    {
        "renown",
        "renowned",
        "prestigious",
        "famous",
        "popular",
        "marvellous",
        "marvelous",
        "excellent",
        "beautiful",
        "spacious",
        "luxury",
        "luxurious",
        "well-known",
        "well known",
        "prime",
        "reputed",
        "stunning",
        "gorgeous",
        "impressive",
    }
)

_DEVELOPER_ONLY_NAMES = frozenset(
    {
        "prestige",
        "brigade",
        "sobha",
        "puravankara",
        "godrej",
        "lodha",
        "dlf",
        "tata",
        "mahindra",
        "salarpuria",
        "shriram",
        "casagrand",
        "embassy",
        "assetz",
    }
)


def _normalize_city_name(raw_city: Optional[str]) -> Optional[str]:
    if _is_placeholder(raw_city) or not isinstance(raw_city, str):
        return None
    cleaned = _clean_whitespace(raw_city).replace("-", " ").strip()
    if not cleaned or not re.search(r"[A-Za-z]{2,}", cleaned) or re.fullmatch(r"[\d\s]+", cleaned):
        return None
    low = cleaned.lower()
    if low in _CITY_ALIASES:
        return _CITY_ALIASES[low]
    return " ".join(w.capitalize() for w in cleaned.split())


def _split_sentences(text: Optional[str]) -> list[str]:
    if not text or not isinstance(text, str):
        return []
    return [_clean_whitespace(s) for s in re.split(r"[.!?\n;]+", text) if _clean_whitespace(s)]


def _extract_nearby_landmarks(description: Optional[str]) -> list[str]:
    if not description or not isinstance(description, str):
        return []
    landmarks: list[str] = []
    seen: set[str] = set()
    for sentence in _split_sentences(description):
        if not _PROXIMITY_CLAUSE_RE.search(sentence):
            continue
        m = re.search(
            r"(?:are\s+(?:the\s+property\s+is\s+)?(?:very\s+)?(?:close\s+to|near)|"
            r"include|are|like|close\s+to|near|nearby|connected\s+to|connectivity\s+to|"
            r"easy\s+access\s+to|within\s+\d+(?:\.\d+)?\s*(?:km|kms|m|mins?|minutes?)\s+(?:from|of|to)|"
            r"away\s+from)\s+(.+)$",
            sentence,
            flags=re.IGNORECASE,
        )
        if not m:
            continue
        tail = m.group(1)
        tail = re.sub(r"\b(?:that\s+enhance\s+the\s+overall\s+living\s+experience|while\s+going\s+towards.*)$", "", tail, flags=re.IGNORECASE)
        for part in re.split(r",|\band\b|&", tail):
            item = _clean_whitespace(part).strip(" .:-")
            item = re.sub(r"^(?:the\s+property\s+is\s+(?:very\s+)?(?:close\s+to|near)\s+)", "", item, flags=re.IGNORECASE)
            item = re.sub(r"^(?:near|close\s+to)\s+", "", item, flags=re.IGNORECASE)
            if len(item) >= 3 and item.lower() not in seen:
                seen.add(item.lower())
                landmarks.append(item)
    return landmarks


def _clean_locality_candidate(raw: str, city_norm: Optional[str]) -> Optional[str]:
    cleaned = _clean_whitespace(raw).strip(" ,.-")
    if not cleaned or _is_placeholder(cleaned):
        return None
    # Strip leading city + "in the prime location/area of" wrappers
    if city_norm:
        city_alts = {re.escape(city_norm), "bangalore", "bengaluru", "new delhi", "delhi", "gurugram", "gurgaon"}
        city_group = "|".join(sorted(city_alts, key=len, reverse=True))
        cleaned = re.sub(
            rf"^(?:{city_group})\s+in\s+(?:the\s+)?(?:prime\s+(?:area|location)\s+of\s+)?",
            "",
            cleaned,
            flags=re.IGNORECASE,
        ).strip(" ,.-")
    cleaned = re.sub(r"^(?:the\s+)?(?:prime\s+(?:area|location)\s+of\s+)", "", cleaned, flags=re.IGNORECASE).strip(" ,.-")
    cleaned = re.sub(r"\s+(?:is\s+up\s+for\s+sale|is\s+available|can\s+be|comes\s+at)$", "", cleaned, flags=re.IGNORECASE).strip(" ,.-")
    if city_norm:
        city_variants = {city_norm.lower(), "bengaluru", "bangalore", "new delhi", "delhi", "gurugram", "gurgaon"}
        parts = [p.strip() for p in cleaned.split(",") if p.strip()]
        while len(parts) > 1 and parts[-1].lower() in city_variants:
            parts.pop()
        cleaned = ", ".join(parts)
        if cleaned.lower() in city_variants:
            return None
    if len(cleaned) < 2 or len(cleaned) > 65 or cleaned.lower() in {"sale", "rent", "prime area", "prime location"}:
        return None
    if re.search(r"\b(?:in|of)\b", cleaned, flags=re.IGNORECASE) and "," not in cleaned:
        return None
    return cleaned


def extract_geography(
    prop_row: Property,
    meta: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str], list[str], dict[str, Any]]:
    """Extract city, locality, sub_locality, street/sector/phase/block/layout/pin, and nearby landmarks."""
    prov: dict[str, str] = {}
    warnings: list[str] = []
    evidence: dict[str, Any] = {}

    raw_loc = prop_row.location if not _is_placeholder(prop_row.location) else meta.get("location")
    city_norm: Optional[str] = None
    struct_locality: Optional[str] = None
    if isinstance(raw_loc, str) and not _is_placeholder(raw_loc):
        if "," in raw_loc:
            parts = [_clean_whitespace(p) for p in raw_loc.split(",") if _clean_whitespace(p)]
            if len(parts) >= 2:
                struct_locality = parts[0]
                city_norm = _normalize_city_name(parts[-1])
        else:
            city_norm = _normalize_city_name(raw_loc)

    if city_norm:
        prov["city"] = PROVENANCE_VALID
        evidence["city"] = {"source": "structured_location", "confidence": 1.0, "raw": raw_loc}
    else:
        prov["city"] = PROVENANCE_MISSING

    description = prop_row.description if isinstance(prop_row.description, str) else None
    title = meta.get("Title") if isinstance(meta.get("Title"), str) else None

    nearby_landmarks = _extract_nearby_landmarks(description)
    prov["nearby_landmarks"] = PROVENANCE_VALID if nearby_landmarks else PROVENANCE_MISSING

    # Extract explicit description-based locality from non-proximity sentences only
    desc_locality: Optional[str] = None
    desc_sub_locality: Optional[str] = None
    desc_evidence_snippet: Optional[str] = None
    for sentence in _split_sentences(description):
        if _PROXIMITY_CLAUSE_RE.search(sentence):
            continue
        m = re.search(
            r"(?:\b(?:available\s+for\s+(?:sale|rent)|offered\s+for\s+(?:sale|rent)|found\s+for\s+(?:sale|rent)|"
            r"located|situated|ready\s+to\s+move\s+(?:flat|apartment|house|villa|property)|"
            r"(?:flat|apartment|house|villa|property))\s+in\s+(?:the\s+(?:prime\s+(?:area|location)\s+of\s+)?)?"
            r"([A-Za-z0-9][A-Za-z0-9\s,\-/&'.]{2,80}?)(?:\s+(?:is\s+up\s+for\s+sale|can\s+be|comes\s+at|is\s+available|for\s+sale)|$)|"
            r"^\s*in\s+([A-Za-z0-9][A-Za-z0-9\s,\-/&'.]{2,60}?)\s*,\s*(?:this|the)\s+(?:ready\s+to\s+move|well|spacious|flat|apartment))",
            sentence,
            flags=re.IGNORECASE,
        )
        if m:
            raw_cand = m.group(1) or m.group(2)
            cand = _clean_locality_candidate(raw_cand, city_norm)
            if cand:
                desc_locality = cand
                desc_evidence_snippet = sentence[:180]
                break

    # Split sub-locality when compound (e.g. "Vinayaka Layout Whitefield" or "EPIP Zone, Whitefield")
    if desc_locality and "," in desc_locality:
        loc_parts = [_clean_whitespace(p) for p in desc_locality.split(",") if _clean_whitespace(p)]
        if len(loc_parts) >= 2:
            desc_sub_locality = loc_parts[0]
            desc_locality = loc_parts[-1]
    elif desc_locality:
        m_sub = re.match(
            r"^([A-Za-z0-9\s]+?\s+(?:Layout|Nagar|Enclave|Extension|Extn|Zone|Colony|Vihar|Puram|Garden|Park))\s+([A-Za-z][A-Za-z\s]{2,30})$",
            desc_locality,
            flags=re.IGNORECASE,
        )
        if m_sub:
            desc_sub_locality = _clean_whitespace(m_sub.group(1))
            desc_locality = _clean_whitespace(m_sub.group(2))

    # Fallback: Title-derived locality when no description locality found (e.g. "Flat for sale Epip Zone, Whitefield" or "for sale Whitefield")
    title_locality: Optional[str] = None
    if title:
        m_title = re.search(r"\bfor\s+(?:sale|rent)\s+(?:in\s+)?(.+)$", title, flags=re.IGNORECASE)
        if m_title:
            tail = _clean_locality_candidate(m_title.group(1), city_norm)
            if tail and "," in tail:
                t_parts = [_clean_whitespace(p) for p in tail.split(",") if _clean_whitespace(p)]
                if len(t_parts) >= 2:
                    title_locality = t_parts[-1]
                    if not desc_sub_locality:
                        desc_sub_locality = t_parts[0]
            elif tail and not re.search(r"\bfor\s+(?:sale|rent)\s+in\b", title, flags=re.IGNORECASE):
                # Bare "for sale <Locality>" without project prefix
                title_locality = tail

    locality: Optional[str] = None
    sub_locality: Optional[str] = desc_sub_locality
    if struct_locality:
        locality = struct_locality
        prov["locality"] = PROVENANCE_VALID
        evidence["locality"] = {"source": "structured_location", "confidence": 1.0, "raw": raw_loc}
        if desc_locality and desc_locality.lower() != struct_locality.lower():
            prov["locality"] = PROVENANCE_CONFLICTING
            warnings.append("locality_conflict_structured_vs_description")
    elif desc_locality:
        locality = desc_locality
        prov["locality"] = PROVENANCE_VALID
        evidence["locality"] = {"source": "description_explicit", "confidence": 0.9, "snippet": desc_evidence_snippet}
    elif title_locality:
        locality = title_locality
        prov["locality"] = PROVENANCE_VALID
        evidence["locality"] = {"source": "title_explicit", "confidence": 0.75, "raw": title}
    else:
        prov["locality"] = PROVENANCE_MISSING

    prov["sub_locality"] = PROVENANCE_VALID if sub_locality else PROVENANCE_MISSING

    # Granular address components from non-proximity text
    non_prox_text = " ".join(s for s in _split_sentences(description) if not _PROXIMITY_CLAUSE_RE.search(s))
    combined_non_prox = " ".join(filter(None, [title, non_prox_text]))

    sector_m = re.search(r"\bSector[-\s]+(\d+[A-Za-z]?)\b", combined_non_prox, flags=re.IGNORECASE)
    sector = f"Sector {sector_m.group(1).upper()}" if sector_m else None

    phase_m = re.search(r"\bPhase[-\s]+([IVX]+|\d+)\b", combined_non_prox, flags=re.IGNORECASE)
    phase = f"Phase {phase_m.group(1).upper()}" if phase_m else None

    block_m = re.search(r"\bBlock[-\s]+([A-Za-z0-9]{1,4})\b", combined_non_prox, flags=re.IGNORECASE)
    block = f"Block {block_m.group(1).upper()}" if block_m else None

    layout_m = re.search(r"\b([A-Z][A-Za-z0-9&\s]{2,30}\s+Layout)\b", combined_non_prox)
    layout = _clean_whitespace(layout_m.group(1)) if layout_m else None

    road_m = re.search(
        r"\b([A-Z][A-Za-z0-9&\s]{2,35}\s+(?:Main\s+Road|Cross\s+Road|Ring\s+Road|Road|Street|Avenue|Marg|Highway))\b",
        combined_non_prox,
    )
    road_or_street = _clean_whitespace(road_m.group(1)) if road_m else None

    pin_m = re.search(r"(?:pin\s*(?:code)?\s*[:\-]?\s*|,\s*|\-\s*)([1-9]\d{5})\b", combined_non_prox, flags=re.IGNORECASE)
    pin_code = pin_m.group(1) if pin_m else None

    for k, val in (
        ("road_or_street", road_or_street),
        ("sector", sector),
        ("phase", phase),
        ("block", block),
        ("layout", layout),
        ("pin_code", pin_code),
    ):
        prov[k] = PROVENANCE_VALID if val else PROVENANCE_MISSING

    geo_data = {
        "city": city_norm,
        "locality": locality,
        "sub_locality": sub_locality,
        "road_or_street": road_or_street,
        "sector": sector,
        "phase": phase,
        "block": block,
        "layout": layout,
        "pin_code": pin_code,
        "nearby_landmarks": nearby_landmarks or None,
    }
    return geo_data, prov, warnings, evidence


def _normalize_project_candidate(raw: str) -> Optional[str]:
    cleaned = _clean_whitespace(raw).strip(" ,.-'\"")
    if not cleaned or _is_placeholder(cleaned):
        return None
    low = cleaned.lower()
    if low in _GENERIC_PROJECT_WORDS or low in _DEVELOPER_ONLY_NAMES or low in _STANDALONE_PROMO_ADJECTIVES:
        return None
    if len(cleaned) < 3:
        return None
    # Normalize trailing roman numerals like "Ii" -> "II", "Iii" -> "III"
    words = cleaned.split()
    norm_words = []
    for w in words:
        if w.lower() in {"ii", "iii", "iv", "vi", "vii", "viii"}:
            norm_words.append(w.upper())
        else:
            norm_words.append(w)
    return " ".join(norm_words)


def extract_project_identity(
    prop_row: Property,
    meta: Mapping[str, Any],
) -> tuple[Optional[str], Optional[str], str, list[str], dict[str, Any]]:
    """Recover normalized and raw project/society identity with conflict detection."""
    struct_proj = prop_row.project_name if not _is_placeholder(prop_row.project_name) else None
    society_proj = meta.get("Society") if isinstance(meta.get("Society"), str) and not _is_placeholder(meta.get("Society")) else None

    description = prop_row.description if isinstance(prop_row.description, str) else ""
    desc_proj: Optional[str] = None
    desc_snippet: Optional[str] = None

    desc_patterns = [
        r"\b(?:located|situated|placed|based|nestled|set)?\s*(?:at|in|within)\s+(?:the\s+)?(?:[A-Za-z\-]+\s+)?(?:township|complex|project|society|site|enclave|residency)\s+of\s+([A-Za-z0-9][A-Za-z0-9\s\-&'.]{2,60}?)(?:[.,;]|$)",
        r"\bstrategically\s+situated\s+in\s+(?:the\s+)?([A-Za-z0-9][A-Za-z0-9\s\-&'.]{2,60}?)\s+(?:site|township|complex|project|society|enclave|residency)(?!\s+of\b)\b",
        r"\b(?:exquisitely\s+designed\s+(?:apartments|flats)|located|situated|based|placed)\s+(?:in\s+a\s+marvellous\s+location\s+)?(?:at|in|within)\s+(?:the\s+)?([A-Za-z0-9][A-Za-z0-9\s\-&'.]{2,60}?)\s+(?:township|complex|project|society|site|enclave|residency)(?!\s+of\b)\b",
        r"\bwithin\s+(?:the\s+)?([A-Za-z0-9][A-Za-z0-9\s\-&'.]{2,60}?)\s+(?:township|complex|project|society|site|enclave|residency)(?!\s+of\b)\b",
        r"\b(?:exquisitely\s+designed\s+(?:apartments|flats)|well[- ]tucked)\s+(?:at|in)\s+(?:the\s+)?([A-Za-z0-9][A-Za-z0-9\s\-&'.]{2,60}?)(?:[.,]|$)",
    ]
    for pat in desc_patterns:
        m = re.search(pat, description, flags=re.IGNORECASE)
        if m:
            cand = _normalize_project_candidate(m.group(1))
            if cand:
                desc_proj = cand
                desc_snippet = m.group(0)[:180]
                break

    candidates: list[tuple[str, str, float]] = []
    if struct_proj:
        norm = _normalize_project_candidate(struct_proj)
        if norm:
            candidates.append(("structured_project_name", norm, 1.0))
    if society_proj:
        norm = _normalize_project_candidate(society_proj)
        if norm:
            candidates.append(("metadata_society", norm, 0.95))
    if desc_proj:
        candidates.append(("description_pattern", desc_proj, 0.85))

    if not candidates:
        return None, None, PROVENANCE_MISSING, [], {}

    distinct_lower = {c[1].lower() for c in candidates}
    warnings: list[str] = []
    prov = PROVENANCE_VALID
    if len(distinct_lower) > 1:
        # Check if one is not just a prefix/substring of another
        sorted_names = sorted(distinct_lower, key=len)
        if not all(sorted_names[0] in other for other in sorted_names[1:]):
            prov = PROVENANCE_CONFLICTING
            warnings.append("project_name_conflict")

    source, chosen_norm, conf = candidates[0]
    raw_val = struct_proj or society_proj or desc_proj
    evidence = {
        "source": source,
        "confidence": conf,
        "candidates": [{"source": s, "value": v} for s, v, _ in candidates],
    }
    if desc_snippet:
        evidence["snippet"] = desc_snippet
    return chosen_norm, raw_val, prov, warnings, evidence


def _parse_indian_price_inr(raw: Any) -> Optional[Decimal]:
    if _is_placeholder(raw):
        return None
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if math.isfinite(float(raw)) and raw > 0:
            return Decimal(str(raw)).quantize(_QUANTIZE_2, rounding=ROUND_HALF_UP)
        return None
    if not isinstance(raw, str):
        return None
    cleaned = _clean_whitespace(raw).replace(",", "")
    m = re.fullmatch(r"(?:rs\.?|inr|₹)?\s*([\d]+(?:\.\d+)?)\s*(cr(?:ore)?s?|lac?s?|lakhs?|l|k)?", cleaned, flags=re.IGNORECASE)
    if not m:
        return None
    val = Decimal(m.group(1))
    unit = (m.group(2) or "").lower()
    if unit.startswith("cr"):
        val *= Decimal("10000000")
    elif unit.startswith("la") or unit == "l":
        val *= Decimal("100000")
    elif unit == "k":
        val *= Decimal("1000")
    return val.quantize(_QUANTIZE_2, rounding=ROUND_HALF_UP)


def extract_price_conflicts(
    prop_row: Property,
    meta: Mapping[str, Any],
) -> tuple[str, dict[str, Any], str, list[str]]:
    """Detect conflicts across listing_price, metadata Amount(in rupees), description prices, and Call for Price."""
    listing_price_dec: Optional[Decimal] = None
    if prop_row.listing_price is not None:
        try:
            listing_price_dec = Decimal(str(prop_row.listing_price)).quantize(_QUANTIZE_2, rounding=ROUND_HALF_UP)
        except InvalidOperation:
            listing_price_dec = None

    meta_amount_raw = meta.get("Amount(in rupees)")
    meta_amount_dec = _parse_indian_price_inr(meta_amount_raw)

    description = prop_row.description if isinstance(prop_row.description, str) else ""
    call_for_price = bool(re.search(r"\b(?:inr\s+)?call\s+for\s+price\b|\bprice\s+on\s+request\b", description, flags=re.IGNORECASE))

    desc_prices: list[Decimal] = []
    for m in re.finditer(
        r"(?:inr|rs\.?|₹)\s*([\d,]+(?:\.\d+)?)\s*(cr(?:ore)?s?|lac?s?|lakhs?|l|k)?\b(?!\s*(?:/|per)\s*(?:sq|sft))",
        description,
        flags=re.IGNORECASE,
    ):
        parsed = _parse_indian_price_inr(f"{m.group(1)} {m.group(2) or ''}")
        if parsed is not None and parsed >= Decimal("50000"):
            desc_prices.append(parsed)

    conflicts: list[str] = []
    warnings: list[str] = []

    if listing_price_dec is None or listing_price_dec <= 0:
        details = {
            "structured_listing_price": None,
            "metadata_amount_inr": str(meta_amount_dec) if meta_amount_dec is not None else None,
            "description_prices_inr": [str(p) for p in desc_prices],
            "call_for_price_detected": call_for_price,
        }
        return "MISSING_PRICE", details, PROVENANCE_MISSING, []

    if call_for_price:
        conflicts.append("CALL_FOR_PRICE_CONFLICT")
        warnings.append("price_conflict_call_for_price")

    if meta_amount_dec is not None and listing_price_dec > 0:
        diff_ratio = abs(meta_amount_dec - listing_price_dec) / listing_price_dec
        if diff_ratio > Decimal("0.05"):
            conflicts.append("METADATA_AMOUNT_CONFLICT")
            warnings.append("price_conflict_metadata_amount")

    if desc_prices and listing_price_dec > 0:
        if all(abs(dp - listing_price_dec) / listing_price_dec > Decimal("0.05") for dp in desc_prices):
            conflicts.append("DESCRIPTION_PRICE_CONFLICT")
            warnings.append("price_conflict_description_amount")

    if len(conflicts) > 1:
        status = "MULTIPLE_CONFLICTS"
        prov = PROVENANCE_CONFLICTING
    elif len(conflicts) == 1:
        status = conflicts[0]
        prov = PROVENANCE_CONFLICTING
    else:
        status = "NONE"
        prov = PROVENANCE_VALID

    details = {
        "structured_listing_price": str(listing_price_dec),
        "metadata_amount_inr": str(meta_amount_dec) if meta_amount_dec is not None else None,
        "description_prices_inr": [str(p) for p in desc_prices],
        "call_for_price_detected": call_for_price,
    }
    return status, details, prov, warnings


def extract_property_enrichment(
    prop_row: Property,
    *,
    extraction_version: str = EXTRACTION_VERSION,
) -> dict[str, Any]:
    """Deterministically extract and validate enrichment attributes for a single Property."""
    meta, meta_warnings = _parse_metadata(prop_row.raw_source_metadata)
    warnings: list[str] = list(meta_warnings)
    provenance: dict[str, str] = {}

    title, title_prov, title_w = normalize_title(meta.get("Title"))
    provenance["normalized_title"] = title_prov
    warnings.extend(title_w)

    furnishing, furn_prov, furn_w = normalize_furnishing(meta.get("Furnishing"))
    provenance["furnishing"] = furn_prov
    warnings.extend(furn_w)

    bathrooms, bathrooms_min, bath_prov, bath_w = parse_count_field(meta.get("Bathroom"), "bathrooms")
    provenance["bathrooms"] = bath_prov
    warnings.extend(bath_w)

    balconies, balconies_min, balc_prov, balc_w = parse_count_field(meta.get("Balcony"), "balconies")
    provenance["balconies"] = balc_prov
    warnings.extend(balc_w)

    floor_num, total_floors, floor_cat, floor_raw, floor_prov, floor_w = normalize_floor(meta.get("Floor"))
    provenance["floor"] = floor_prov
    warnings.extend(floor_w)

    carpet_sqft, carpet_raw, carpet_unit, carpet_prov, carpet_w = normalize_area(
        meta.get("Carpet Area"), "carpet_area"
    )
    warnings.extend(carpet_w)

    super_sqft, super_raw, super_unit, super_prov, super_w = normalize_area(
        meta.get("Super Area"), "super_area"
    )
    warnings.extend(super_w)

    if (
        carpet_sqft is not None
        and super_sqft is not None
        and carpet_prov == PROVENANCE_VALID
        and super_prov == PROVENANCE_VALID
        and carpet_sqft > super_sqft
    ):
        carpet_prov = PROVENANCE_CONFLICTING
        super_prov = PROVENANCE_CONFLICTING
        warnings.append("carpet_area_exceeds_super_area")

    provenance["carpet_area"] = carpet_prov
    provenance["super_area"] = super_prov

    parking_count, parking_type, park_prov, park_w = normalize_parking(meta.get("Car Parking"))
    provenance["parking"] = park_prov
    warnings.extend(park_w)

    facing, facing_prov, facing_w = normalize_facing(meta.get("facing"))
    provenance["facing"] = facing_prov
    warnings.extend(facing_w)

    overlooking, over_prov, over_w = normalize_overlooking(meta.get("overlooking"))
    provenance["overlooking"] = over_prov
    warnings.extend(over_w)

    ownership, own_prov, own_w = normalize_ownership(meta.get("Ownership"))
    provenance["ownership"] = own_prov
    warnings.extend(own_w)

    transaction_type, tx_prov, tx_w = normalize_transaction(meta.get("Transaction"))
    provenance["transaction_type"] = tx_prov
    warnings.extend(tx_w)

    possession_status, poss_prov, poss_w = normalize_possession_status(meta.get("Status"))
    provenance["historical_possession_status"] = poss_prov
    warnings.extend(poss_w)

    rate_per_sqft, rate_prov, rate_w = validate_rate_per_sqft(
        meta.get("Price (in rupees)"),
        prop_row.listing_price,
        carpet_sqft if carpet_prov == PROVENANCE_VALID else None,
        super_sqft if super_prov == PROVENANCE_VALID else None,
    )
    provenance["historical_rate_per_sqft"] = rate_prov
    warnings.extend(rate_w)

    geo_data, geo_prov, geo_w, geo_evidence = extract_geography(prop_row, meta)
    provenance.update(geo_prov)
    warnings.extend(geo_w)

    proj_norm, proj_raw, proj_prov, proj_w, proj_evidence = extract_project_identity(prop_row, meta)
    provenance["project_name"] = proj_prov
    warnings.extend(proj_w)

    price_status, price_details, price_prov, price_w = extract_price_conflicts(prop_row, meta)
    provenance["historical_price_conflict"] = price_prov
    warnings.extend(price_w)

    enrichment_evidence: dict[str, Any] = dict(geo_evidence)
    if proj_evidence:
        enrichment_evidence["project_name"] = proj_evidence

    deduped_warnings = list(dict.fromkeys(warnings))

    return {
        "property_id": prop_row.property_id,
        "extraction_version": extraction_version,
        "source_fingerprint": compute_source_fingerprint(prop_row),
        "normalized_title": title,
        "furnishing": furnishing,
        "bathrooms": bathrooms,
        "bathrooms_min": bathrooms_min,
        "balconies": balconies,
        "balconies_min": balconies_min,
        "floor_number": floor_num,
        "total_floors": total_floors,
        "floor_category": floor_cat,
        "floor_raw": floor_raw,
        "carpet_area_sqft": carpet_sqft,
        "carpet_area_raw": carpet_raw,
        "carpet_area_unit": carpet_unit,
        "super_area_sqft": super_sqft,
        "super_area_raw": super_raw,
        "super_area_unit": super_unit,
        "parking_count": parking_count,
        "parking_type": parking_type,
        "facing": facing,
        "overlooking": overlooking,
        "ownership": ownership,
        "transaction_type": transaction_type,
        "historical_possession_status": possession_status,
        "historical_rate_per_sqft": rate_per_sqft,
        **geo_data,
        "project_name_normalized": proj_norm,
        "project_name_raw": proj_raw,
        "price_conflict_status": price_status,
        "price_conflict_details": price_details,
        "enrichment_evidence": enrichment_evidence,
        "field_provenance": provenance,
        "validation_warnings": deduped_warnings,
    }


def _extract_sqlite_path(database_url: str) -> Optional[Path]:
    if not database_url.startswith("sqlite"):
        return None
    if ":memory:" in database_url:
        return None
    match = re.match(r"^sqlite(?:\+\w+)?:///(.+)$", database_url)
    if not match:
        return None
    raw_path = match.group(1).split("?", 1)[0]
    return Path(raw_path)


def _is_known_disposable_path(resolved_path: Path) -> bool:
    name_low = resolved_path.name.lower()
    if any(marker in name_low for marker in ("enrichment_review", "dedup_review", "disposable", "scratch", "test", "tmp")):
        return True
    try:
        temp_root = Path(os.path.realpath(tempfile.gettempdir()))
        resolved_path.relative_to(temp_root)
        return True
    except ValueError:
        return False


def assert_disposable_database(database_url: str, *, allow_arbitrary_db: bool = False) -> None:
    """Reject writing to protected/source databases and unapproved arbitrary databases."""
    db_path = _extract_sqlite_path(database_url)
    if db_path is None:
        return

    unresolved_name = db_path.name.lower()
    resolved_path = Path(os.path.realpath(str(db_path)))
    resolved_name = resolved_path.name.lower()

    if unresolved_name in PROTECTED_DATABASE_FILENAMES or resolved_name in PROTECTED_DATABASE_FILENAMES:
        raise ValueError(
            f"Refusing to write property enrichments to protected/source database: {resolved_path}"
        )

    if not allow_arbitrary_db and not _is_known_disposable_path(resolved_path):
        raise ValueError(
            f"Refusing to write to arbitrary database without explicit disposable marker or allow_arbitrary_db=True: {resolved_path}"
        )


def get_active_enrichments_for_properties(
    session: Session,
    property_ids: Sequence[int],
    *,
    extraction_version: str = EXTRACTION_VERSION,
) -> dict[int, PropertyEnrichment]:
    """Return active enrichment rows keyed by property_id for a single extraction_version."""
    if not property_ids:
        return {}
    rows = session.scalars(
        select(PropertyEnrichment).where(
            PropertyEnrichment.property_id.in_(list(property_ids)),
            PropertyEnrichment.extraction_version == extraction_version,
        )
    ).all()
    return {row.property_id: row for row in rows}


def resolve_database_url(database_arg: Optional[str]) -> str:
    if not database_arg:
        raise ValueError("A target --database path or SQLAlchemy URL is required.")
    if "://" in database_arg:
        return database_arg
    resolved = Path(database_arg).resolve()
    return f"sqlite:///{resolved.as_posix()}"


@dataclass
class EnrichmentRunReport:
    database_url: str
    extraction_version: str
    dry_run: bool
    rebuild: bool
    include_synthetic: bool
    batch_size: int
    total_scanned: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    failed_batches: int = 0
    warnings_count: int = 0
    conflicts_count: int = 0
    elapsed_seconds: float = 0.0
    field_valid_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        throughput = (
            round(self.total_scanned / self.elapsed_seconds, 2)
            if self.elapsed_seconds > 0
            else 0.0
        )
        return {
            "database_url": self.database_url,
            "extraction_version": self.extraction_version,
            "dry_run": self.dry_run,
            "rebuild": self.rebuild,
            "include_synthetic": self.include_synthetic,
            "batch_size": self.batch_size,
            "total_scanned": self.total_scanned,
            "inserted": self.inserted,
            "updated": self.updated,
            "skipped": self.skipped,
            "failed_batches": self.failed_batches,
            "warnings_count": self.warnings_count,
            "conflicts_count": self.conflicts_count,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "records_per_second": throughput,
            "field_valid_counts": dict(self.field_valid_counts),
        }


def _apply_payload(target: PropertyEnrichment, payload: Mapping[str, Any], now_dt: datetime) -> None:
    for key, value in payload.items():
        if key in {"property_id", "extraction_version"}:
            continue
        setattr(target, key, value)
    target.enriched_at = now_dt


def _record_stats(report: EnrichmentRunReport, payload: Mapping[str, Any]) -> None:
    warnings: list[str] = payload["validation_warnings"]
    if warnings:
        report.warnings_count += 1
    prov: dict[str, str] = payload["field_provenance"]
    if any(status == PROVENANCE_CONFLICTING for status in prov.values()):
        report.conflicts_count += 1
    for field_name, status in prov.items():
        if status == PROVENANCE_VALID:
            report.field_valid_counts[field_name] = report.field_valid_counts.get(field_name, 0) + 1


def run_property_enrichment(
    database_url: str,
    *,
    execute: bool = False,
    batch_size: int = 1000,
    limit: Optional[int] = None,
    property_ids: Optional[Sequence[int]] = None,
    rebuild: bool = False,
    extraction_version: str = EXTRACTION_VERSION,
    include_synthetic: bool = False,
    allow_arbitrary_db: bool = False,
    before_batch_commit: Optional[Callable[[int, list[dict[str, Any]]], None]] = None,
) -> EnrichmentRunReport:
    """Run deterministic, batched property enrichment against a disposable database."""
    if batch_size <= 0:
        raise ValueError("batch_size must be positive.")

    dry_run = not execute
    if not dry_run:
        assert_disposable_database(database_url, allow_arbitrary_db=allow_arbitrary_db)

    started = time.perf_counter()
    engine = create_engine(database_url, future=True)
    if database_url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    try:
        if not dry_run:
            ensure_property_enrichments_table(engine)

        SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        report = EnrichmentRunReport(
            database_url=database_url,
            extraction_version=extraction_version,
            dry_run=dry_run,
            rebuild=rebuild,
            include_synthetic=include_synthetic,
            batch_size=batch_size,
        )

        last_property_id = 0
        batch_index = 0
        enrichment_table_exists = True
        if dry_run:
            from sqlalchemy import inspect as sa_inspect

            enrichment_table_exists = "property_enrichments" in sa_inspect(engine).get_table_names()

        while True:
            remaining = None if limit is None else max(0, limit - report.total_scanned)
            if remaining == 0:
                break
            fetch_limit = batch_size if remaining is None else min(batch_size, remaining)

            with SessionFactory() as read_session:
                stmt = select(Property).where(Property.property_id > last_property_id)
                if not include_synthetic:
                    stmt = stmt.where(
                        (Property.source_name.is_(None))
                        | (~Property.source_name.in_(SYNTHETIC_SOURCE_NAMES))
                    )
                if property_ids:
                    stmt = stmt.where(Property.property_id.in_(list(property_ids)))
                stmt = stmt.order_by(Property.property_id.asc()).limit(fetch_limit)
                rows = list(read_session.scalars(stmt).all())

            if not rows:
                break

            last_property_id = rows[-1].property_id
            batch_ids = [r.property_id for r in rows]
            fingerprints = {r.property_id: compute_source_fingerprint(r) for r in rows}
            report.total_scanned += len(rows)

            if dry_run:
                existing_map: dict[int, PropertyEnrichment] = {}
                if enrichment_table_exists:
                    with SessionFactory() as read_session:
                        existing_rows = read_session.scalars(
                            select(PropertyEnrichment).where(
                                PropertyEnrichment.property_id.in_(batch_ids),
                                PropertyEnrichment.extraction_version == extraction_version,
                            )
                        ).all()
                        existing_map = {e.property_id: e for e in existing_rows}

                for r in rows:
                    existing = existing_map.get(r.property_id)
                    if (
                        existing is not None
                        and not rebuild
                        and existing.source_fingerprint == fingerprints[r.property_id]
                    ):
                        report.skipped += 1
                        _record_stats(
                            report,
                            {
                                "validation_warnings": existing.validation_warnings or [],
                                "field_provenance": existing.field_provenance or {},
                            },
                        )
                        continue

                    payload = extract_property_enrichment(r, extraction_version=extraction_version)
                    _record_stats(report, payload)
                    if existing is None:
                        report.inserted += 1
                    else:
                        report.updated += 1
                batch_index += 1
                continue

            now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
            batch_inserted = 0
            batch_updated = 0
            batch_skipped = 0
            payloads: list[dict[str, Any]] = []
            skipped_stats: list[dict[str, Any]] = []

            try:
                with SessionFactory() as write_session:
                    with write_session.begin():
                        existing_rows = write_session.scalars(
                            select(PropertyEnrichment).where(
                                PropertyEnrichment.property_id.in_(batch_ids),
                                PropertyEnrichment.extraction_version == extraction_version,
                            )
                        ).all()
                        existing_map = {e.property_id: e for e in existing_rows}

                        for r in rows:
                            existing = existing_map.get(r.property_id)
                            if (
                                existing is not None
                                and not rebuild
                                and existing.source_fingerprint == fingerprints[r.property_id]
                            ):
                                batch_skipped += 1
                                skipped_stats.append(
                                    {
                                        "validation_warnings": existing.validation_warnings or [],
                                        "field_provenance": existing.field_provenance or {},
                                    }
                                )
                                continue

                            payload = extract_property_enrichment(r, extraction_version=extraction_version)
                            payloads.append(payload)
                            if existing is None:
                                write_session.add(PropertyEnrichment(**payload, enriched_at=now_dt))
                                batch_inserted += 1
                            else:
                                _apply_payload(existing, payload, now_dt)
                                batch_updated += 1

                        if before_batch_commit is not None:
                            before_batch_commit(batch_index, payloads)
            except Exception:
                report.failed_batches += 1
                raise

            for payload in payloads:
                _record_stats(report, payload)
            for item in skipped_stats:
                _record_stats(report, item)
            report.inserted += batch_inserted
            report.updated += batch_updated
            report.skipped += batch_skipped
            batch_index += 1

        report.elapsed_seconds = time.perf_counter() - started
        return report
    finally:
        engine.dispose()
