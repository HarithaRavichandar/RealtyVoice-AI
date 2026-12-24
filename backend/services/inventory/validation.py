# -*- coding: utf-8 -*-
"""Local checks of live listings against what the customer asked for.

API.SH filters on its side, but its filters are not trusted: in a real
response for ``budget_max=15000000`` several project records had a cheapest
2 BHK above that cap. Every live listing is therefore re-checked here.

Each check returns one of:

* ``match``          the listing satisfies the criterion;
* ``mismatch``       the listing clearly does not (it is dropped);
* ``unknown``        the listing does not say enough to tell;
* ``not_requested``  the customer did not ask for it.

Unknown is never treated as a mismatch, and never as a match.
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from decimal import Decimal
from typing import Optional

from .models import NormalizedProperty

MATCH = "match"
MISMATCH = "mismatch"
UNKNOWN = "unknown"
NOT_REQUESTED = "not_requested"

# Property types API.SH documents for its ``type`` filter.
DOCUMENTED_TYPES = (
    "apartment",
    "independent_house",
    "villa",
    "builder_floor",
    "plot",
    "studio",
    "serviced_apartment",
    "farm_house",
    "agricultural_land",
)
# The one type string seen in a real record for a documented type.
_VERIFIED_TYPE_TEXT = {"apartment": "Residential Apartment"}

_BHK = re.compile(r"^\s*(\d+)\s*[-‑–— ]?\s*bhk\s*$", re.IGNORECASE)
_BHK_MIN = re.compile(r"^\s*(\d+)\s*\+\s*bhk\s*$", re.IGNORECASE)


def documented_type(property_type: Optional[str]) -> Optional[str]:
    """The documented ``type`` token for a customer's wording, or ``None``."""
    if not property_type:
        return None
    token = re.sub(r"[\s\-]+", "_", property_type.strip().lower())
    return token if token in DOCUMENTED_TYPES else None


def bedrooms_from_configuration(configuration: Optional[str]) -> Optional[int]:
    """``"2 BHK"`` -> 2. Anything else (for example ``"Studio"``, ``"4+ BHK"``) -> ``None``."""
    if not configuration:
        return None
    match = _BHK.match(configuration)
    return int(match.group(1)) if match else None


def bedrooms_min_from_configuration(configuration: Optional[str]) -> Optional[int]:
    """``"4+ BHK"`` -> 4. Anything else -> ``None``."""
    if not configuration:
        return None
    match = _BHK_MIN.match(configuration)
    return int(match.group(1)) if match else None


def check_budget(
    listing: NormalizedProperty,
    min_budget: Optional[Decimal],
    max_budget: Optional[Decimal],
) -> str:
    """Interval overlap, the same rule the SQL search uses for demo data."""
    if min_budget is None and max_budget is None:
        return NOT_REQUESTED
    low = listing.price if listing.price is not None else listing.price_max
    high = listing.price_max if listing.price_max is not None else listing.price
    if low is None or high is None or low > high:
        return UNKNOWN
    if max_budget is not None and low > max_budget:
        return MISMATCH
    if min_budget is not None and high < min_budget:
        return MISMATCH
    return MATCH


_LOCALITY_ALIAS_CANON = {
    "bengaluru": "bangalore",
    "kr puram": "krishnarajapuram",
    "k r puram": "krishnarajapuram",
    "yeshwantpur": "yeshwanthpur",
    "bombay": "mumbai",
    "gurgaon": "gurugram",
    "j p nagar": "jp nagar",
}


def _canon_place(text: Optional[str]) -> str:
    if not text:
        return ""
    norm = re.sub(r"[^a-z0-9\s]", " ", text.strip().lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return _LOCALITY_ALIAS_CANON.get(norm, norm)


def _title_conflicts_with_locality(
    title: str,
    locality: Optional[str],
    *,
    project_name: Optional[str] = None,
    city: Optional[str] = None,
) -> bool:
    """Return True if *title* names a different trailing locality than *locality*."""
    if not title or not locality:
        return False
    m = re.search(r"\bin\s+(?!.*\bin\b)([A-Za-z][A-Za-z0-9\s-]{2,40})$", title.strip(), re.IGNORECASE)
    if not m:
        return False
    title_loc = _canon_place(m.group(1))
    norm_loc = _canon_place(locality)
    if not title_loc or not norm_loc:
        return False
    if title_loc in norm_loc or norm_loc in title_loc:
        return False
    if project_name:
        norm_proj = _canon_place(project_name)
        if norm_proj and (title_loc in norm_proj or norm_proj in title_loc):
            return False
    if city:
        norm_city = _canon_place(city)
        if norm_city and (title_loc in norm_city or norm_city in title_loc):
            return False
    return True


def _title_bhk_check(listing: NormalizedProperty, wanted: Optional[int], wanted_min: Optional[int]) -> str:
    """Conservative title-based BHK fallback when structured bedroom fields are absent."""
    title = listing.title or ""
    if not title or _title_conflicts_with_locality(
        title,
        listing.locality,
        project_name=getattr(listing, "society", None) or getattr(listing, "project_name", None),
        city=getattr(listing, "city", None),
    ):
        return UNKNOWN

    # Ambiguous multi-configuration titles (e.g., "2 & 3 BHK", "2/3 BHK", "2, 3 BHK")
    if re.search(r"\b\d+(?:\s*[,/&]\s*\d+|\s+and\s+\d+)+\s*bhk\b", title, re.IGNORECASE):
        return UNKNOWN

    # Handle explicit "N+ BHK" in title (e.g., "4+ BHK")
    plus_matches = re.findall(r"\b(\d+)\s*\+\s*bhk\b", title, re.IGNORECASE)
    if plus_matches:
        vals = {int(v) for v in plus_matches}
        if len(vals) == 1:
            t_min = next(iter(vals))
            if wanted is not None:
                return MISMATCH if wanted < t_min else UNKNOWN
            if wanted_min is not None:
                return MATCH if t_min >= wanted_min else MISMATCH
        return UNKNOWN

    matches = re.findall(r"\b(\d+)\s*bhk\b", title, re.IGNORECASE)
    if not matches:
        return UNKNOWN
    distinct = {int(v) for v in matches}
    if len(distinct) > 1:
        # Multi-configuration project/unit title (e.g. "2 & 3 BHK")
        if wanted is not None:
            return MATCH if wanted in distinct else MISMATCH
        if wanted_min is not None:
            return MATCH if any(v >= wanted_min for v in distinct) else MISMATCH
        return UNKNOWN

    t_bhk = next(iter(distinct))
    if wanted is not None:
        return MATCH if t_bhk == wanted else MISMATCH
    if wanted_min is not None:
        return MATCH if t_bhk >= wanted_min else MISMATCH
    return UNKNOWN


def check_bedrooms(listing: NormalizedProperty, configuration: Optional[str]) -> str:
    if not configuration:
        return NOT_REQUESTED
    wanted = bedrooms_from_configuration(configuration)
    wanted_min = bedrooms_min_from_configuration(configuration)

    # If exact bedrooms are requested, match exact counts and exclude listings
    # whose stated minimum (e.g., "4+ BHK") already exceeds the request.
    if wanted is not None:
        if listing.bedrooms is not None:
            return MATCH if listing.bedrooms == wanted else MISMATCH
        if listing.bedrooms_min is not None:
            return MISMATCH if wanted < listing.bedrooms_min else UNKNOWN
        return _title_bhk_check(listing, wanted, None)

    # If bedrooms is unknown but bedrooms_min is available (e.g., "4+ BHK")
    if wanted_min is not None:
        if listing.bedrooms is not None:
            # Has exact bedroom count - compare against minimum
            return MATCH if listing.bedrooms >= wanted_min else MISMATCH
        elif listing.bedrooms_min is not None:
            # Also has a minimum (e.g., another "4+ BHK" listing)
            return MATCH if listing.bedrooms_min >= wanted_min else MISMATCH
        return _title_bhk_check(listing, None, wanted_min)

    return UNKNOWN


def check_property_type(listing: NormalizedProperty, property_type: Optional[str]) -> str:
    """Type is never a mismatch: only one wording is verified (apartment)."""
    if not property_type:
        return NOT_REQUESTED
    token = documented_type(property_type)
    verified = _VERIFIED_TYPE_TEXT.get(token or "")
    if verified and listing.property_type_text == verified:
        return MATCH
    return UNKNOWN


def check_possession(listing: NormalizedProperty, cutoff: Optional[date]) -> str:
    """"On or before" ``cutoff``, without inventing a day of the month."""
    if cutoff is None:
        return NOT_REQUESTED
    if listing.possession_date is not None:
        return MATCH if listing.possession_date <= cutoff else MISMATCH
    if listing.possession_month is None:
        return UNKNOWN
    year, month = listing.possession_month
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    if first > cutoff:
        return MISMATCH  # the whole month is after the cutoff
    if last <= cutoff:
        return MATCH  # the whole month is on or before the cutoff
    return UNKNOWN  # the cutoff falls inside that month
