# -*- coding: utf-8 -*-
"""Canonical persisted live pagination state, intent routing, and cache-first continuation."""

from __future__ import annotations

from decimal import Decimal
import hashlib
import json
import re
from typing import Any, Dict, Iterable, Optional

from sqlalchemy.orm import Session

from backend.models import Message as MessageModel
from backend.services.inventory.search_mode import customer_asked_for_demo, is_more_results_request

_WITHOUT_CHANGING_RE = re.compile(
    r"\bwithout\s+chang(?:ing|e)\s+(?:my\s+|the\s+)?(?:preferences?|requirements?|saved)\b",
    re.IGNORECASE,
)

_LIVE_PAGINATION_DISQUALIFIERS = re.compile(
    r"\b(?:\d+\s*-?\s*bhk|bedrooms?|instead|change|switch|rather|cheaper|bigger|smaller|"
    r"expensive|costlier|budget|lakhs?|lacs?|crores?|cr|under|below|above|over|upto|up\s+to|"
    r"villa|plot|house|studio|penthouse|rent(?:al)?|lease|"
    r"compare|comparison|cheapest|most\s+expensive|"
    r"first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|"
    r"tell\s+me\s+more\s+about|details?\s+(?:of|for|about)|"
    r"in\s+[A-Za-z]{3,}|near\s+[A-Za-z]{3,})\b",
    re.IGNORECASE,
)


def is_unambiguous_live_pagination_request(text: str) -> bool:
    """True only for clear continuation requests without new filters, IDs, or comparisons."""
    if not text or not is_more_results_request(text):
        return False
    if customer_asked_for_demo(text):
        return False
    cleaned = _WITHOUT_CHANGING_RE.sub("", text)
    return not _LIVE_PAGINATION_DISQUALIFIERS.search(cleaned)


def normalize_live_criteria(criteria: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize effective live search criteria excluding transient page number."""
    keys = (
        "location",
        "property_type",
        "configuration",
        "min_budget",
        "max_budget",
        "possession_before",
    )
    out: Dict[str, Any] = {}
    for k in keys:
        val = criteria.get(k)
        if val is not None and val != "":
            if isinstance(val, Decimal):
                val = int(val) if val == val.to_integral_value() else str(val)
            elif hasattr(val, "isoformat"):
                val = val.isoformat()
            out[k] = val
    return out


def compute_search_fingerprint(criteria: Dict[str, Any], *, exploratory: bool) -> str:
    norm = normalize_live_criteria(criteria)
    payload = json.dumps({"criteria": norm, "exploratory": bool(exploratory)}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def extract_identities_from_result(result: Dict[str, Any]) -> list[list[str]]:
    """Extract complete (source, kind, external_id) identities from a live tool_result."""
    identities: list[list[str]] = []
    seen: set[tuple[str, str, str]] = set()
    ev_list = result.get("_evidence")
    items = result.get("items") or []
    if isinstance(ev_list, list) and ev_list:
        for ev in ev_list:
            if not isinstance(ev, dict):
                continue
            ident = (
                str(ev.get("source") or ""),
                str(ev.get("kind") or "property"),
                str(ev.get("external_id") or ""),
            )
            if ident[2] and ident not in seen:
                seen.add(ident)
                identities.append(list(ident))
    else:
        for it in items:
            if not isinstance(it, dict):
                continue
            ident = (
                str(it.get("source") or ""),
                str(it.get("kind") or "property"),
                str(it.get("listing_id") or it.get("external_id") or ""),
            )
            if ident[2] and ident not in seen:
                seen.add(ident)
                identities.append(list(ident))
    return identities


def extract_duplicate_group_identities(result: Dict[str, Any], displayed_set: set[tuple[str, str, str]]) -> list[list[str]]:
    """Return identities of duplicate-group siblings whose primary listing was displayed."""
    extra: list[list[str]] = []
    seen = set(displayed_set)
    for grp in result.get("also_listed_on") or []:
        if not isinstance(grp, dict):
            continue
        prim = grp.get("primary_identity")
        if not (isinstance(prim, (list, tuple)) and len(prim) == 3 and tuple(prim) in displayed_set):
            continue
        for other in grp.get("others") or []:
            if not isinstance(other, dict):
                continue
            oid = other.get("identity")
            if isinstance(oid, (list, tuple)) and len(oid) == 3:
                t = (str(oid[0]), str(oid[1]), str(oid[2]))
                if t not in seen:
                    seen.add(t)
                    extra.append(list(t))
    return extra


def build_provider_state(
    result: Dict[str, Any],
    *,
    requested_page: int,
    prior_state: Optional[Dict[str, Any]] = None,
    cache_served_only: bool = False,
) -> Dict[str, Dict[str, Any]]:
    """Build or update per-provider pagination state without advancing failed/skipped providers."""
    state: Dict[str, Dict[str, Any]] = {
        k: dict(v) for k, v in (prior_state or {}).items() if isinstance(v, dict)
    }
    providers = result.get("providers")
    if isinstance(providers, list) and providers:
        for entry in providers:
            if not isinstance(entry, dict):
                continue
            key = entry.get("provider")
            if not isinstance(key, str) or not key:
                continue
            prev = state.get(key, {})
            status = str(entry.get("status") or "failed")
            if cache_served_only:
                prev_copy = dict(prev)
                prev_copy["status"] = "cache_served"
                state[key] = prev_copy
                continue
            more = entry.get("more_pages_available")
            if status in ("ok", "no_results"):
                last_page = int(entry.get("page") or requested_page)
                # Unknown pagination state (more_pages_available=False with upstream_total=None) is NOT known exhaustion.
                exhausted = (more is False) and (entry.get("upstream_total") is not None)
                next_page = (last_page + 1) if (more is True and last_page < 2) else None
                state[key] = {
                    "last_page": last_page,
                    "next_page": next_page,
                    "more_pages_available": more,
                    "exhausted": exhausted,
                    "status": status,
                }
            elif status == "no_more_pages":
                state[key] = {
                    "last_page": prev.get("last_page", 1),
                    "next_page": None,
                    "more_pages_available": False,
                    "exhausted": True,
                    "status": "no_more_pages",
                }
            else:
                # Failed or budget-skipped: do NOT advance last_page and do NOT mark exhausted.
                state[key] = {
                    "last_page": prev.get("last_page"),
                    "next_page": prev.get("next_page", requested_page if prev.get("last_page") else 1),
                    "more_pages_available": prev.get("more_pages_available"),
                    "exhausted": False,
                    "status": status,
                }
        return state

    # Single-provider fallback
    key = str(result.get("source") or "99acres")
    prev = state.get(key, {})
    if cache_served_only:
        prev_copy = dict(prev)
        prev_copy["status"] = "cache_served"
        state[key] = prev_copy
        return state
    if result.get("error"):
        state[key] = {
            "last_page": prev.get("last_page"),
            "next_page": prev.get("next_page", 1),
            "more_pages_available": prev.get("more_pages_available"),
            "exhausted": False,
            "status": str(result.get("error")),
        }
    else:
        more = result.get("more_pages_available")
        last_page = int(result.get("page") or requested_page)
        exhausted = (more is False) and (result.get("upstream_total") is not None)
        state[key] = {
            "last_page": last_page,
            "next_page": (last_page + 1) if (more is True and last_page < 2) else None,
            "more_pages_available": more,
            "exhausted": exhausted,
            "status": "ok" if result.get("items") else "no_results",
        }
    return state


def build_live_pagination_metadata(
    *,
    result: Dict[str, Any],
    effective_criteria: Dict[str, Any],
    exploratory: bool,
    saved_requirements_snapshot: Dict[str, Any],
    requested_page: int,
    prior_state: Optional[Dict[str, Any]] = None,
    cache_served_only: bool = False,
) -> Dict[str, Any]:
    norm_criteria = normalize_live_criteria(effective_criteria)
    fp = compute_search_fingerprint(norm_criteria, exploratory=exploratory)
    same_chain = (
        isinstance(prior_state, dict)
        and prior_state.get("search_fingerprint") == fp
    )
    prior_identities: list[list[str]] = (
        list(prior_state.get("displayed_identities") or []) if same_chain else []
    )
    seen_set = {tuple(x) for x in prior_identities if isinstance(x, (list, tuple)) and len(x) == 3}
    new_identities = extract_identities_from_result(result)
    merged_identities = list(prior_identities)
    for ident in new_identities:
        t = tuple(ident)
        if t not in seen_set:
            seen_set.add(t)
            merged_identities.append(ident)

    prior_dup_identities: list[list[str]] = (
        list(prior_state.get("excluded_duplicate_identities") or []) if same_chain else []
    )
    dup_seen = {tuple(x) for x in prior_dup_identities if isinstance(x, (list, tuple)) and len(x) == 3}
    merged_dup_identities = list(prior_dup_identities)
    for ident in extract_duplicate_group_identities(result, seen_set):
        t = tuple(ident)
        if t not in dup_seen:
            dup_seen.add(t)
            merged_dup_identities.append(ident)

    prior_pstate = prior_state.get("provider_state") if same_chain else None
    pstate = build_provider_state(
        result,
        requested_page=requested_page,
        prior_state=prior_pstate,
        cache_served_only=cache_served_only,
    )
    prev_batch = int(prior_state.get("batch_index") or 0) if same_chain else 0
    upstream_page = (
        int(prior_state.get("upstream_page") or 1)
        if (same_chain and cache_served_only)
        else requested_page
    )
    total_available = int(result.get("total") or 0)
    shown = int(result.get("shown") or 0)
    if cache_served_only:
        cache_avail = int(result.get("remaining_cached_after_batch") or 0) > 0
    else:
        cache_avail = total_available > shown

    return {
        "mode": "live",
        "search_fingerprint": fp,
        "effective_criteria": norm_criteria,
        "exploratory": bool(exploratory),
        "saved_requirements_snapshot": dict(saved_requirements_snapshot or {}),
        "batch_index": prev_batch + 1,
        "upstream_page": upstream_page,
        "provider_state": pstate,
        "displayed_identities": merged_identities,
        "excluded_duplicate_identities": merged_dup_identities,
        "cache_available": cache_avail,
        "retrieved_at": result.get("fetched_at"),
    }


def reconstruct_live_pagination_state(
    session: Session,
    conversation_id: int,
) -> Optional[Dict[str, Any]]:
    """Recover the latest live search pagination state from persisted tool audit rows."""
    rows = (
        session.query(MessageModel.tool_arguments, MessageModel.tool_result, MessageModel.tool_status)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.tool_name == "search_live_properties",
        )
        .order_by(MessageModel.message_id.desc())
        .all()
    )
    if not rows:
        return None

    args, res, status = rows[0]
    if not isinstance(res, dict):
        return {"legacy_missing": True}
    if res.get("error"):
        return {
            "latest_failed": True,
            "error": res.get("error"),
            "message": res.get("message") or "Your last live search did not complete.",
        }
    items = res.get("items") or []
    if not items and not res.get("all_duplicates"):
        return {
            "latest_failed": True,
            "error": "no_results",
            "message": "Your last live search returned no matching listings to continue from.",
        }
    pag = res.get("pagination")
    if isinstance(pag, dict) and pag.get("mode") == "live":
        return pag

    # Legacy record without canonical pagination: recover only if complete criteria & upstream page evidence exist
    args_dict = args if isinstance(args, dict) else {}
    has_criterion = any(
        args_dict.get(k) not in (None, "")
        for k in ("configuration", "property_type", "min_budget", "max_budget")
    )
    has_page_evidence = ("page" in res or isinstance(res.get("providers"), list)) and bool(res.get("fetched_at"))
    if not args_dict.get("location") or not items or not has_criterion or not has_page_evidence:
        return {"legacy_missing": True}
    norm_criteria = normalize_live_criteria(args_dict)
    return {
        "mode": "live",
        "legacy_recovered": True,
        "search_fingerprint": compute_search_fingerprint(norm_criteria, exploratory=False),
        "effective_criteria": norm_criteria,
        "exploratory": False,
        "saved_requirements_snapshot": {},
        "batch_index": 1,
        "upstream_page": int(args_dict.get("page") or 1),
        "provider_state": build_provider_state(res, requested_page=int(args_dict.get("page") or 1)),
        "displayed_identities": extract_identities_from_result(res),
        "cache_available": False,
        "retrieved_at": res.get("fetched_at"),
    }


def identities_as_tuples(raw: Iterable[Any]) -> set[tuple[str, str, str]]:
    out: set[tuple[str, str, str]] = set()
    for item in raw:
        if isinstance(item, (list, tuple)) and len(item) == 3:
            out.add((str(item[0]), str(item[1]), str(item[2])))
    return out
