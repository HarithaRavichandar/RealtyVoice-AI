"""Turn-scoped multi-property outcome aggregation and deterministic comparison rendering."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Any, Callable, Optional

from backend.orchestrator.schemas import CustomerRequirements
from backend.services.currency import (
    format_budget_range,
    format_budget_range_spoken,
    format_inr,
    format_inr_spoken,
    parse_inr_amount,
)
from backend.services.location_normalizer import resolve_locations
from backend.services.property_search import _PROPERTY_TYPE_ALIASES


@dataclass(frozen=True)
class PropertyOutcome:
    """Normalized outcome for one requested property_id in the current turn."""

    property_id: Optional[int]
    status: str  # "found" | "not_found" | "error"
    prop: Optional[dict[str, Any]] = None
    error_code: Optional[str] = None


def collect_turn_property_outcomes(
    tool_results: list[dict[str, Any]],
) -> list[PropertyOutcome]:
    """Aggregate current-turn get_property_details outcomes in first-seen order.

    Conflicting outcomes for the same property_id prefer ``"found"`` over
    ``"not_found"`` or ``"error"``, while deduplicating repeated lookups.
    """
    ordered_keys: list[Any] = []
    by_key: dict[Any, PropertyOutcome] = {}

    for tr in tool_results:
        if tr.get("tool_name") != "get_property_details":
            continue
        res = tr.get("result")
        if not isinstance(res, dict):
            continue
        args = tr.get("arguments") if isinstance(tr.get("arguments"), dict) else {}
        prop = res.get("property") if isinstance(res.get("property"), dict) else None
        raw_pid = (
            (prop.get("property_id") if prop else None)
            or res.get("property_id")
            or args.get("property_id")
        )
        pid = int(raw_pid) if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) else None
        key = pid if pid is not None else f"anon-{len(ordered_keys)}"

        err = res.get("error")
        if not err and prop is not None:
            outcome = PropertyOutcome(property_id=pid, status="found", prop=prop)
        elif err == "not_found":
            outcome = PropertyOutcome(property_id=pid, status="not_found", error_code="not_found")
        else:
            outcome = PropertyOutcome(
                property_id=pid,
                status="error",
                error_code=str(err) if err else "unknown_error",
            )

        if key not in by_key:
            ordered_keys.append(key)
            by_key[key] = outcome
        elif by_key[key].status != "found" and outcome.status == "found":
            by_key[key] = outcome

    return [by_key[k] for k in ordered_keys]


def _extract_price_info(prop: dict[str, Any]) -> dict[str, Any]:
    listing = parse_inr_amount(prop.get("listing_price"))
    pmin = parse_inr_amount(prop.get("price_min"))
    pmax = parse_inr_amount(prop.get("price_max"))
    if listing is not None:
        return {"kind": "exact", "exact": listing, "min": listing, "max": listing, "disp": format_inr(listing), "spk": format_inr_spoken(listing)}
    if pmin is not None and pmax is not None and pmin <= pmax:
        return {
            "kind": "range",
            "exact": None,
            "min": pmin,
            "max": pmax,
            "disp": format_budget_range(pmin, pmax) or "Not recorded",
            "spk": format_budget_range_spoken(pmin, pmax) or "",
        }
    if pmin is not None and pmax is None:
        return {"kind": "partial_range", "exact": None, "min": pmin, "max": None, "disp": f"above {format_inr(pmin)}", "spk": f"above {format_inr_spoken(pmin)}"}
    if pmax is not None and pmin is None:
        return {"kind": "partial_range", "exact": None, "min": None, "max": pmax, "disp": f"up to {format_inr(pmax)}", "spk": f"up to {format_inr_spoken(pmax)}"}
    return {"kind": "missing", "exact": None, "min": None, "max": None, "disp": "Not recorded", "spk": "price not recorded"}


def _format_pct(numerator: Decimal, denominator: Decimal) -> str:
    pct = ((numerator / denominator) * Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text = format(pct, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _compare_prices(found: list[PropertyOutcome]) -> tuple[str, str]:
    """Return (display_price_comparison, spoken_price_comparison)."""
    infos = [(o.property_id, _extract_price_info(o.prop or {})) for o in found]
    exact_items = [(pid, info) for pid, info in infos if info["kind"] == "exact"]
    missing_pids = [pid for pid, info in infos if info["kind"] == "missing"]
    range_items = [(pid, info) for pid, info in infos if info["kind"] in ("range", "partial_range")]

    if len(infos) == 2 and len(exact_items) == 2:
        (pid_a, info_a), (pid_b, info_b) = exact_items
        pa, pb = info_a["exact"], info_b["exact"]
        if pa == pb:
            disp = f"Price comparison: Both Property {pid_a} and Property {pid_b} have the same recorded price ({info_a['disp']}; ₹0 difference)."
            spk = f"Both property {pid_a} and property {pid_b} have the same recorded price of {info_a['spk']}."
            return disp, spk
        low_pid, low_info, high_pid, high_info = (
            (pid_a, info_a, pid_b, info_b) if pa < pb else (pid_b, info_b, pid_a, info_a)
        )
        diff = high_info["exact"] - low_info["exact"]
        pct_str = _format_pct(diff, low_info["exact"])
        diff_disp = format_inr(diff)
        diff_spk = format_inr_spoken(diff)
        disp = (
            f"Price comparison: Property {low_pid} ({low_info['disp']}) has the lower recorded price. "
            f"Absolute difference: {diff_disp} (Property {high_pid} is {pct_str}% higher relative to Property {low_pid})."
        )
        spk = (
            f"Property {low_pid} has the lower recorded price at {low_info['spk']} compared to "
            f"property {high_pid} at {high_info['spk']}, a difference of {diff_spk} ({pct_str} percent)."
        )
        return disp, spk

    if len(infos) == 2 and len(range_items) == 2 and all(i["kind"] == "range" for _, i in range_items):
        (pid_a, ia), (pid_b, ib) = range_items
        if ia["max"] < ib["min"]:
            disp = f"Price comparison: Property {pid_a}'s recorded range ({ia['disp']}) is strictly below Property {pid_b}'s range ({ib['disp']})."
            spk = f"Property {pid_a}'s recorded range of {ia['spk']} is below property {pid_b}'s range of {ib['spk']}."
            return disp, spk
        if ib["max"] < ia["min"]:
            disp = f"Price comparison: Property {pid_b}'s recorded range ({ib['disp']}) is strictly below Property {pid_a}'s range ({ia['disp']})."
            spk = f"Property {pid_b}'s recorded range of {ib['spk']} is below property {pid_a}'s range of {ib['spk']}."
            return disp, spk
        disp = f"Price comparison: Recorded price ranges overlap ({pid_a}: {ia['disp']}; {pid_b}: {ib['disp']}), so an exact price ordering cannot be established."
        spk = f"The recorded price ranges for properties {pid_a} and {pid_b} overlap, so an exact price comparison cannot be established."
        return disp, spk

    if len(exact_items) >= 2 and not range_items:
        low_pid, low_info = min(exact_items, key=lambda x: x[1]["exact"])
        high_pid, high_info = max(exact_items, key=lambda x: x[1]["exact"])
        if low_info["exact"] == high_info["exact"]:
            disp = f"Price comparison: Comparable properties share the same recorded price ({low_info['disp']})."
            spk = f"The comparable properties share the same recorded price of {low_info['spk']}."
        else:
            diff = high_info["exact"] - low_info["exact"]
            disp = (
                f"Price comparison (among comparable exact prices): lowest is Property {low_pid} ({low_info['disp']}); "
                f"highest is Property {high_pid} ({high_info['disp']}), a spread of {format_inr(diff)}."
            )
            spk = (
                f"Among properties with exact recorded prices, property {low_pid} is lowest at {low_info['spk']} "
                f"and property {high_pid} is highest at {high_info['spk']}, a difference of {format_inr_spoken(diff)}."
            )
        if missing_pids:
            miss_str = ", ".join(str(p) for p in missing_pids)
            disp += f" Price is missing for Property {miss_str} and could not be compared."
            spk += f" Price is not recorded for property {miss_str}."
        return disp, spk

    notes = []
    if range_items and exact_items:
        notes.append("exact listing prices cannot be directly compared against price ranges without inventing midpoints")
    if missing_pids:
        notes.append(f"recorded price is missing for Property {', '.join(str(p) for p in missing_pids)}")
    if not notes:
        notes.append("complete comparable price data is unavailable")
    reason = "; ".join(notes)
    return (
        f"Price comparison: Exact price comparison cannot be established ({reason}).",
        f"An exact price comparison cannot be established because {reason}.",
    )


def _norm_type_matches(prop_type: Optional[str], saved_type: str) -> bool:
    if not prop_type:
        return False
    p_norm = prop_type.strip().lower()
    s_norm = saved_type.strip().lower()
    if p_norm == s_norm:
        return True
    aliases = _PROPERTY_TYPE_ALIASES.get(s_norm)
    return bool(aliases and p_norm in aliases)


def _norm_cfg(val: Optional[str]) -> str:
    return " ".join((val or "").replace("-", " ").lower().split())


def _evaluate_compatibility(
    prop: dict[str, Any],
    reqs: CustomerRequirements,
) -> tuple[str, list[str]]:
    """Evaluate recorded compatibility without mutating requirements or scoring leads."""
    has_any = any(
        getattr(reqs, f) is not None
        for f in ("location", "property_type", "configuration", "budget_min", "budget_max", "possession_before", "availability")
    )
    if not has_any:
        return "no_saved_requirements", ["No saved requirements recorded."]

    matched: list[str] = []
    mismatched: list[str] = []
    unknown: list[str] = []

    if reqs.location:
        prop_loc = prop.get("location")
        if not prop_loc:
            unknown.append("location unknown")
        elif resolve_locations(reqs.location, [str(prop_loc)]):
            matched.append("location")
        else:
            mismatched.append(f"location ({prop_loc} vs {reqs.location})")

    if reqs.property_type:
        ptype = prop.get("property_type")
        if not ptype:
            unknown.append("property type unknown")
        elif _norm_type_matches(str(ptype), reqs.property_type):
            matched.append("property type")
        else:
            mismatched.append(f"property type ({ptype} vs {reqs.property_type})")

    if reqs.configuration:
        cfg = prop.get("configuration")
        if not cfg:
            unknown.append("configuration unknown")
        elif _norm_cfg(str(cfg)) == _norm_cfg(reqs.configuration):
            matched.append("configuration")
        else:
            mismatched.append(f"configuration ({cfg} vs {reqs.configuration})")

    if reqs.budget_min is not None or reqs.budget_max is not None:
        pinfo = _extract_price_info(prop)
        if pinfo["exact"] is not None:
            price = pinfo["exact"]
            min_ok = reqs.budget_min is None or price >= reqs.budget_min
            max_ok = reqs.budget_max is None or price <= reqs.budget_max
            if min_ok and max_ok:
                matched.append("budget")
            else:
                mismatched.append(f"budget ({pinfo['disp']})")
        else:
            unknown.append("budget unconfirmed")

    if reqs.possession_before is not None:
        if not prop.get("possession_date"):
            unknown.append("possession date not recorded")
    if reqs.availability is not None:
        if not prop.get("availability_status"):
            unknown.append("availability not verified")

    notes = []
    if matched:
        notes.append(f"matches {', '.join(matched)}")
    if mismatched:
        notes.append(f"does not match {', '.join(mismatched)}")
    if unknown:
        notes.append(f"cannot determine {', '.join(unknown)}")
    status = "mismatch" if mismatched else ("partial" if unknown else "match")
    return status, notes


def _format_table_cell(value: Any, *, fallback: str = "Not recorded") -> str:
    """Format a structured value safely for a single-line Markdown table cell."""
    if value is None:
        return fallback
    text = str(value)
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
    text = re.sub(r"\s*\|\s*", " / ", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[`*_~<>]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or fallback


def render_property_comparison(
    outcomes: list[PropertyOutcome],
    *,
    reqs: CustomerRequirements,
    classify_source_type: Callable[[dict[str, Any]], str],
    classify_aggregate_provenance: Callable[[list[dict[str, Any]]], str],
    provenance_disclaimer: Callable[[str], str],
    sanitize_description: Callable[..., Optional[str]],
    descriptive_label: Callable[[dict[str, Any]], str],
    is_explicit_comparison: bool,
) -> tuple[str, str]:
    """Render grounded Markdown display and voice-friendly spoken comparison."""
    found = [o for o in outcomes if o.status == "found" and o.prop is not None]
    not_found = [o for o in outcomes if o.status == "not_found"]
    errors = [o for o in outcomes if o.status == "error"]

    if not found and not_found:
        missing_ids = ", ".join(str(o.property_id) for o in not_found if o.property_id is not None)
        display = (
            f"None of the requested properties could be found in the demonstration dataset "
            f"(confirmed not found: Property {missing_ids}). Please verify the property IDs or run a new search."
        )
        spoken = (
            f"None of the requested properties were found in the demonstration dataset, "
            f"including property {missing_ids}. Please check the property IDs or start a new search."
        )
        return display, spoken

    if not found and errors:
        display = "Unable to retrieve the requested properties right now due to a tool error."
        return display, display

    props = [o.prop for o in found if o.prop is not None]
    agg_prov = classify_aggregate_provenance(props)
    disclaimer = provenance_disclaimer(agg_prov)

    # Single retrieved property in a comparison turn -> incomplete comparison
    if len(found) == 1:
        only = found[0]
        p = only.prop or {}
        pinfo = _extract_price_info(p)
        prov = classify_source_type(p)
        compat_status, compat_notes = _evaluate_compatibility(p, reqs)
        lines = [
            "**Incomplete Property Comparison**",
            f"- Retrieved Property {only.property_id} ({descriptive_label(p)}): {pinfo['disp']} | Location: {p.get('location') or 'Not recorded'} | Config/Type: {p.get('configuration') or '-'} {p.get('property_type') or '-'}",
        ]
        if not_found:
            miss_ids = ", ".join(str(o.property_id) for o in not_found if o.property_id is not None)
            lines.append(f"- Confirmed missing: Property {miss_ids} was not found in the demonstration dataset.")
            reason_disp = f"A complete comparison cannot be performed because Property {miss_ids} does not exist in the dataset."
            reason_spk = f"Property {miss_ids} was not found in the dataset, so a complete comparison cannot be performed."
        else:
            reason_disp = "Only one property lookup was executed in this turn, so a complete comparison cannot be performed."
            reason_spk = "Only one property was retrieved in this turn, so a complete comparison cannot be performed."
        lines.append(f"- Comparison status: {reason_disp}")
        if compat_status != "no_saved_requirements":
            lines.append(f"- Saved requirements compatibility (Property {only.property_id}): {'; '.join(compat_notes)}.")
        desc = sanitize_description(p.get("description"), max_chars=420)
        if desc:
            lines.append(f"- Attributed description ({prov}, unverified): {desc}")
        display = "\n".join(lines) + f"\n\n{disclaimer}"
        spoken = (
            f"For property {only.property_id}, the recorded price is {pinfo['spk']}. "
            f"{reason_spk} Current prices and availability have not been verified."
        )
        return display, spoken

    # Two or more retrieved properties
    lines: list[str] = ["**Property Comparison (Demonstration Dataset)**", ""]
    lines.append("| Property ID | Recorded Price | Location | Config & Type | Structured Project Name | Availability |")
    lines.append("| --- | --- | --- | --- | --- | --- |")
    spec_lines: list[str] = []
    for o in found:
        p = o.prop or {}
        pinfo = _extract_price_info(p)
        cfg_type_raw = " ".join(x for x in (p.get("configuration"), p.get("property_type")) if x)
        price_cell = _format_table_cell(pinfo["disp"], fallback="Not recorded")
        loc_parts = [str(x).strip() for x in (p.get("sub_locality"), p.get("locality"), p.get("location")) if x and str(x).strip()]
        loc_cell = _format_table_cell(", ".join(dict.fromkeys(loc_parts)) or None, fallback="Not recorded")
        cfg_cell = _format_table_cell(cfg_type_raw or None, fallback="Not recorded")
        proj_cell = _format_table_cell(p.get("project_name_normalized") or p.get("project_name"), fallback="Not recorded")
        avail_cell = _format_table_cell(p.get("availability_status"), fallback="Unverified")
        lines.append(f"| {o.property_id} | {price_cell} | {loc_cell} | {cfg_cell} | {proj_cell} | {avail_cell} |")

        specs: list[str] = []
        if p.get("furnishing"):
            specs.append(f"Furnishing: {str(p['furnishing']).replace('_', '-').title()}")
        if p.get("bathrooms") is not None:
            specs.append(f"Bathrooms: {p['bathrooms']}")
        if p.get("balconies") is not None:
            specs.append(f"Balconies: {p['balconies']}")
        if p.get("carpet_area_sqft") is not None:
            specs.append(f"Carpet Area: {p['carpet_area_sqft']} sq ft")
        elif p.get("super_area_sqft") is not None:
            specs.append(f"Super Area: {p['super_area_sqft']} sq ft")
        if p.get("floor_number") is not None:
            fl = f"Floor {p['floor_number']} of {p['total_floors']}" if p.get("total_floors") is not None else f"Floor {p['floor_number']}"
            specs.append(fl)
        if p.get("facing"):
            specs.append(f"Facing: {str(p['facing']).replace('_', '-').title()}")
        if p.get("price_conflict_status") and p.get("price_conflict_status") != "NONE":
            specs.append(f"Price notice: {str(p['price_conflict_status']).replace('_', ' ')}")
        if specs:
            spec_lines.append(f"- Property {o.property_id} specifications: {'; '.join(specs)}.")

    price_disp, price_spk = _compare_prices(found)
    lines.append("")
    lines.append(f"- {price_disp}")
    lines.extend(spec_lines)
    lines.append("- Structured amenities and possession dates: Not recorded where omitted above.")

    # Attributed description highlights
    for o in found:
        p = o.prop or {}
        prov = classify_source_type(p)
        desc = sanitize_description(p.get("description"), max_chars=420)
        if desc:
            lbl = "Historical description (unverified)" if prov == "historical" else f"{prov.title()} description (unverified)"
            lines.append(f"- Property {o.property_id} {lbl}: {desc}")

    # Saved-requirements compatibility
    has_reqs = any(
        getattr(reqs, f) is not None
        for f in ("location", "property_type", "configuration", "budget_min", "budget_max", "possession_before", "availability")
    )
    compat_spoken_parts: list[str] = []
    if has_reqs:
        compat_lines = []
        for o in found:
            _, cnotes = _evaluate_compatibility(o.prop or {}, reqs)
            compat_lines.append(f"Property {o.property_id}: {'; '.join(cnotes)}")
            compat_spoken_parts.append(f"property {o.property_id} {'; '.join(cnotes)}")
        lines.append(f"- Saved requirements compatibility: {' | '.join(compat_lines)}.")

    if not_found:
        miss_ids = ", ".join(str(o.property_id) for o in not_found if o.property_id is not None)
        lines.append(f"- Missing property notice: Property {miss_ids} was not found in the demonstration dataset.")
    if errors:
        err_ids = ", ".join(str(o.property_id) for o in errors if o.property_id is not None)
        lines.append(f"- Retrieval error notice: Property {err_ids} encountered a lookup error.")

    display = "\n".join(lines) + f"\n\n{disclaimer}"

    # Build concise voice-friendly spoken summary (no Markdown)
    price_clauses = [
        f"property {o.property_id} at {_extract_price_info(o.prop or {})['spk']}"
        for o in found
    ]
    spoken_parts = [f"Comparing {', '.join(price_clauses)}.", price_spk]
    if compat_spoken_parts:
        spoken_parts.append(f"Against your saved requirements: {', '.join(compat_spoken_parts)}.")
    if not_found:
        miss_ids = ", ".join(str(o.property_id) for o in not_found if o.property_id is not None)
        spoken_parts.append(f"Note that property {miss_ids} was not found in the dataset.")
    spoken_parts.append("These are demonstration records, and current prices and availability have not been verified.")
    spoken = " ".join(spoken_parts)
    return display, spoken
