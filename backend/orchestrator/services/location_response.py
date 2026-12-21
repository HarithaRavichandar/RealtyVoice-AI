# -*- coding: utf-8 -*-
"""Deterministic grounded text, voice, and structured UI formatting for location intelligence."""

from __future__ import annotations

import math
from typing import Any, Optional

from backend.services.location_intelligence.categories import CANONICAL_AMENITY_CATEGORIES
from backend.services.location_intelligence.models import LocationPrecision

_COUNT_WORDS = {
    1: "one",
    2: "two",
    3: "three",
    4: "four",
    5: "five",
    6: "six",
    7: "seven",
    8: "eight",
    9: "nine",
    10: "ten",
}


def format_distance_display(distance_meters: Optional[float]) -> str:
    """Format straight-line distance for visual display (never converts None to 0)."""
    if distance_meters is None or isinstance(distance_meters, bool):
        return "distance unavailable"
    try:
        dist = float(distance_meters)
    except (TypeError, ValueError):
        return "distance unavailable"
    if not math.isfinite(dist) or dist < 0.0:
        return "distance unavailable"
    if dist < 1000.0:
        return f"{round(dist)} m"
    km = dist / 1000.0
    if abs(km - round(km)) < 0.05:
        return f"{round(km)} km"
    return f"{km:.1f} km"


def format_distance_spoken(distance_meters: Optional[float]) -> str:
    """Format straight-line distance in natural Indian English for TTS."""
    if distance_meters is None or isinstance(distance_meters, bool):
        return "with distance unavailable"
    try:
        dist = float(distance_meters)
    except (TypeError, ValueError):
        return "with distance unavailable"
    if not math.isfinite(dist) or dist < 0.0:
        return "with distance unavailable"
    if dist < 1000.0:
        return f"about {round(dist)} metres away"
    km = dist / 1000.0
    if abs(km - round(km)) < 0.05:
        return f"approximately {round(km)} kilometres away"
    return f"approximately {km:.1f} kilometres away"


def _format_radius_label(radius_m: int) -> str:
    if radius_m < 1000:
        return f"{radius_m} m"
    km = radius_m / 1000.0
    if abs(km - round(km)) < 0.05:
        return f"{round(km)} km"
    return f"{km:.1f} km"


def _clean_facility_address(name: str, address: str) -> str:
    clean_name = (name or "").strip()
    clean_addr = (address or "").strip()
    if not clean_addr:
        return ""
    if clean_name and clean_addr.lower().startswith(clean_name.lower()):
        trimmed = clean_addr[len(clean_name) :].lstrip(" ,.-")
        if trimmed:
            return trimmed
    return clean_addr


def _precision_note(precision: str, origin_label: str) -> str:
    if precision == LocationPrecision.LOCALITY.value:
        return (
            f"Straight-line distances from the {origin_label} reference point "
            "(locality-level estimate, not an exact property address)."
        )
    if precision == LocationPrecision.PROJECT.value:
        return f"Straight-line distances from the {origin_label} project reference point."
    if precision == LocationPrecision.STREET.value:
        return f"Straight-line distances from the {origin_label} street reference point."
    return f"Straight-line distances from the {origin_label} reference point."


def _dedupe_and_sort_places(places: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    cleaned: list[dict[str, Any]] = []
    for raw in places:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "").strip()
        if not name:
            continue
        addr = _clean_facility_address(name, str(raw.get("address") or ""))
        key = (name.lower(), addr.lower())
        if key in seen:
            continue
        seen.add(key)
        item = dict(raw)
        item["name"] = name
        item["address"] = addr
        cleaned.append(item)

    cleaned.sort(
        key=lambda p: (
            p.get("distance_meters") is None,
            float(p["distance_meters"]) if p.get("distance_meters") is not None else float("inf"),
        )
    )
    return cleaned[: max(1, limit)]


def _supported_category_names() -> str:
    return ", ".join(spec.display_label.lower() for spec in CANONICAL_AMENITY_CATEGORIES.values())


def _render_error_or_clarification(result: dict[str, Any]) -> dict[str, str]:
    err = str(result.get("error") or "")
    msg = str(result.get("message") or "").strip()

    if err == "ambiguous_location":
        candidates = [c for c in (result.get("candidates") or []) if isinstance(c, dict)]
        lines = ["I found multiple possible matches for that location. Which one did you mean?"]
        for idx, cand in enumerate(candidates[:4], start=1):
            label = cand.get("formatted_address") or cand.get("name") or cand.get("locality") or "Option"
            lines.append(f"{idx}. {label}")
        lines.append("Please share a phase, sector, landmark, or cross-street to narrow it down.")
        text = "\n".join(lines)
        spoken = "I found multiple matching locations. Could you share the phase, landmark, or cross-street?"
        return {"text": text, "spoken_text": spoken}

    if err == "unresolved_location":
        friendly = (
            "Could you share a nearby landmark or a more specific locality so I can find accurate results?"
        )
        return {"text": friendly, "spoken_text": friendly}

    if err == "project_downgrade_requires_confirmation":
        text = (
            msg
            or "I could not verify that exact project's coordinates, though I can check the surrounding locality instead. Would you like me to search nearby amenities at the locality level?"
        )
        return {"text": text, "spoken_text": text}

    if err == "pending_clarification":
        text = (
            msg
            or "I still need a clearer locality, landmark, or project name for your previous location request before checking nearby amenities."
        )
        return {"text": text, "spoken_text": text}

    if err == "unsupported_category":
        cats = _supported_category_names()
        text = f"{msg} Supported categories include: {cats}."
        spoken = "That amenity category is not supported right now. You can ask for hospitals, schools, metro stations, parks, supermarkets, pharmacies, or banks."
        return {"text": text, "spoken_text": spoken}

    if err in {"disabled", "missing_api_key"}:
        text = msg or "Nearby location intelligence is currently disabled or unavailable."
        return {"text": text, "spoken_text": text}

    if err == "budget_exceeded":
        text = "I've reached the location lookup limit for this chat. You can still explore and compare properties."
        return {"text": text, "spoken_text": text}

    if err == "insufficient_evidence":
        fallback_loc = str(result.get("fallback_locality") or "").strip()
        if fallback_loc:
            cats = [str(c).replace("_", " ") for c in (result.get("requested_categories") or []) if str(c).strip()]
            cat_phrase = ", ".join(cats) if cats else "nearby amenities"
            text = (
                f"I couldn't verify the exact location of this property. "
                f"Would you like me to show {cat_phrase} around {fallback_loc} instead?"
            )
        else:
            text = (
                "I couldn't verify this property's exact location. "
                "Would you like nearby results for the surrounding locality instead?"
            )
        return {"text": text, "spoken_text": text}

    if err == "ambiguous_reference":
        candidates = [str(c) for c in (result.get("candidates") or []) if str(c).strip()]
        if candidates:
            text = (msg or "Which property would you like me to check?") + "\n" + "\n".join(candidates)
        else:
            text = msg or "Which property would you like me to check nearby amenities for?"
        spoken = msg or "Which property would you like me to check nearby amenities for? You can say the first or second property."
        return {"text": text, "spoken_text": spoken}

    fallback = msg or "Could you share a nearby landmark or a more specific locality so I can find accurate results?"
    return {"text": fallback, "spoken_text": fallback}


def build_structured_nearby_payload(
    result: dict[str, Any],
    *,
    max_display_per_category: int = 5,
) -> Optional[dict[str, Any]]:
    """Build a compact structured payload for frontend nearby-amenity card rendering."""
    if not isinstance(result, dict) or result.get("error"):
        return None
    categories_data = result.get("amenities")
    if not isinstance(categories_data, dict) or not categories_data:
        return None

    origin = result.get("origin") if isinstance(result.get("origin"), dict) else {}
    origin_label = str(
        origin.get("name")
        or origin.get("formatted_address")
        or result.get("location")
        or "the selected location"
    ).strip()
    precision = str(result.get("origin_precision") or origin.get("precision") or "unknown").lower()
    radius_m = int(result.get("radius_meters") or result.get("radius") or 3000)
    radius_label = _format_radius_label(radius_m)
    provider = str(result.get("provider") or "geoapify").lower()
    limit = max(1, min(int(result.get("limit") or max_display_per_category), 10))

    groups: list[dict[str, Any]] = []
    for cat_key, cat_payload in categories_data.items():
        if isinstance(cat_payload, dict) and cat_payload.get("error"):
            groups.append({
                "category": cat_key,
                "display_label": cat_payload.get("display_label") or cat_key.replace("_", " ").title(),
                "error": cat_payload.get("message") or "Lookup failed.",
                "items": [],
            })
            continue

        raw_places = (
            cat_payload.get("places")
            if isinstance(cat_payload, dict)
            else (cat_payload if isinstance(cat_payload, list) else [])
        )
        display_label = (
            cat_payload.get("display_label")
            if isinstance(cat_payload, dict) and cat_payload.get("display_label")
            else cat_key.replace("_", " ").title()
        )
        places = _dedupe_and_sort_places(list(raw_places or []), limit=limit)
        groups.append({
            "category": cat_key,
            "display_label": display_label,
            "items": [
                {
                    "name": p["name"],
                    "distance": format_distance_display(p.get("distance_meters")),
                    "address": p.get("address") or "",
                }
                for p in places
            ],
        })

    if not groups:
        return None

    if len(groups) == 1:
        title = f"{groups[0]['display_label']} near {origin_label}"
    else:
        title = f"Nearby amenities around {origin_label}"

    attribution = (
        "Location data: Geoapify & OpenStreetMap contributors."
        if provider == "geoapify"
        else ("Location data: Mappls." if provider == "mappls" else "")
    )
    return {
        "title": title,
        "origin_label": origin_label,
        "origin_precision": precision,
        "radius_label": f"Within {radius_label}",
        "disclaimer": _precision_note(precision, origin_label),
        "attribution": attribution,
        "groups": groups,
    }


def _build_natural_spoken_summary(
    *,
    origin_label: str,
    precision: str,
    radius_label: str,
    groups: list[dict[str, Any]],
    raw_places_by_cat: dict[str, list[dict[str, Any]]],
) -> str:
    non_empty = [(g, raw_places_by_cat.get(g["category"], [])) for g in groups if raw_places_by_cat.get(g["category"])]
    if not non_empty:
        return f"I could not find matching nearby places around {origin_label} within {radius_label}."

    if len(non_empty) == 1:
        grp, places = non_empty[0]
        count = len(places)
        count_word = _COUNT_WORDS.get(count, str(count))
        cat_label = str(grp["display_label"]).lower()
        if count == 1 and cat_label.endswith("s"):
            cat_label = cat_label[:-1]
        area_phrase = f"around {origin_label}"
        lead = f"I found {count_word} {cat_label} {area_phrase}."
        if precision == LocationPrecision.LOCALITY.value:
            lead = f"I found {count_word} {cat_label} around the {origin_label} area."

        sentences = [lead]
        first = places[0]
        sentences.append(
            f"The closest is {first['name']}, {format_distance_spoken(first.get('distance_meters'))}."
        )
        if count >= 3:
            second, third = places[1], places[2]
            sentences.append(
                f"{second['name']} is {format_distance_spoken(second.get('distance_meters'))}, "
                f"and {third['name']} is {format_distance_spoken(third.get('distance_meters')).replace('about ', 'around ')}."
            )
        elif count == 2:
            second = places[1]
            sentences.append(
                f"{second['name']} is {format_distance_spoken(second.get('distance_meters'))}."
            )
        return " ".join(sentences)

    parts: list[str] = []
    for grp, places in non_empty[:3]:
        top = places[0]
        parts.append(f"{grp['display_label']}: {top['name']} ({format_distance_spoken(top.get('distance_meters'))})")
    return f"Around {origin_label}, the closest places are " + "; ".join(parts) + "."


def render_nearby_amenities_response(
    result: dict[str, Any],
    *,
    max_display_per_category: int = 5,
    max_spoken_items: int = 3,
) -> dict[str, str]:
    """Render deterministic grounded text and spoken summary from nearby_amenities tool output."""
    if not isinstance(result, dict):
        msg = "Could you share a nearby landmark or a more specific locality so I can find accurate results?"
        return {"text": msg, "spoken_text": msg}

    if result.get("error"):
        return _render_error_or_clarification(result)

    origin = result.get("origin") if isinstance(result.get("origin"), dict) else {}
    origin_label = str(
        origin.get("name")
        or origin.get("formatted_address")
        or result.get("location")
        or "the selected location"
    ).strip()
    precision = str(result.get("origin_precision") or origin.get("precision") or "unknown").lower()
    radius_m = int(result.get("radius_meters") or result.get("radius") or 3000)
    radius_label = _format_radius_label(radius_m)
    provider = str(result.get("provider") or "geoapify").lower()

    categories_data = result.get("amenities")
    if not isinstance(categories_data, dict):
        categories_data = {}

    limit = max(1, min(int(result.get("limit") or max_display_per_category), 10))
    lines: list[str] = []
    groups_meta: list[dict[str, Any]] = []
    raw_places_by_cat: dict[str, list[dict[str, Any]]] = {}

    lines.append(f"Nearby amenities around {origin_label} (within {radius_label}):")

    for cat_key, cat_payload in categories_data.items():
        if isinstance(cat_payload, dict) and cat_payload.get("error"):
            label = cat_payload.get("display_label") or cat_key.replace("_", " ").title()
            lines.append(f"\n**{label}**: {cat_payload.get('message') or 'Lookup failed.'}")
            continue

        raw_places = (
            cat_payload.get("places")
            if isinstance(cat_payload, dict)
            else (cat_payload if isinstance(cat_payload, list) else [])
        )
        display_label = (
            cat_payload.get("display_label")
            if isinstance(cat_payload, dict) and cat_payload.get("display_label")
            else cat_key.replace("_", " ").title()
        )
        places = _dedupe_and_sort_places(list(raw_places or []), limit=limit)
        groups_meta.append({"category": cat_key, "display_label": display_label})
        raw_places_by_cat[cat_key] = places

        if not places:
            lines.append(f"\n**{display_label}**: No matching {display_label.lower()} found within {radius_label}.")
            continue

        lines.append(f"\n**{display_label}**:")
        for idx, place in enumerate(places, start=1):
            name = place["name"]
            dist_disp = format_distance_display(place.get("distance_meters"))
            addr = place.get("address") or ""
            if addr:
                lines.append(f"{idx}. {name} — {dist_disp} ({addr})")
            else:
                lines.append(f"{idx}. {name} — {dist_disp}")

    lines.append("")
    lines.append(_precision_note(precision, origin_label))
    if provider == "geoapify":
        lines.append("Location data: Geoapify & OpenStreetMap contributors.")
    elif provider == "mappls":
        lines.append("Location data: Mappls.")

    spoken_text = _build_natural_spoken_summary(
        origin_label=origin_label,
        precision=precision,
        radius_label=radius_label,
        groups=groups_meta,
        raw_places_by_cat=raw_places_by_cat,
    )

    return {
        "text": "\n".join(lines),
        "spoken_text": spoken_text,
    }
