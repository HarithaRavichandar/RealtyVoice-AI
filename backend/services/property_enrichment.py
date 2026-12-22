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

EXTRACTION_VERSION = "7i52.v2"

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
    if any(marker in name_low for marker in ("enrichment_review", "disposable", "scratch", "test", "tmp")):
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
            payloads = [
                extract_property_enrichment(r, extraction_version=extraction_version)
                for r in rows
            ]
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

                for payload in payloads:
                    _record_stats(report, payload)
                    existing = existing_map.get(payload["property_id"])
                    if existing is None:
                        report.inserted += 1
                    elif rebuild or existing.source_fingerprint != payload["source_fingerprint"]:
                        report.updated += 1
                    else:
                        report.skipped += 1
                batch_index += 1
                continue

            now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
            batch_inserted = 0
            batch_updated = 0
            batch_skipped = 0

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

                        for payload in payloads:
                            existing = existing_map.get(payload["property_id"])
                            if existing is None:
                                write_session.add(PropertyEnrichment(**payload, enriched_at=now_dt))
                                batch_inserted += 1
                            elif rebuild or existing.source_fingerprint != payload["source_fingerprint"]:
                                _apply_payload(existing, payload, now_dt)
                                batch_updated += 1
                            else:
                                batch_skipped += 1

                        if before_batch_commit is not None:
                            before_batch_commit(batch_index, payloads)
            except Exception:
                report.failed_batches += 1
                raise

            for payload in payloads:
                _record_stats(report, payload)
            report.inserted += batch_inserted
            report.updated += batch_updated
            report.skipped += batch_skipped
            batch_index += 1

        report.elapsed_seconds = time.perf_counter() - started
        return report
    finally:
        engine.dispose()
