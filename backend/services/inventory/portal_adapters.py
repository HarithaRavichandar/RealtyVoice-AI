# -*- coding: utf-8 -*-
"""Adapters for Magicbricks, NoBroker (both via API.SH) and Square Yards (via Scrappa).

Built only from what the providers' own public pages show (pasted from
https://api.api.sh/magicbricks-api, https://api.api.sh/nobroker-api and
https://scrappa.co/apis/squareyards-api). Nothing here was run against a real
account, so every response field is read defensively: a missing or wrongly
typed field becomes ``None``, never a guess.

What is verified from those pages, and what is not:

Magicbricks (API.SH)
  Verified: ``GET https://api.api.sh/magicbricks/v1/search``; header
  ``x-api-key``; ``city`` is required; 1 credit per search; the response shape
  (``results``, ``total``, ``page``, ``next_page``, ``cached``, ``credits_used``);
  the record fields read below.
  Not verified: the exact names of the optional request parameters. ``purpose``
  and ``page`` are shown in the response; ``locality``, ``bedrooms``,
  ``budget_min`` and ``budget_max`` are inferred from the ``applied_filters``
  echo. A parameter the service ignores cannot return wrong data here, because
  every listing is re-checked locally.

NoBroker (API.SH)
  Verified from API.SH documentation (https://api.sh/nobroker-api and
  https://api.sh/docs/nobroker-search): ``GET https://api.api.sh/nobroker/v1/search``;
  header ``x-api-key``; ``city``, ``location`` (neighbourhood/area), ``kind``
  (``rent``, ``buy``, ``commercial_rent``, ``commercial_buy``; ``buy`` is used
  for residential sale searches), and ``page``; 1 credit per search; the record
  fields read below. Owners' names and contacts are never returned.
  Not verified: actual live response behavior in our application has not yet
  been smoke-tested against a real account, and NoBroker has no official public
  developer API (commercial/production permission is not independently
  established). Locality filtering is still applied locally as a defensive check.

Square Yards (Scrappa)
  Verified: ``GET https://scrappa.co/api/squareyards/v1/search``; header
  ``X-API-KEY``; ``city``, ``category``, ``bedrooms``, ``min_price``,
  ``max_price`` and ``sort`` from the page's example request; the
  ``data.items`` response shape; failed requests are not charged.
  Not verified: the locality filter (it needs an id from a separate
  autocomplete call), the ``page`` parameter name, and the per-call credit cost
  (the response states none, so the shared ledger counts one credit per call).

Keys are sent only in request headers and never logged or put in an error.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from abc import abstractmethod
from collections import OrderedDict
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Callable, Dict, Hashable, List, Mapping, Optional, Tuple

import httpx

from backend.orchestrator.providers.failures import is_quota_response
from backend.services.location_normalizer import location_variants, squash

from .apish_provider import split_location
from .base import PropertyProvider
from .errors import (
    InventoryAPIError,
    InventoryAuthError,
    InventoryBudgetError,
    InventoryConfigError,
    InventoryNetworkError,
    InventoryQuotaError,
    InventoryRateLimitError,
    InventoryRequestError,
    InventoryResponseError,
    InventoryTimeoutError,
)
from .models import (
    EXCLUDED_PROJECT_RECORDS,
    EXCLUDED_UNPARSEABLE,
    Inventory,
    NormalizedProperty,
    ProviderResult,
    RecordKind,
    SearchCriteria,
    SourceRef,
)
from .normalize import (
    NormalizationError,
    _id_text,
    _int,
    _money,
    _number,
    _text,
    parse_iso_datetime,
)
from .validation import bedrooms_from_configuration, bedrooms_min_from_configuration

logger = logging.getLogger(__name__)

MAGICBRICKS_SOURCE = "apish_magicbricks"
MAGICBRICKS_LABEL = "Magicbricks listing (via the API.SH data service)"
NOBROKER_SOURCE = "apish_nobroker"
NOBROKER_LABEL = "NoBroker listing (via the API.SH data service)"
SQUAREYARDS_SOURCE = "scrappa_squareyards"
SQUAREYARDS_LABEL = "Square Yards listing (via the Scrappa data service)"
HOUSING_SOURCE = "scrappa_housing"
HOUSING_LABEL = "Housing.com listing (via the Scrappa data service)"

MAGICBRICKS_BASE_URL = "https://api.api.sh/magicbricks/v1"
NOBROKER_BASE_URL = "https://api.api.sh/nobroker/v1"
SQUAREYARDS_BASE_URL = "https://scrappa.co/api/squareyards/v1"
HOUSING_BASE_URL = "https://scrappa.co/api/housing-com"

DEFAULT_TIMEOUT_SECONDS = 120.0

# Reasons a record is dropped by these adapters (keys of ``excluded``).
EXCLUDED_WRONG_PURPOSE = "wrong_purpose"
EXCLUDED_LOCALITY_NOT_MATCHED = "locality_not_matched"

_MONTHS = {
    "JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
    "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12,
}
# Magicbricks writes possession as "Mar '27". Only that exact pattern is read.
_MB_POSSESSION = re.compile(r"^([A-Za-z]{3}) '(\d{2})$")


def _redact(text: str, secret: str) -> str:
    return text.replace(secret, "[redacted]") if secret else text


def locality_matches(requested: Optional[str], *candidates: Optional[str]) -> bool:
    """Whether any candidate place text names the requested locality.

    Compared after squashing and alias expansion, so "Whitefield" matches
    "Whitefield, Bangalore". An unknown candidate never matches.
    """
    if not requested:
        return True
    wanted = [v for v in location_variants(requested) if v]
    for candidate in candidates:
        if not candidate:
            continue
        have = squash(candidate)
        if not have:
            continue
        for variant in wanted:
            if variant in have or have in variant:
                return True
    return False


# ---------------------------------------------------------------------------
# Normalisers
# ---------------------------------------------------------------------------

def possession_from_magicbricks(text: Optional[str]) -> Optional[Tuple[int, int]]:
    """``"Mar '27"`` -> ``(2027, 3)``. Any other wording is left uninterpreted."""
    if not text:
        return None
    match = _MB_POSSESSION.match(text.strip())
    if not match:
        return None
    month = _MONTHS.get(match.group(1).upper())
    return (2000 + int(match.group(2)), month) if month else None


def _normalized_area_unit(raw: Any) -> Tuple[Optional[str], str]:
    """Return ``(raw_unit_text, compact_lowercase_token)``."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        return (raw, None) if raw > 0 else (None, None)
    text = _text(raw)
    if not text:
        return None, ""
    token = text.lower().replace("-", "").replace(" ", "").replace(".", "")
    return text, token


def _magicbricks_area(record: Mapping[str, Any]) -> Tuple[Optional[str], Optional[float]]:
    """Read documented Magicbricks area fields without guessing missing measures.

    ``carpet_sqft`` is populated only from ``carpet_area`` in square feet.
    ``covered_area`` and ``plot_area`` populate ``area_text`` with their stated
    measure when ``carpet_area`` is absent, leaving ``carpet_sqft`` as ``None``.
    """
    carpet = _number(record.get("carpet_area"))
    carpet_unit_text, carpet_unit = _normalized_area_unit(record.get("carpet_area_unit"))
    if carpet is not None:
        if carpet_unit == "sqft":
            return f"{record.get('carpet_area')} sq ft carpet", carpet
        if carpet_unit_text:
            return f"{record.get('carpet_area')} {carpet_unit_text} carpet", None

    for field_name, unit_field, label in (
        ("covered_area", "covered_area_unit", "covered"),
        ("plot_area", "plot_area_unit", "plot"),
    ):
        value = _number(record.get(field_name))
        unit_text, unit_token = _normalized_area_unit(record.get(unit_field))
        if value is not None and unit_text:
            display_unit = "sq ft" if unit_token == "sqft" else unit_text
            return f"{record.get(field_name)} {display_unit} {label}", None

    return None, None


_APPROVED_LISTING_DOMAINS = (
    "99acres.com",
    "magicbricks.com",
    "nobroker.in",
    "squareyards.com",
    "housing.com",
)


def _sanitize_http_url(raw: Any, *, require_listing_path: bool = False) -> Optional[str]:
    """Validate HTTP(S) URLs and reject generic homepages when a listing URL is required."""
    text = _text(raw)
    if not text:
        return None
    from urllib.parse import urlparse

    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    if require_listing_path:
        path = (parsed.path or "").strip("/")
        if not path and not parsed.query:
            return None
        host = parsed.netloc.lower().split(":")[0]
        if any(host == d or host.endswith(f".{d}") for d in _APPROVED_LISTING_DOMAINS):
            return text
        return None
    return text


def _extract_media_urls(record: Mapping[str, Any]) -> tuple[Optional[str], Tuple[str, ...]]:
    """Extract sanitized thumbnail and gallery URLs from existing provider search responses."""
    raw_candidates: List[Any] = []
    for key in ("thumbnail_url", "thumbnail", "image_url", "image", "cover_image", "photo"):
        if key in record:
            raw_candidates.append(record.get(key))
    for key in ("gallery_urls", "images", "photos", "gallery", "media"):
        val = record.get(key)
        if isinstance(val, (list, tuple)):
            for item in val:
                if isinstance(item, Mapping):
                    raw_candidates.append(item.get("url") or item.get("src") or item.get("image_url"))
                else:
                    raw_candidates.append(item)
    deduped: List[str] = []
    seen: set[str] = set()
    for cand in raw_candidates:
        safe = _sanitize_http_url(cand, require_listing_path=False)
        if safe and safe not in seen:
            seen.add(safe)
            deduped.append(safe)
    thumb = deduped[0] if deduped else None
    return thumb, tuple(deduped)


def normalize_magicbricks_record(
    record: Mapping[str, Any], *, fetched_at=None, cached: Optional[bool] = None
) -> NormalizedProperty:
    if not isinstance(record, Mapping):
        raise NormalizationError("record is not an object")
    external_id = _id_text(record.get("id"))
    if not external_id:
        raise NormalizationError("record has no id")
    project = record.get("project") if isinstance(record.get("project"), Mapping) else {}
    advertiser = record.get("advertiser") if isinstance(record.get("advertiser"), Mapping) else {}
    area_text, carpet = _magicbricks_area(record)
    covered_area = _number(record.get("covered_area"))
    covered_unit_text, _ = _normalized_area_unit(record.get("covered_area_unit"))
    plot_area = _number(record.get("plot_area"))
    plot_unit_text, _ = _normalized_area_unit(record.get("plot_area_unit"))
    possession_text = _text(record.get("possession"))
    # Parse bedrooms: use explicit bedrooms field if present, otherwise parse from type field
    bedrooms = _int(record.get("bedrooms"))
    type_text = _text(record.get("type"))
    if bedrooms is None:
        bedrooms = bedrooms_from_configuration(type_text)
    bedrooms_min = bedrooms_min_from_configuration(type_text)
    thumb_mb, gallery_mb = _extract_media_urls(record)
    return NormalizedProperty(
        ref=SourceRef(MAGICBRICKS_SOURCE, RecordKind.PROPERTY, external_id),
        inventory=Inventory.LIVE,
        source_label=MAGICBRICKS_LABEL,
        title=_text(record.get("title")),
        url=_sanitize_http_url(record.get("url"), require_listing_path=True),
        thumbnail_url=thumb_mb,
        gallery_urls=gallery_mb,
        description=_text(record.get("description")),
        price_basis="monthly_rent" if (_text(record.get("purpose")) or "").lower() == "rent" else "total_sale_price",
        purpose=_text(record.get("purpose")),
        property_type_text=_text(record.get("type")),
        price=_money(record.get("price")),
        currency=_text(record.get("currency")),
        price_text=_text(record.get("price_text")),
        price_per_sqft=_int(record.get("price_per_sqft")),
        bedrooms=bedrooms,
        bedrooms_min=bedrooms_min,
        bathrooms=_int(record.get("bathrooms")),
        balconies=_int(record.get("balconies")),
        area_text=area_text,
        carpet_sqft=carpet,
        covered_area=covered_area,
        covered_area_unit=covered_unit_text if covered_area is not None else None,
        plot_area=plot_area,
        plot_area_unit=plot_unit_text if plot_area is not None else None,
        floor=_id_text(record.get("floor")),
        total_floors=_int(record.get("total_floors")),
        furnishing=_text(record.get("furnishing")),
        transaction=_text(record.get("transaction")),
        project_id=_id_text(project.get("id")),
        locality=_text(record.get("locality")),
        city=_text(record.get("city")),
        city_id=_id_text(record.get("city_id")),
        latitude=_number(record.get("latitude")),
        longitude=_number(record.get("longitude")),
        verified=record.get("verified") if isinstance(record.get("verified"), bool) else None,
        advertiser_type=_text(advertiser.get("type")),
        advertiser_name=_text(advertiser.get("name")),
        possession_text=possession_text,
        possession_month=possession_from_magicbricks(possession_text),
        fetched_at=fetched_at,
        cached=cached,
    )


def normalize_nobroker_record(
    record: Mapping[str, Any], *, fetched_at=None, cached: Optional[bool] = None
) -> NormalizedProperty:
    if not isinstance(record, Mapping):
        raise NormalizationError("record is not an object")
    external_id = _id_text(record.get("id"))
    if not external_id:
        raise NormalizationError("record has no id")
    size = _number(record.get("size_sqft"))
    type_text = _text(record.get("type"))
    bedrooms = bedrooms_from_configuration(type_text)
    bedrooms_min = bedrooms_min_from_configuration(type_text)
    thumb_nb, gallery_nb = _extract_media_urls(record)
    return NormalizedProperty(
        ref=SourceRef(NOBROKER_SOURCE, RecordKind.PROPERTY, external_id),
        inventory=Inventory.LIVE,
        source_label=NOBROKER_LABEL,
        title=_text(record.get("title")),
        url=_sanitize_http_url(record.get("url"), require_listing_path=True),
        thumbnail_url=thumb_nb,
        gallery_urls=gallery_nb,
        description=_text(record.get("description")),
        price_basis="monthly_rent" if (_text(record.get("kind")) or "").lower() == "rent" else "total_sale_price",
        purpose=_text(record.get("kind")),
        # ``building_type`` is a code ("AP") whose meaning is not documented.
        property_type_text=None,
        price=_money(record.get("price")),
        currency="INR" if _money(record.get("price")) is not None else None,
        bedrooms=bedrooms,
        bedrooms_min=bedrooms_min,
        bathrooms=_int(record.get("bathrooms")),
        balconies=_int(record.get("balconies")),
        # The page does not say which area measure ``size_sqft`` is.
        area_text=f"{record.get('size_sqft')} sq ft" if size is not None else None,
        floor=_id_text(record.get("floor")),
        total_floors=_int(record.get("total_floors")),
        furnishing=_text(record.get("furnishing")),
        society=_text(record.get("society")),
        locality=_text(record.get("locality")),
        city=_text(record.get("city")),
        latitude=_number(record.get("latitude")),
        longitude=_number(record.get("longitude")),
        fetched_at=fetched_at,
        cached=cached,
    )


def normalize_squareyards_record(
    record: Mapping[str, Any], *, fetched_at=None, cached: Optional[bool] = None
) -> NormalizedProperty:
    if not isinstance(record, Mapping):
        raise NormalizationError("record is not an object")
    external_id = _id_text(record.get("id"))
    if not external_id:
        raise NormalizationError("record has no id")
    area = _number(record.get("area"))
    unit = (_text(record.get("area_unit")) or "").lower()
    area_text = f"{record.get('area')} {unit}".strip() if area is not None and unit else None
    # Preserve valid numeric bedrooms first; fall back to unit_type (e.g., "2 BHK", "4+ BHK")
    # only when an exact integer count is unavailable.
    exact_bedrooms = _int(record.get("bedrooms"))
    unit_type = _text(record.get("unit_type"))
    bedrooms = (
        exact_bedrooms
        if exact_bedrooms is not None
        else bedrooms_from_configuration(unit_type)
    )
    bedrooms_min = (
        bedrooms_min_from_configuration(unit_type)
        if bedrooms is None
        else None
    )
    thumb_sy, gallery_sy = _extract_media_urls(record)
    return NormalizedProperty(
        ref=SourceRef(SQUAREYARDS_SOURCE, RecordKind.PROPERTY, external_id),
        inventory=Inventory.LIVE,
        source_label=SQUAREYARDS_LABEL,
        title=_text(record.get("title")),
        url=_sanitize_http_url(record.get("url"), require_listing_path=True),
        thumbnail_url=thumb_sy,
        gallery_urls=gallery_sy,
        description=_text(record.get("description")),
        price_basis="monthly_rent" if (_text(record.get("listing_type")) or "").lower() == "rent" else "total_sale_price",
        purpose=_text(record.get("listing_type")),
        property_type_text=_text(record.get("property_type")),
        price=_money(record.get("price")),
        currency=_text(record.get("currency")),
        price_text=_text(record.get("price_display")),
        bedrooms=bedrooms,
        bedrooms_min=bedrooms_min,
        bathrooms=_int(record.get("bathrooms")),
        # The page does not say which area measure ``area`` is.
        area_text=area_text,
        locality=_text(record.get("locality")),
        city=_text(record.get("city")),
        fetched_at=fetched_at,
        cached=cached,
    )


class _ProjectRecordError(Exception):
    """Raised when a Housing.com record represents a builder project, not a unit."""


_HOUSING_SALE_PURPOSES = frozenset({"BUY", "SALE", "SELL", "RESALE"})
_HOUSING_RENT_PURPOSES = frozenset({"RENT", "LEASE"})
_HOUSING_PROJECT_TOKENS = frozenset({"PROJECT", "PROJECTS", "NEW_PROJECT", "NEW_PROJECTS"})
_HOUSING_NON_RESIDENTIAL_TOKENS = frozenset({"PG", "HOSTEL", "COMMERCIAL", "OFFICE", "SHOP", "WAREHOUSE", "PG / CO-LIVING", "CO-LIVING"})

# Documented Housing.com property types
_HOUSING_DOCUMENTED_PROPERTY_TYPES = frozenset({
    "apartment",
    "independent_house",
    "independent_floor",
    "studio",
    "duplex",
    "penthouse",
    "villa",
})

# Documented Housing.com bedroom values
_HOUSING_DOCUMENTED_BEDROOMS = frozenset({"1rk", "1", "2", "3", "4", "5", "5+"})


def _parse_housing_bedrooms(raw: Any) -> Tuple[Optional[int], Optional[int]]:
    """Parse Housing.com bedroom value.

    Returns (exact_bedrooms, bedrooms_min) where:
    - "1rk" -> (None, None) - special case, not equivalent to 1 BHK
    - "1".."5" -> (n, None) - exact count
    - "5+" -> (None, 5) - minimum 5
    - None/unknown -> (None, None)
    """
    if isinstance(raw, int) and not isinstance(raw, bool):
        return (raw, None) if raw > 0 else (None, None)
    text = _text(raw)
    if not text:
        return None, None
    normalized = text.strip().lower()
    if normalized == "1rk":
        return None, None  # 1 RK is not equivalent to 1 BHK
    if normalized in {"1", "2", "3", "4", "5"}:
        return int(normalized), None
    if normalized == "5+":
        return None, 5
    return None, None


def _parse_housing_price(price_obj: Any) -> Tuple[Optional[Decimal], Optional[Decimal], Optional[str], Optional[str]]:
    """Parse Housing.com nested price object.

    Returns (price, price_max, currency, price_text).
    Handles both flat price (number) and price range (object with amount/min/max).
    """
    if price_obj is None:
        return None, None, None, None

    # Flat numeric price
    if isinstance(price_obj, (int, float)) and not isinstance(price_obj, bool):
        return _money(price_obj), None, "INR", str(price_obj)

    # Nested price object
    if isinstance(price_obj, Mapping):
        amount = _money(price_obj.get("amount"))
        price_min = _money(price_obj.get("min"))
        price_max = _money(price_obj.get("max"))
        currency = _text(price_obj.get("currency")) or "INR"
        price_display = _text(price_obj.get("display"))

        # Use amount as primary price, fall back to min
        primary_price = amount if amount is not None else price_min
        # Use max as price_max if available
        max_price = price_max

        return primary_price, max_price, currency, price_display

    return None, None, None, None


def _parse_housing_area(area_obj: Any) -> Tuple[Optional[str], Optional[float], Optional[float], Optional[float]]:
    """Parse Housing.com nested area object.

    Returns (area_text, carpet_sqft, builtup_sqft, super_builtup_sqft).
    Never maps built-up to carpet.
    """
    if area_obj is None:
        return None, None, None, None

    if not isinstance(area_obj, Mapping):
        return None, None, None, None

    built_up = _number(area_obj.get("built_up"))
    unit_text = _text(area_obj.get("unit"))
    display = _text(area_obj.get("display"))

    # Only set carpet_sqft if unit explicitly indicates carpet area in sqft
    carpet_sqft = None
    builtup_sqft = None
    super_builtup_sqft = None
    area_text = None

    if built_up is not None and unit_text:
        unit_normalized = unit_text.lower().replace("-", "").replace(" ", "")
        if unit_normalized == "sqft":
            builtup_sqft = built_up
            area_text = display or f"{built_up} sq ft built-up"
        else:
            area_text = display or f"{built_up} {unit_text} built-up"

    # Check for explicit carpet area field if documented
    carpet_area = _number(area_obj.get("carpet_area"))
    carpet_unit_text = _text(area_obj.get("carpet_area_unit"))
    if carpet_area is not None and carpet_unit_text:
        carpet_unit_normalized = carpet_unit_text.lower().replace("-", "").replace(" ", "")
        if carpet_unit_normalized == "sqft":
            carpet_sqft = carpet_area
            if area_text is None:
                area_text = display or f"{carpet_area} sq ft carpet"

    return area_text, carpet_sqft, builtup_sqft, super_builtup_sqft


def _parse_housing_location(location_obj: Any) -> Tuple[Optional[str], Optional[str]]:
    """Parse Housing.com nested location object.

    Returns (city, locality) from location.city.name and location.locality.name.
    """
    if location_obj is None or not isinstance(location_obj, Mapping):
        return None, None

    city_obj = location_obj.get("city")
    locality_obj = location_obj.get("locality")

    city = None
    locality = None

    if isinstance(city_obj, Mapping):
        city = _text(city_obj.get("name"))
    elif isinstance(city_obj, str):
        city = _text(city_obj)

    if isinstance(locality_obj, Mapping):
        locality = _text(locality_obj.get("name"))
    elif isinstance(locality_obj, str):
        locality = _text(locality_obj)

    return city, locality


def normalize_housing_record(
    record: Mapping[str, Any], *, fetched_at=None, cached: Optional[bool] = None
) -> NormalizedProperty:
    if not isinstance(record, Mapping):
        raise NormalizationError("record is not an object")

    # Use listing_id as the stable external identifier
    external_id = _id_text(record.get("listing_id") or record.get("id"))
    if not external_id:
        raise NormalizationError("record has no listing_id")

    # Detect builder projects before normalizing unit fields.
    record_kind = (
        _text(
            record.get("type")
            or record.get("listing_kind")
            or record.get("kind")
            or record.get("record_type")
        )
        or ""
    ).strip().upper()
    if record.get("is_project") is True or record_kind in _HOUSING_PROJECT_TOKENS:
        raise _ProjectRecordError("project record excluded")

    # Exclude records with price range objects (project-level pricing)
    if isinstance(record.get("price"), Mapping):
        price_obj = record.get("price")
        if isinstance(price_obj, Mapping) and ("min" in price_obj or "max" in price_obj):
            # Only exclude if it's a range without a single amount
            if price_obj.get("amount") is None:
                raise _ProjectRecordError("project price range excluded")

    # Parse purpose - use listing_type, service, or documented search result type ("resale"/"rent")
    purpose = _text(
        record.get("listing_type")
        or record.get("service")
        or record.get("type")
        or record.get("category")
        or record.get("intent")
        or record.get("purpose")
    )

    # Parse property type from top-level or configurations[].property_type
    property_type_raw = _text(record.get("property_type"))
    if not property_type_raw and isinstance(record.get("configurations"), list):
        for cfg in record["configurations"]:
            if isinstance(cfg, Mapping):
                property_type_raw = _text(cfg.get("property_type"))
                if property_type_raw:
                    break
    property_type = property_type_raw.lower() if property_type_raw else None
    if property_type and property_type not in _HOUSING_DOCUMENTED_PROPERTY_TYPES:
        # Keep original text but log that it's not a documented type
        pass  # Preserve as-is for visibility

    # Parse bedrooms from documented values
    exact_bedrooms, bedrooms_min = _parse_housing_bedrooms(record.get("bedrooms"))
    bedrooms = exact_bedrooms

    # Parse price from nested object
    price, price_max, currency, price_text = _parse_housing_price(record.get("price"))

    # Parse area from nested object
    area_text, carpet_sqft, builtup_sqft, super_builtup_sqft = _parse_housing_area(record.get("area"))

    # Parse location from nested object
    nested_city, nested_locality = _parse_housing_location(record.get("location"))
    # Fall back to flat fields only if nested not present
    city = nested_city or _text(record.get("city"))
    locality = nested_locality or _text(record.get("locality"))

    thumb_hc, gallery_hc = _extract_media_urls(record)
    return NormalizedProperty(
        ref=SourceRef(HOUSING_SOURCE, RecordKind.PROPERTY, external_id),
        inventory=Inventory.LIVE,
        source_label=HOUSING_LABEL,
        title=_text(record.get("title")),
        url=_sanitize_http_url(record.get("url"), require_listing_path=True),
        thumbnail_url=thumb_hc,
        gallery_urls=gallery_hc,
        description=_text(record.get("description")),
        price_basis="monthly_rent" if (purpose or "").lower() == "rent" else "total_sale_price",
        purpose=purpose,
        property_type_text=property_type_raw,
        price=price,
        price_max=price_max,
        currency=currency,
        price_text=price_text,
        bedrooms=bedrooms,
        bedrooms_min=bedrooms_min,
        bathrooms=_int(record.get("bathrooms")),
        area_text=area_text,
        carpet_sqft=carpet_sqft,
        builtup_sqft=builtup_sqft,
        super_builtup_sqft=super_builtup_sqft,
        floor=_id_text(record.get("floor")),
        total_floors=_int(record.get("total_floors")),
        furnishing=_text(record.get("furnishing")),
        society=_text(record.get("society") or record.get("project_name")),
        locality=locality,
        city=city,
        latitude=_number(record.get("latitude")),
        longitude=_number(record.get("longitude")),
        fetched_at=fetched_at,
        cached=cached,
    )


# ---------------------------------------------------------------------------
# Shared HTTP adapter
# ---------------------------------------------------------------------------

_CITY_ALIASES = {
    "bengaluru": "bangalore",
    "bangalore": "bangalore",
    "bombay": "mumbai",
    "mumbai": "mumbai",
    "gurugram": "gurgaon",
    "gurgaon": "gurgaon",
    "poona": "pune",
    "pune": "pune",
    "madras": "chennai",
    "chennai": "chennai",
    "calcutta": "kolkata",
    "kolkata": "kolkata",
}


def _city_matches(requested: str, actual: Optional[str]) -> bool:
    if not actual:
        return True
    req = _CITY_ALIASES.get(squash(requested), squash(requested))
    act = _CITY_ALIASES.get(squash(actual), squash(actual))
    return req == act or req in act or act in req


class _PortalProvider(PropertyProvider):
    """One GET /search call, no retries, defensive parsing."""

    inventory = Inventory.LIVE
    portal = ""
    key_name = ""          # shown in the "not configured" message (never the key)
    auth_header = "x-api-key"
    treat_404_as_no_match = False

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        client: Optional[httpx.AsyncClient] = None,
        diagnostic_hook: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._diagnostic_hook = diagnostic_hook
        if client is not None:
            self._client = client
            self._owns_client = False
        else:
            self._client = httpx.AsyncClient(timeout=timeout)
            self._owns_client = True

    def __repr__(self) -> str:  # never show the key
        return f"{type(self).__name__}(base_url={self._base_url!r}, configured={bool(self._api_key)})"

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # -- to be provided by each portal ---------------------------------
    @abstractmethod
    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        ...

    @abstractmethod
    def _records(self, body: Mapping[str, Any]) -> Tuple[List[Any], Mapping[str, Any]]:
        """``(records, paging)``; paging holds total/page/next_page where known."""

    @abstractmethod
    def _normalize(self, record: Mapping[str, Any], fetched_at, cached) -> NormalizedProperty:
        ...

    def _request_headers(self) -> Dict[str, str]:
        return {self.auth_header: self._api_key}

    def _record_city_ok(self, requested_city: Optional[str], listing: NormalizedProperty) -> bool:
        return True

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        return True

    # -- shared ---------------------------------------------------------
    def _extract_credits_used(self, body: Mapping[str, Any]) -> Optional[int]:
        raw = body.get("credits_used")
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            return None
        return raw

    def _raise_for_status(self, response: httpx.Response) -> None:
        """Conventional HTTP meaning; not confirmed by the providers."""
        status = response.status_code
        if status in (401, 403):
            raise InventoryAuthError("the live listings service rejected the credentials")
        if is_quota_response(status, response.text):
            raise InventoryQuotaError("the live listings service usage limit was reached")
        if status == 429:
            raise InventoryRateLimitError("the live listings service rate limit was hit")
        if status >= 400:
            detail = ""
            try:
                body = response.json()
                if isinstance(body, dict) and isinstance(body.get("error"), str):
                    detail = _redact(body["error"][:200], self._api_key)
            except ValueError:
                pass
            raise InventoryAPIError(status, detail)

    async def _prepare_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        return self.build_params(criteria)

    async def search(self, criteria: SearchCriteria) -> ProviderResult:
        if not self._api_key:
            raise InventoryConfigError(f"{self.key_name} is not configured")
        from .service import _CURRENT_CREDIT_SCOPE

        scope = _CURRENT_CREDIT_SCOPE.get()
        if scope is not None:
            scope.mark_dispatch_tracked()
        params = await self._prepare_params(criteria)  # may raise InventoryRequestError / ConfigError

        started = time.monotonic()
        from .service import _CURRENT_CREDIT_SCOPE

        scope = _CURRENT_CREDIT_SCOPE.get()
        if scope is not None:
            scope.mark_search_dispatched()
        try:
            response = await self._client.get(
                f"{self._base_url}/search",
                params=params,
                headers=self._request_headers(),
                timeout=self._timeout,
            )
        except httpx.TimeoutException:
            raise InventoryTimeoutError("the live listings service timed out") from None
        except httpx.HTTPError as exc:
            raise InventoryNetworkError(
                f"could not reach the live listings service ({type(exc).__name__})"
            ) from None
        logger.info(
            "%s search finished", self.portal,
            extra={"status_code": response.status_code,
                   "elapsed_ms": int((time.monotonic() - started) * 1000)},
        )

        if response.status_code == 404 and self.treat_404_as_no_match:
            return ProviderResult(
                source=self.source_name, inventory=self.inventory,
                sent_params=dict(params),
                notes=("the service reported no match (HTTP 404)",),
            )
        self._raise_for_status(response)

        try:
            body = response.json()
        except ValueError:
            raise InventoryResponseError("the live listings response was not valid JSON") from None
        if not isinstance(body, dict):
            raise InventoryResponseError("the live listings response was not an object")
        if body.get("success") is False:
            raise InventoryAPIError(response.status_code, "service reported failure")
        records, paging = self._records(body)

        fetched_at = parse_iso_datetime(body.get("fetched_at"))
        cached = body.get("cached") if isinstance(body.get("cached"), bool) else None
        listings: List[NormalizedProperty] = []
        excluded: Dict[str, int] = {}

        def bump(reason: str) -> None:
            excluded[reason] = excluded.get(reason, 0) + 1

        requested_city, requested_locality = split_location(criteria.location)
        diag_records: Optional[List[Dict[str, Any]]] = (
            [] if self._diagnostic_hook is not None else None
        )
        for index, record in enumerate(records):
            try:
                listing = self._normalize(record, fetched_at, cached)
            except _ProjectRecordError:
                bump(EXCLUDED_PROJECT_RECORDS)
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": EXCLUDED_PROJECT_RECORDS,
                    })
                continue
            except NormalizationError:
                bump(EXCLUDED_UNPARSEABLE)
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": EXCLUDED_UNPARSEABLE,
                    })
                continue
            if not self._record_purpose_ok(listing):
                bump(EXCLUDED_WRONG_PURPOSE)
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": EXCLUDED_WRONG_PURPOSE,
                    })
                continue
            if not self._record_city_ok(requested_city, listing):
                bump("city_not_matched")
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": "city_not_matched",
                    })
                continue
            if requested_locality and not locality_matches(
                requested_locality, listing.locality
            ):
                bump(EXCLUDED_LOCALITY_NOT_MATCHED)
                if diag_records is not None:
                    diag_records.append({
                        "index": index, "record": record,
                        "status": "excluded", "reason": EXCLUDED_LOCALITY_NOT_MATCHED,
                    })
                continue
            listings.append(listing)
            if diag_records is not None:
                diag_records.append({
                    "index": index, "record": record,
                    "status": "retained", "reason": None,
                })

        if self._diagnostic_hook is not None:
            self._diagnostic_hook({
                "provider": self.portal,
                "endpoint": f"{self._base_url}/search",
                "body": body,
                "records": diag_records or [],
            })

        credits_used = self._extract_credits_used(body)

        def _num(name: str) -> Optional[int]:
            value = paging.get(name)
            return value if isinstance(value, int) and not isinstance(value, bool) else None

        return ProviderResult(
            source=self.source_name,
            inventory=self.inventory,
            listings=tuple(listings),
            excluded=excluded,
            upstream_total=_num("total"),
            upstream_page=_num("page"),
            upstream_next_page=_num("next_page"),
            fetched_at=fetched_at,
            cached=cached,
            credits_used=credits_used,
            sent_params=dict(params),
        )


def _budget_params(criteria: SearchCriteria, min_key: str, max_key: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    if criteria.min_budget is not None:
        out[min_key] = str(int(Decimal(criteria.min_budget).to_integral_value(ROUND_FLOOR)))
    if criteria.max_budget is not None:
        out[max_key] = str(int(Decimal(criteria.max_budget).to_integral_value(ROUND_CEILING)))
    return out


class MagicbricksProvider(_PortalProvider):
    """Magicbricks listings relayed by API.SH."""

    source_name = MAGICBRICKS_SOURCE
    portal = "magicbricks"
    key_name = "APISH_API_KEY"
    treat_404_as_no_match = True  # API.SH-wide rule: an executed no-match is a 404

    def __init__(self, api_key: str, *, base_url: str = MAGICBRICKS_BASE_URL, **kw: Any) -> None:
        super().__init__(api_key, base_url=base_url, **kw)

    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        city, locality = split_location(criteria.location)
        if not city:
            # ``city`` is required by the service; a bare locality is not guessed into one.
            raise InventoryRequestError("a city is required for a Magicbricks search")
        params: Dict[str, str] = {"city": city.title(), "purpose": "sale"}
        if locality:
            params["locality"] = locality
        bedrooms = bedrooms_from_configuration(criteria.configuration)
        if bedrooms is not None:
            params["bedrooms"] = str(bedrooms)
        params.update(_budget_params(criteria, "budget_min", "budget_max"))
        if criteria.page > 1:
            params["page"] = str(int(criteria.page))
        return params

    def _extract_credits_used(self, body: Mapping[str, Any]) -> Optional[int]:
        meta = body.get("meta") if isinstance(body.get("meta"), Mapping) else {}
        raw = meta.get("credits_used", body.get("credits_used"))
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            return None
        return raw

    def _records(self, body):
        results = body.get("results")
        if not isinstance(results, list):
            raise InventoryResponseError("the live listings response had no results list")
        return results, body

    def _normalize(self, record, fetched_at, cached):
        return normalize_magicbricks_record(record, fetched_at=fetched_at, cached=cached)

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        return (listing.purpose or "sale").strip().lower() == "sale"


_NOBROKER_SALE_PURPOSES = frozenset({"SELL", "SALE", "BUY"})


class NoBrokerProvider(_PortalProvider):
    """NoBroker residential sale listings relayed by API.SH."""

    source_name = NOBROKER_SOURCE
    portal = "nobroker"
    key_name = "APISH_API_KEY"
    treat_404_as_no_match = True

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = NOBROKER_BASE_URL,
        **kw: Any,
    ) -> None:
        super().__init__(api_key, base_url=base_url, **kw)

    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        city, locality = split_location(criteria.location)
        if not city:
            raise InventoryRequestError("a city is required for a NoBroker search")
        params: Dict[str, str] = {"city": city}
        if locality:
            params["location"] = locality
        params["kind"] = "buy"
        if criteria.page > 1:
            params["page"] = str(int(criteria.page))
        return params

    def _extract_credits_used(self, body: Mapping[str, Any]) -> Optional[int]:
        meta = body.get("meta") if isinstance(body.get("meta"), Mapping) else {}
        raw = meta.get("credits_used", body.get("credits_used"))
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            return None
        return raw

    def _records(self, body):
        results = body.get("results")
        if not isinstance(results, list):
            raise InventoryResponseError("the live listings response had no results list")
        return results, body

    def _normalize(self, record, fetched_at, cached):
        return normalize_nobroker_record(record, fetched_at=fetched_at, cached=cached)

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        # Only explicit residential sale kinds are kept; RENT, missing, or
        # unexpected values are excluded rather than assumed to be for sale.
        return (listing.purpose or "").strip().upper() in _NOBROKER_SALE_PURPOSES


class _ScrappaProvider(_PortalProvider):
    """Shared base for Scrappa-relayed Indian real estate portals."""

    key_name = "SCRAPPA_API_KEY"
    auth_header = "X-API-KEY"

    def _request_headers(self) -> Dict[str, str]:
        return {self.auth_header: self._api_key, "Accept": "application/json"}

    def _extract_credits_used(self, body: Mapping[str, Any]) -> Optional[int]:
        meta = body.get("meta") if isinstance(body.get("meta"), Mapping) else {}
        raw = meta.get("credits_used", body.get("credits_used"))
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            return None
        return raw

    def _records(self, body):
        data = body.get("data")
        if not isinstance(data, Mapping) or not isinstance(data.get("items"), list):
            raise InventoryResponseError("the live listings response had no items list")
        paging: Dict[str, Any] = {"total": data.get("total"), "page": data.get("page")}
        page = data.get("page")
        if data.get("has_more") is True and isinstance(page, int) and not isinstance(page, bool):
            paging["next_page"] = page + 1
        return data["items"], paging


class _InflightLookup:
    """Reference-counted singleflight task for one cache key."""

    def __init__(self, task: asyncio.Task) -> None:
        self.task = task
        self.waiters = 0


class _BudgetSkipError(Exception):
    """Internal signal when an initiator loses its budget check before dispatch."""


class LocalityCache:
    """Async-safe in-memory TTL cache for portal locality lookups."""

    def __init__(
        self,
        positive_ttl_seconds: float = 86400.0,
        negative_ttl_seconds: float = 3600.0,
        *,
        max_entries: int = 500,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._pos_ttl = max(0.0, float(positive_ttl_seconds))
        self._neg_ttl = max(0.0, float(negative_ttl_seconds))
        self._max = max(1, int(max_entries))
        self._clock = clock
        self._items: "OrderedDict[Hashable, Tuple[float, Any]]" = OrderedDict()
        self._lock = threading.Lock()
        self._inflight: Dict[Tuple[int, Hashable], _InflightLookup] = {}

    @staticmethod
    def make_key(
        city: str,
        locality: str,
        category: str = "buy",
        *,
        provider: str = "",
    ) -> Tuple[str, ...]:
        base = (squash(city), squash(locality), (category or "buy").strip().lower())
        if provider:
            return (provider.strip().lower(),) + base
        return base

    def get(self, key: Hashable) -> Tuple[bool, Any]:
        with self._lock:
            entry = self._items.get(key)
            if entry is None:
                return False, None
            expires_at, value = entry
            if self._clock() >= expires_at:
                del self._items[key]
                return False, None
            self._items.move_to_end(key)
            return True, value

    def put(self, key: Hashable, value: Any) -> None:
        ttl = self._pos_ttl if value is not None else self._neg_ttl
        if ttl <= 0:
            return
        with self._lock:
            self._items[key] = (self._clock() + ttl, value)
            self._items.move_to_end(key)
            while len(self._items) > self._max:
                self._items.popitem(last=False)

    def active_tasks(self) -> List[asyncio.Task]:
        return [entry.task for entry in self._inflight.values() if not entry.task.done()]

    async def coalesce(self, key: Hashable, factory: Callable[[], Any]) -> Any:
        hit, value = self.get(key)
        if hit:
            return value
        loop_key = (id(asyncio.get_running_loop()), key)
        entry = self._inflight.get(loop_key)
        if entry is None or entry.task.done():
            task = asyncio.create_task(factory())
            entry = _InflightLookup(task)
            self._inflight[loop_key] = entry

            def _on_done(done_task: asyncio.Task, lk=loop_key, ent=entry) -> None:
                if not done_task.cancelled():
                    done_task.exception()
                if self._inflight.get(lk) is ent:
                    self._inflight.pop(lk, None)

            task.add_done_callback(_on_done)

        entry.waiters += 1
        try:
            return await asyncio.shield(entry.task)
        finally:
            entry.waiters -= 1
            if entry.waiters <= 0:
                if not entry.task.done():
                    entry.task.cancel()
                    await asyncio.gather(entry.task, return_exceptions=True)
                if self._inflight.get(loop_key) is entry:
                    self._inflight.pop(loop_key, None)


_AUTOCOMPLETE_NON_BILLABLE_STATUSES = frozenset({404, 422, 503})


class SquareYardsProvider(_ScrappaProvider):
    """Square Yards listings relayed by Scrappa."""

    source_name = SQUAREYARDS_SOURCE
    portal = "squareyards"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = SQUAREYARDS_BASE_URL,
        locality_cache: Optional[LocalityCache] = None,
        require_credit_scope: bool = True,
        **kw: Any,
    ) -> None:
        super().__init__(api_key, base_url=base_url, **kw)
        self._locality_cache = (
            locality_cache if locality_cache is not None else LocalityCache()
        )
        self._require_credit_scope = bool(require_credit_scope)

    async def close(self) -> None:
        if not self._owns_client:
            return
        active = self._locality_cache.active_tasks()
        if active:
            client = self._client

            async def _close_when_done() -> None:
                await asyncio.gather(*active, return_exceptions=True)
                await client.aclose()

            asyncio.create_task(_close_when_done())
            return
        await self._client.aclose()

    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        city, _locality = split_location(criteria.location)
        if not city:
            raise InventoryRequestError("a city is required for a Square Yards search")
        params: Dict[str, str] = {"city": city.title(), "category": "buy"}
        bedrooms = bedrooms_from_configuration(criteria.configuration)
        if bedrooms is not None:
            params["bedrooms"] = str(bedrooms)
        params.update(_budget_params(criteria, "min_price", "max_price"))
        if criteria.page > 1:
            params["page"] = str(int(criteria.page))
        return params

    async def _prepare_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        params = self.build_params(criteria)
        city, locality = split_location(criteria.location)
        if city and locality:
            locality_id = await self._resolve_locality_id(
                city, locality, category=params["category"]
            )
            if isinstance(locality_id, int) and not isinstance(locality_id, bool):
                params["locality"] = str(locality_id)
        return params

    async def _resolve_locality_id(
        self, city: str, locality: str, *, category: str = "buy"
    ) -> Optional[int]:
        q = locality.strip()
        if len(q) < 2 or len(q) > 80:
            return None
        cache_key = LocalityCache.make_key(city, locality, category)
        hit, cached_id = self._locality_cache.get(cache_key)
        if hit:
            return cached_id

        from .service import _CURRENT_CREDIT_SCOPE

        scope = _CURRENT_CREDIT_SCOPE.get()
        if scope is None and self._require_credit_scope:
            return None
        if scope is not None and not scope.can_reserve():
            # Only 1 credit remained (reserved for /search): skip autocomplete
            # without entering coalesce() so other eligible callers are unaffected.
            return None

        owner_subcall: List[Any] = []

        async def _fetch() -> Optional[int]:
            re_hit, re_id = self._locality_cache.get(cache_key)
            if re_hit:
                return re_id

            subcall = scope.try_reserve("autocomplete") if scope is not None else None
            if scope is not None and subcall is None:
                raise _BudgetSkipError()
            if subcall is not None:
                owner_subcall.append(subcall)

            try:
                response = await self._client.get(
                    f"{self._base_url}/autocomplete",
                    params={"q": q, "city": city.title(), "category": category},
                    headers=self._request_headers(),
                    timeout=self._timeout,
                )
            except asyncio.CancelledError:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", "CancelledError")
                raise
            except (httpx.TimeoutException, httpx.HTTPError) as exc:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", type(exc).__name__)
                return None

            if response.status_code in _AUTOCOMPLETE_NON_BILLABLE_STATUSES:
                if subcall is not None:
                    subcall.settle(0, 0, "failed", f"http_{response.status_code}")
                return None
            if response.status_code >= 400:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", f"http_{response.status_code}")
                return None

            try:
                body = response.json()
            except ValueError:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", "invalid_json")
                return None
            if not isinstance(body, Mapping) or body.get("success") is not True:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", "invalid_response")
                return None

            if subcall is not None:
                meta = body.get("meta") if isinstance(body.get("meta"), Mapping) else {}
                raw_credits = meta.get("credits_used", body.get("credits_used"))
                if (
                    isinstance(raw_credits, int)
                    and not isinstance(raw_credits, bool)
                    and raw_credits >= 0
                ):
                    subcall.settle(raw_credits, 0, "ok")
                else:
                    subcall.settle(0, 1, "ok")

            data = body.get("data")
            if not isinstance(data, Mapping) or not isinstance(data.get("items"), list):
                return None

            target_city = squash(city)
            target_locality = squash(locality)
            matched_ids: set[int] = set()
            for item in data["items"]:
                if not isinstance(item, Mapping):
                    continue
                if (str(item.get("type") or "")).strip().lower() != "locality":
                    continue
                loc_id = item.get("locality_id")
                if not isinstance(loc_id, int) or isinstance(loc_id, bool) or loc_id <= 0:
                    continue
                item_city = _text(item.get("city"))
                if item_city and squash(item_city) != target_city:
                    continue
                item_name = _text(item.get("name"))
                if item_name and squash(item_name) == target_locality:
                    matched_ids.add(loc_id)

            resolved = next(iter(matched_ids)) if len(matched_ids) == 1 else None
            self._locality_cache.put(cache_key, resolved)
            return resolved

        try:
            return await self._locality_cache.coalesce(cache_key, _fetch)
        except _BudgetSkipError:
            return None
        except asyncio.CancelledError:
            # If this caller funded the inflight subcall and is cancelled while
            # another waiter keeps the shared task alive, settle conservatively
            # before this caller's DB session / request context closes.
            if owner_subcall:
                owner_subcall[0].settle(0, 1, "failed", "CancelledError")
            raise

    def _normalize(self, record, fetched_at, cached):
        return normalize_squareyards_record(record, fetched_at=fetched_at, cached=cached)

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        return (listing.purpose or "sale").strip().lower() == "sale"


# Verified via Scrappa Housing.com /cities, /autocomplete, and /search live run
# on 2026-12-16 (Phase 6F.5B): Housing.com /cities returned name="Bengaluru",
# slug="bengaluru", id="d94a0854185332e78d1b" (Bangalore 404s on Housing.com).
_HOUSING_VERIFIED_CITY_MAP: Dict[str, str] = {
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
}


class HousingComProvider(_ScrappaProvider):
    """Housing.com residential sale/rent listings relayed by Scrappa.

    Verified from Scrappa docs: ``GET https://scrappa.co/api/housing-com/search``
    with ``X-API-KEY`` and ``Accept: application/json``.

    Required parameters:
    - service: "buy" or "rent"
    - city: documented city name or identifier

    Supported optional parameters:
    - location: locality text (e.g., "Whitefield")
    - canonical: (not used; never sent with location simultaneously)
    - price_min, price_max: budget in INR
    - area_min, area_max: area filters
    - bedrooms: documented values "1rk", "1", "2", "3", "4", "5", "5+"
    - property_type: documented types (apartment, independent_house, etc.)
    - furnishing: only for rent service
    - listed_by: owner/agent/builder
    - added_within_days: recency filter
    - sort, order: sorting
    - page: page number starting at 1

    Response envelope: data.listings[] with pagination in data.page, data.size, data.count, data.has_more, data.total_count
    """

    source_name = HOUSING_SOURCE
    portal = "housing"

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = HOUSING_BASE_URL,
        locality_cache: Optional[LocalityCache] = None,
        require_credit_scope: bool = True,
        verified_city: Optional[str] = None,
        verified_city_for: Optional[str] = None,
        **kw: Any,
    ) -> None:
        super().__init__(api_key, base_url=base_url, **kw)
        self._locality_cache = (
            locality_cache if locality_cache is not None else LocalityCache()
        )
        self._require_credit_scope = bool(require_credit_scope)
        self._verified_city = (verified_city or "").strip() or None
        self._verified_city_for = (verified_city_for or "").strip() or None

    def _outgoing_city(self, requested_city: str) -> str:
        """Return verified provider city name/ID verbatim, else verified map or title-cased city."""
        if self._verified_city:
            if self._verified_city_for:
                if _city_matches(requested_city, self._verified_city_for):
                    return self._verified_city
            elif any(ch.isdigit() for ch in self._verified_city) or _city_matches(
                requested_city, self._verified_city
            ):
                return self._verified_city
        mapped = _HOUSING_VERIFIED_CITY_MAP.get(squash(requested_city))
        if mapped:
            return mapped
        return requested_city.title()

    async def close(self) -> None:
        if not self._owns_client:
            return
        active = self._locality_cache.active_tasks()
        if active:
            client = self._client

            async def _close_when_done() -> None:
                await asyncio.gather(*active, return_exceptions=True)
                await client.aclose()

            asyncio.create_task(_close_when_done())
            return
        await self._client.aclose()

    def _parse_error_envelope(
        self, status: int, response: httpx.Response
    ) -> Tuple[Optional[bool], str, str]:
        """Extract (billable, provider_code, detail) from a Housing.com error response."""
        try:
            body = response.json()
        except ValueError:
            return None, "", ""
        if not isinstance(body, Mapping):
            return None, "", ""

        meta = body.get("meta")
        billable: Optional[bool] = None
        if isinstance(meta, Mapping):
            raw_billable = meta.get("billable")
            if isinstance(raw_billable, bool):
                billable = raw_billable
            raw_credits = meta.get("credits_used", body.get("credits_used"))
            if (
                billable is False
                and isinstance(raw_credits, int)
                and not isinstance(raw_credits, bool)
                and raw_credits > 0
            ):
                # Contradictory metadata: fall back to conservative unknown billing.
                billable = None

        provider_code = ""
        detail = ""
        err_obj = body.get("error")
        if isinstance(err_obj, Mapping):
            ft = _text(err_obj.get("failure_type"))
            if ft:
                provider_code = _redact(ft[:80], self._api_key)
            msg = _text(err_obj.get("message"))
            if msg:
                detail = _redact(msg[:200], self._api_key)
        elif isinstance(err_obj, str):
            detail = _redact(err_obj[:200], self._api_key)

        if (
            status == 422
            and billable is None
            and isinstance(body.get("errors"), Mapping)
            and isinstance(body.get("message"), str)
        ):
            # Documented 422 validation envelope has no meta block and is non-billable.
            billable = False
            provider_code = provider_code or "validation_error"
            if not detail:
                detail = _redact(body["message"][:200], self._api_key)

        if not detail and isinstance(body.get("message"), str):
            detail = _redact(body["message"][:200], self._api_key)

        return billable, provider_code, detail

    def _raise_for_status(self, response: httpx.Response) -> None:
        status = response.status_code
        if status in (401, 403):
            raise InventoryAuthError("the live listings service rejected the credentials")
        if is_quota_response(status, response.text):
            raise InventoryQuotaError("the live listings service usage limit was reached")
        if status == 429:
            raise InventoryRateLimitError("the live listings service rate limit was hit")
        if status >= 400:
            billable, provider_code, detail = self._parse_error_envelope(status, response)
            raise InventoryAPIError(
                status,
                detail,
                billable=billable,
                provider_code=provider_code,
            )

    def build_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        city, locality = split_location(criteria.location)
        if not city:
            raise InventoryRequestError("a city is required for a Housing.com search")

        # Determine service from criteria (default to buy for residential sale)
        # For now, only buy is supported; rent would need a separate criteria field
        service = "buy"

        params: Dict[str, str] = {
            "service": service,
            "city": self._outgoing_city(city),
        }

        # Add locality if provided (never send both location and canonical)
        if locality:
            params["location"] = locality

        # Map bedrooms from configuration to documented Housing.com values
        bedrooms = bedrooms_from_configuration(criteria.configuration)
        if bedrooms is not None:
            # Housing.com uses "1", "2", "3", "4", "5", "5+", "1rk"
            if bedrooms >= 5:
                params["bedrooms"] = "5+"
            else:
                params["bedrooms"] = str(bedrooms)

        # Map budget to price_min/price_max (in INR)
        if criteria.min_budget is not None:
            params["price_min"] = str(int(Decimal(criteria.min_budget).to_integral_value(ROUND_FLOOR)))
        if criteria.max_budget is not None:
            params["price_max"] = str(int(Decimal(criteria.max_budget).to_integral_value(ROUND_CEILING)))

        # Property type mapping (only send documented types)
        if criteria.property_type:
            doc_type = self._map_property_type(criteria.property_type)
            if doc_type:
                params["property_type"] = doc_type

        # Page (only for page > 1)
        if criteria.page > 1:
            params["page"] = str(int(criteria.page))

        return params

    async def _prepare_params(self, criteria: SearchCriteria) -> Dict[str, str]:
        params = self.build_params(criteria)
        city, locality = split_location(criteria.location)
        if city and locality:
            canonical = await self._resolve_canonical_locality(
                city, locality, service=params["service"]
            )
            params.pop("location", None)
            params["canonical"] = canonical
        return params

    @staticmethod
    def _candidate_matches(
        item: Mapping[str, Any], requested_city: str, requested_locality: str
    ) -> Optional[str]:
        if item.get("usable_in_search") is not True:
            return None
        item_type = (str(item.get("type") or "")).strip().lower()
        if item_type not in {"locality", "sublocality"}:
            return None

        raw_canonical = item.get("canonical")
        if not isinstance(raw_canonical, str):
            return None
        canonical = raw_canonical.strip()
        if not canonical.startswith("/") or "://" in canonical or len(canonical) < 4:
            return None

        item_name = _text(item.get("name"))
        if not item_name:
            return None
        name_parts = [p.strip() for p in item_name.split(",") if p.strip()]
        target_loc = squash(requested_locality)
        if squash(name_parts[0]) != target_loc and squash(item_name) != target_loc:
            return None

        # Verify city association from explicit item.city, canonical path city segment,
        # and trailing city suffix in item.name (data.city alone is insufficient because
        # e.g. data.city="Mumbai" can return Thane candidates). All present signals must agree.
        city_signals: List[str] = []
        explicit_city = _text(item.get("city"))
        if explicit_city:
            city_signals.append(explicit_city)
        segments = [seg for seg in canonical.split("/") if seg]
        if len(segments) >= 4 and segments[0].lower() == "in" and segments[1].lower() in {"buy", "rent"}:
            city_signals.append(segments[2].replace("-", " ").replace("_", " "))
        if len(name_parts) >= 2:
            city_signals.append(name_parts[-1])
        if not city_signals:
            return None
        if not all(_city_matches(requested_city, sig) for sig in city_signals):
            return None
        return canonical

    async def _resolve_canonical_locality(
        self, city: str, locality: str, *, service: str = "buy"
    ) -> str:
        q = locality.strip()
        if len(q) < 2 or len(q) > 100:
            raise InventoryRequestError("locality query must be between 2 and 100 characters")

        outgoing_city = self._outgoing_city(city)
        cache_key = LocalityCache.make_key(outgoing_city, locality, service, provider=self.portal)
        hit, cached_val = self._locality_cache.get(cache_key)
        if hit:
            if isinstance(cached_val, str) and cached_val:
                return cached_val
            raise InventoryAPIError(
                404,
                "locality could not be resolved",
                billable=False,
                provider_code="locality_unresolved",
                request_sent=False,
            )

        from .service import _CURRENT_CREDIT_SCOPE

        scope = _CURRENT_CREDIT_SCOPE.get()
        if scope is None and self._require_credit_scope:
            raise InventoryRequestError("credit scope is required for Housing.com locality lookup")
        if scope is not None and not scope.can_reserve():
            raise InventoryBudgetError("insufficient credits for Housing.com autocomplete and search")

        owner_subcall: List[Any] = []
        subcall_failure: List[Tuple[int, Optional[bool], str, str]] = []

        async def _fetch() -> Optional[str]:
            re_hit, re_val = self._locality_cache.get(cache_key)
            if re_hit:
                return re_val

            subcall = scope.try_reserve("autocomplete") if scope is not None else None
            if scope is not None and subcall is None:
                raise _BudgetSkipError()
            if subcall is not None:
                owner_subcall.append(subcall)

            try:
                response = await self._client.get(
                    f"{self._base_url}/autocomplete",
                    params={"query": q, "city": outgoing_city, "limit": "10"},
                    headers=self._request_headers(),
                    timeout=self._timeout,
                )
            except asyncio.CancelledError:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", "CancelledError")
                raise
            except httpx.TimeoutException:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", "TimeoutException")
                subcall_failure.append((504, None, "timeout", "autocomplete timed out"))
                return None
            except httpx.HTTPError as exc:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", type(exc).__name__)
                subcall_failure.append((502, None, "network_error", type(exc).__name__))
                return None

            if response.status_code >= 400:
                billable, pcode, detail = self._parse_error_envelope(response.status_code, response)
                if subcall is not None:
                    unconf = 0 if billable is False else 1
                    subcall.settle(0, unconf, "failed", f"http_{response.status_code}")
                subcall_failure.append((response.status_code, billable, pcode, detail))
                return None

            try:
                body = response.json()
            except ValueError:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", "invalid_json")
                subcall_failure.append((502, None, "invalid_json", "invalid autocomplete JSON"))
                return None
            if not isinstance(body, Mapping) or body.get("success") is not True:
                if subcall is not None:
                    subcall.settle(0, 1, "failed", "invalid_response")
                subcall_failure.append((502, None, "invalid_response", "invalid autocomplete envelope"))
                return None

            if subcall is not None:
                raw_credits = self._extract_credits_used(body)
                if raw_credits is not None:
                    subcall.settle(raw_credits, 0, "ok")
                else:
                    subcall.settle(0, 1, "ok")

            data = body.get("data")
            if not isinstance(data, Mapping) or not isinstance(data.get("results"), list):
                subcall_failure.append((502, None, "invalid_response", "missing autocomplete results"))
                return None

            resp_city = _text(data.get("city"))
            if resp_city and not _city_matches(city, resp_city):
                self._locality_cache.put(cache_key, None)
                return None

            matched_canonicals: set[str] = set()
            for item in data["results"]:
                if not isinstance(item, Mapping):
                    continue
                cand = self._candidate_matches(item, city, locality)
                if cand:
                    matched_canonicals.add(cand)

            resolved = next(iter(matched_canonicals)) if len(matched_canonicals) == 1 else None
            self._locality_cache.put(cache_key, resolved)
            return resolved

        try:
            resolved = await self._locality_cache.coalesce(cache_key, _fetch)
        except _BudgetSkipError:
            raise InventoryBudgetError("insufficient credits for Housing.com autocomplete and search") from None
        except asyncio.CancelledError:
            if owner_subcall:
                owner_subcall[0].settle(0, 1, "failed", "CancelledError")
            raise

        if resolved:
            return resolved
        if subcall_failure:
            st, _bill, pcode, detail = subcall_failure[0]
            raise InventoryAPIError(
                st,
                detail,
                billable=False,
                provider_code=pcode,
                request_sent=False,
            )
        raise InventoryAPIError(
            404,
            "locality could not be resolved",
            billable=False,
            provider_code="locality_unresolved",
            request_sent=False,
        )

    def _map_property_type(self, property_type: str) -> Optional[str]:
        """Map RealtyVoice property type to documented Housing.com property type."""
        if not property_type:
            return None
        normalized = property_type.strip().lower().replace(" ", "_").replace("-", "_")
        # Handle flat/apartment aliases
        if normalized in {"flat", "apartment"}:
            return "apartment"
        if normalized in _HOUSING_DOCUMENTED_PROPERTY_TYPES:
            return normalized
        return None  # Don't send undocumented types

    def _extract_credits_used(self, body: Mapping[str, Any]) -> Optional[int]:
        meta = body.get("meta") if isinstance(body.get("meta"), Mapping) else {}
        raw = meta.get("credits_used", body.get("credits_used"))
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
            return None
        return raw

    def _records(self, body):
        """Parse Housing.com response envelope: data.listings[]"""
        data = body.get("data")
        if not isinstance(data, Mapping):
            raise InventoryResponseError("the live listings response had no data object")

        listings = data.get("listings")
        if not isinstance(listings, list):
            raise InventoryResponseError("the live listings response had no listings list")

        # Extract pagination metadata
        paging: Dict[str, Any] = {}
        page = data.get("page")
        if isinstance(page, int) and not isinstance(page, bool):
            paging["page"] = page
        size = data.get("size")
        if isinstance(size, int) and not isinstance(size, bool):
            paging["size"] = size
        count = data.get("count")
        if isinstance(count, int) and not isinstance(count, bool):
            paging["count"] = count
        has_more = data.get("has_more")
        if has_more is True and isinstance(page, int) and not isinstance(page, bool):
            paging["next_page"] = page + 1
        total_count = data.get("total_count")
        if isinstance(total_count, int) and not isinstance(total_count, bool):
            paging["total"] = total_count

        # Also check for meta.rows_removed_by_guard
        meta = body.get("meta")
        if isinstance(meta, Mapping):
            rows_removed = meta.get("rows_removed_by_guard")
            if isinstance(rows_removed, int) and not isinstance(rows_removed, bool):
                paging["rows_removed_by_guard"] = rows_removed

        return listings, paging

    def _normalize(self, record, fetched_at, cached):
        return normalize_housing_record(record, fetched_at=fetched_at, cached=cached)

    def _record_city_ok(self, requested_city: Optional[str], listing: NormalizedProperty) -> bool:
        if not requested_city or not listing.city:
            return True
        return _city_matches(requested_city, listing.city)

    def _record_purpose_ok(self, listing: NormalizedProperty) -> bool:
        """Validate listing purpose matches the search service (buy/rent)."""
        purpose = (listing.purpose or "").strip().upper()
        # For buy service, only accept BUY/SALE/RESALE
        # For rent service, only accept RENT/LEASE
        # This provider currently only supports buy
        if purpose not in _HOUSING_SALE_PURPOSES:
            return False

        # Exclude non-residential property types
        prop_type = (listing.property_type_text or "").strip().upper()
        if any(tok in prop_type for tok in _HOUSING_NON_RESIDENTIAL_TOKENS):
            return False

        return True
