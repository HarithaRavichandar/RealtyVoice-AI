# -*- coding: utf-8 -*-
"""Bounded, cached Geoapify geocoding for displayed/selected properties without bulk geocoding."""

from __future__ import annotations

from collections import OrderedDict
import logging
import re
import time
from typing import Any, Optional

import httpx

from backend import config as app_config
from .routing import validate_coordinates

logger = logging.getLogger(__name__)

_GEOCODE_CACHE: OrderedDict[str, tuple[float, Optional[dict[str, Any]]]] = OrderedDict()
_CACHE_TTL_SECONDS = 3600.0
_MAX_CACHE_ENTRIES = 512


_CITY_ALIASES = {
    "bengaluru": {"bengaluru", "bangalore"},
    "bangalore": {"bengaluru", "bangalore"},
    "mumbai": {"mumbai", "bombay"},
    "gurugram": {"gurugram", "gurgaon"},
    "gurgaon": {"gurugram", "gurgaon"},
}

_GEOCODER_VERSION = "2a5.1"
_LOCALITY_RESULT_TYPES = frozenset({"suburb", "locality", "neighbourhood", "district", "quarter", "city_block", "city", "town", "village"})
_BROADER_LOCALITY_PREFIX_RE = re.compile(r"^(?:sector|phase|stage|block|pocket)\s+[a-z0-9]+\s+", re.IGNORECASE)
_DIRECTIONAL_CITY_RE = re.compile(r"\s+(?:east|west|north|south|central)$", re.IGNORECASE)
_ORDINAL_SUFFIX_RE = re.compile(r"\b(\d+)(?:st|nd|rd|th)\b", re.IGNORECASE)


def _normalize_city(city: str) -> str:
    return _DIRECTIONAL_CITY_RE.sub("", (city or "").strip())


def _normalize_locality(locality: str, city: str = "") -> str:
    loc = (locality or "").strip()
    if "," in loc:
        head = loc.split(",", 1)[0].strip()
        tail = loc.split(",", 1)[1].strip().lower()
        c_norm = _normalize_city(city).lower()
        if tail in _CITY_ALIASES.get(c_norm, {c_norm, "bangalore", "bengaluru", "mumbai", "delhi", "hyderabad", "pune", "chennai"}):
            loc = head
    loc = _ORDINAL_SUFFIX_RE.sub(r"\1", loc)
    return re.sub(r"\s+", " ", loc).strip()


def _tokens(val: str) -> set[str]:
    stop = {"in", "the", "at", "of", "and", "road", "rd", "street", "st", "layout", "india", "apartments", "apartment", "flat", "residency"}
    return {t for t in re.findall(r"[a-z0-9]+", val.lower()) if len(t) >= 2 and t not in stop}


def _edit_distance_le2_or_transposition(a: str, b: str) -> bool:
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diffs = sum(1 for x, y in zip(a, b) if x != y)
        if diffs <= 1:
            return True
        # Allow single-character transposition / reordering when sorted characters match (e.g. sobha <-> shoba)
        return len(a) >= 5 and sorted(a) == sorted(b)
    if len(a) > len(b):
        a, b = b, a
    i = j = diffs = 0
    while i < len(a) and j < len(b):
        if a[i] != b[j]:
            diffs += 1
            if diffs > 1:
                return False
            j += 1
        else:
            i += 1
            j += 1
    return True


def _extract_project_from_title(title: str, locality: str, city: str) -> str:
    t = str(title or "").strip()
    if not t:
        return ""
    loc_low = _normalize_locality(locality, city).lower()
    city_low = _normalize_city(city).lower()
    for m in re.finditer(r"\bin\s+([A-Z][A-Za-z0-9\s&'-]{2,60}?)(?=\s+(?:at|for\s+sale|for\s+rent|in|near|on)\b|$)", t, re.IGNORECASE):
        cand = re.sub(r"\s+", " ", m.group(1)).strip()
        cand_low = cand.lower()
        if not cand_low or cand_low in {loc_low, city_low}:
            continue
        if loc_low and loc_low in cand_low:
            continue
        if re.match(r"^(?:sector|phase|block|stage)\s+\d+", cand_low):
            continue
        return cand
    return ""


def _extract_project_from_url(url: str, locality: str, city: str) -> str:
    u = str(url or "").strip()
    if not u:
        return ""
    m = re.search(r"99acres\.com/[^/]*?-for-(?:sale|rent)-in-([a-z0-9-]+?)(?:-\d+-sqft|-spid-|-npspid-|$)", u, re.IGNORECASE)
    if not m:
        return ""
    slug = m.group(1).lower()
    loc_slug = re.sub(r"[^a-z0-9]+", "-", _normalize_locality(locality, city).lower()).strip("-")
    city_slug = re.sub(r"[^a-z0-9]+", "-", _normalize_city(city).lower()).strip("-")
    for suffix in filter(None, [
        f"-{city_slug}-east", f"-{city_slug}-west", f"-{city_slug}-north", f"-{city_slug}-south",
        f"-bangalore-east", f"-bangalore-south", f"-bangalore-north", f"-bangalore-west",
        f"-{city_slug}", "-bangalore", "-bengaluru",
        f"-{loc_slug}" if loc_slug else "",
    ]):
        if slug.endswith(suffix):
            slug = slug[: -len(suffix)]
    if loc_slug and f"-{loc_slug}" in slug:
        slug = slug.split(f"-{loc_slug}", 1)[0]
    slug = re.sub(r"-sector-\d+.*$", "", slug).strip("-")
    if not slug or slug in {loc_slug, city_slug}:
        return ""
    words = [w.upper() if len(w) <= 3 and w.isalpha() and w not in {"the", "new", "one", "two"} else w.capitalize() for w in slug.split("-") if w]
    cand = " ".join(words).strip()
    return cand if len(cand) >= 3 else ""


def _classify_geocoded_precision(
    top: dict[str, Any],
    *,
    requested_project: str,
    requested_locality: str,
    requested_city: str,
) -> Optional[str]:
    """Classify precision from returned Geoapify evidence; return None if city/locality disagrees."""
    formatted = str(top.get("formatted") or "").lower()
    ret_city = str(top.get("city") or top.get("county") or "").lower()
    ret_suburb = str(top.get("suburb") or top.get("district") or top.get("neighbourhood") or "").lower()
    ret_name = str(top.get("name") or "").lower()
    rtype = str(top.get("result_type") or "").lower()

    c_norm = _normalize_city(requested_city)
    if c_norm:
        c_low = c_norm.lower()
        c_aliases = _CITY_ALIASES.get(c_low, {c_low})
        if not any(a in ret_city or a in formatted for a in c_aliases):
            return None

    l_norm = _normalize_locality(requested_locality, requested_city)
    if l_norm:
        l_low = l_norm.lower()
        loc_matched = l_low in ret_suburb or l_low in ret_name or l_low in formatted
        if not loc_matched:
            core_loc = re.sub(r"^sector\s+\d+\s+", "", l_low).strip()
            if not (core_loc and len(core_loc) >= 4 and (core_loc in ret_suburb or core_loc in ret_name or core_loc in formatted)):
                return None

    if requested_project:
        if rtype not in {"amenity", "building", "premise", "residential"}:
            return "locality" if rtype in _LOCALITY_RESULT_TYPES or rtype == "street" else None
        proj_toks = _tokens(requested_project)
        ret_toks = _tokens(f"{ret_name} {formatted}")
        exact_hits = proj_toks & ret_toks
        if len(proj_toks) >= 2:
            fuzzy_hits = sum(1 for pt in proj_toks if any(_edit_distance_le2_or_transposition(pt, rt) for rt in ret_toks))
            if len(exact_hits) >= 2 or (len(exact_hits) >= 1 and fuzzy_hits >= 2):
                return "project"
            return None
        if len(proj_toks) == 1:
            pt = next(iter(proj_toks))
            if len(pt) >= 4 and pt in ret_toks:
                return "project"
        return None

    # Pure locality fallback: reject unrelated POIs, shops, PGs, buildings, and streets.
    if rtype not in _LOCALITY_RESULT_TYPES:
        return None
    return "locality"


def _build_query_candidates(item: dict[str, Any]) -> tuple[list[tuple[str, str, str]], str, str]:
    """Build ordered fallback queries: (query, expected_precision, project_candidate)."""
    raw_city = str(item.get("city") or "").strip()
    raw_loc = str(item.get("locality") or item.get("sub_locality") or "").strip()
    city = _normalize_city(raw_city)
    locality = _normalize_locality(raw_loc, raw_city)

    queries: list[tuple[str, str, str]] = []
    seen_q: set[str] = set()

    def _add_proj_query(proj_name: str) -> None:
        p = str(proj_name or "").strip()
        if not p:
            return
        parts = [p]
        if locality and locality.lower() != p.lower():
            parts.append(locality)
        if city and city.lower() not in {x.lower() for x in parts}:
            parts.append(city)
        parts.append("India")
        q = ", ".join(parts)
        if q.lower() not in seen_q:
            seen_q.add(q.lower())
            queries.append((q, "project", p))

    struct_proj = str(
        item.get("society")
        or item.get("project_name_normalized")
        or item.get("project_name")
        or ""
    ).strip()
    _add_proj_query(struct_proj)

    if not struct_proj and item.get("title"):
        _add_proj_query(_extract_project_from_title(str(item["title"]), locality, city))

    if not queries and item.get("url"):
        _add_proj_query(_extract_project_from_url(str(item["url"]), locality, city))

    loc_parts: list[str] = []
    if locality:
        loc_parts.append(locality)
    if city and city.lower() not in {x.lower() for x in loc_parts}:
        loc_parts.append(city)
    if loc_parts:
        loc_parts.append("India")
        lq = ", ".join(loc_parts)
        if lq.lower() not in seen_q:
            seen_q.add(lq.lower())
            queries.append((lq, "locality", ""))

    # 5b. Broader locality fallback (e.g. "Sector 1 HSR Layout" -> "HSR Layout")
    broader_loc = _BROADER_LOCALITY_PREFIX_RE.sub("", locality).strip() if locality else ""
    if broader_loc and broader_loc.lower() != locality.lower():
        b_parts = [broader_loc]
        if city and city.lower() != broader_loc.lower():
            b_parts.append(city)
        b_parts.append("India")
        bq = ", ".join(b_parts)
        if bq.lower() not in seen_q:
            seen_q.add(bq.lower())
            queries.append((bq, "locality", ""))

    return queries, locality, city


def _build_query_and_expected_precision(item: dict[str, Any]) -> tuple[Optional[str], str, str, str, str]:
    """Compatibility wrapper returning the highest-priority query candidate."""
    queries, locality, city = _build_query_candidates(item)
    if not queries:
        return None, "unknown", "", "", ""
    q, exp, proj = queries[0]
    return q, exp, proj, locality, city


async def geocode_displayed_properties(
    items: list[dict[str, Any]],
    *,
    api_key: Optional[str] = None,
    max_lookups: int = 8,
    timeout_seconds: float = 4.0,
) -> list[dict[str, Any]]:
    """Populate coordinates for displayed items using bounded cached Geoapify fallback hierarchy."""
    key = (api_key if api_key is not None else getattr(app_config, "GEOAPIFY_API_KEY", "")).strip()
    if not items:
        return items

    lookups = 0
    now = time.monotonic()
    for item in items:
        if not isinstance(item, dict):
            continue
        existing = validate_coordinates(item.get("latitude"), item.get("longitude"))
        is_stale_geocoded = (
            item.get("coordinate_source") == "geoapify_geocoded"
            and item.get("geocoder_version") != _GEOCODER_VERSION
        )
        if existing is not None and not is_stale_geocoded:
            item.setdefault("coordinate_source", "provider")
            item.setdefault("location_precision", "unknown")
            item.setdefault("location_verified", False)
            continue

        queries, req_loc, req_city = _build_query_candidates(item)
        if not queries or not key:
            continue

        geo_data: Optional[dict[str, Any]] = None
        for query, _expected_prec, req_proj in queries:
            cache_k = f"v4:{query.lower()}"
            cached_hit = _GEOCODE_CACHE.get(cache_k)
            if cached_hit is not None and (now - cached_hit[0]) < _CACHE_TTL_SECONDS:
                _GEOCODE_CACHE.move_to_end(cache_k)
                geo_data = cached_hit[1]
            elif lookups < max_lookups:
                lookups += 1
                candidate_data: Optional[dict[str, Any]] = None
                try:
                    async with httpx.AsyncClient(timeout=timeout_seconds) as client:
                        resp = await client.get(
                            "https://api.geoapify.com/v1/geocode/search",
                            params={"text": query, "filter": "countrycode:in", "format": "json", "limit": 3, "apiKey": key},
                        )
                    if resp.status_code == 200:
                        for top in (resp.json().get("results") or []):
                            coords = validate_coordinates(top.get("lat"), top.get("lon"))
                            if coords is None:
                                continue
                            prec = _classify_geocoded_precision(
                                top,
                                requested_project=req_proj,
                                requested_locality=req_loc,
                                requested_city=req_city,
                            )
                            if prec is not None:
                                candidate_data = {
                                    "latitude": coords[0],
                                    "longitude": coords[1],
                                    "formatted_address": top.get("formatted"),
                                    "coordinate_source": "geoapify_geocoded",
                                    "location_precision": prec,
                                    "location_verified": False,
                                    "geocoder_version": _GEOCODER_VERSION,
                                }
                                break
                    _GEOCODE_CACHE[cache_k] = (now, candidate_data)
                    if len(_GEOCODE_CACHE) > _MAX_CACHE_ENTRIES:
                        _GEOCODE_CACHE.popitem(last=False)
                    geo_data = candidate_data
                except Exception as exc:
                    logger.warning("Bounded property geocoding failed for %r: %s", query, exc)
                    _GEOCODE_CACHE[cache_k] = (now, None)
                    geo_data = None
            if geo_data is not None:
                break

        if geo_data is not None:
            item.update(geo_data)
        elif is_stale_geocoded:
            item["latitude"] = None
            item["longitude"] = None
            item["formatted_address"] = None
            item["coordinate_source"] = None
            item["location_precision"] = "unknown"
            item["location_verified"] = False
            item.pop("geocoder_version", None)
    return items
