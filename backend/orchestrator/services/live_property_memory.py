# -*- coding: utf-8 -*-
"""Conversation-scoped live listing memory, deterministic details, and comparisons."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any, Optional

from sqlalchemy.orm import Session

from backend.models import Message as MessageModel
from backend.orchestrator.schemas import CustomerRequirements
from backend.services.currency import (
    format_budget_range,
    format_budget_range_spoken,
    format_inr,
    format_inr_spoken,
    parse_inr_amount,
)
from backend.services.inventory.search_mode import is_more_results_request, is_property_search_intent
from backend.services.location_normalizer import resolve_locations


_ORDINAL_WORDS: dict[str, int] = {
    "first": 1, "1st": 1, "one": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
    "ninth": 9, "9th": 9, "nine": 9,
    "tenth": 10, "10th": 10, "ten": 10,
}

_ORDINAL_RE = re.compile(
    r"\b(?:(first|1st|second|2nd|third|3rd|fourth|4th|fifth|5th|sixth|6th|seventh|7th|eighth|8th|ninth|9th|tenth|10th)"
    r"|(?:property|option|listing)\s+(?:number|no\.?|#)\s*(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"|(?:properties|options|listings)\s+(\d{1,2}(?:\s*(?:,|and)\s*\d{1,2})+))\b",
    re.IGNORECASE,
)
_PROVIDER_MENTION_RE = re.compile(
    r"\b(99\s*acres|magic\s*bricks|no\s*broker|square\s*yards|housing(?:\.com)?)\b",
    re.IGNORECASE,
)
_WITHDRAW_CUE_RE = re.compile(
    r"\b(?:no\s+longer\s+interested|not\s+interested|remove\s+(?:my\s+)?interest|withdraw\s+(?:my\s+)?interest|skip|drop|forget\s+about)\b",
    re.IGNORECASE,
)
_INTEREST_CUE_RE = re.compile(
    r"\b(?:i\s+(?:really\s+)?like|interested\s+in|shortlist|save\s+(?:this|that|the)|prefer\s+the|want\s+the)\b",
    re.IGNORECASE,
)
_CALLBACK_CUE_RE = re.compile(
    r"\b(?:call\s*back|callback|arrange\s+a\s+call|call\s+me|contact\s+me|someone\s+to\s+contact|schedule\s+a\s+call|reach\s+out)\b",
    re.IGNORECASE,
)
_NO_CONTACT_RE = re.compile(
    r"\b(?:don'?t\s+contact|do\s+not\s+contact|don'?t\s+call|do\s+not\s+call|no\s+calls?|not\s+contact\s+me)\b",
    re.IGNORECASE,
)
_DISCUSSED_EARLIER_RE = re.compile(
    r"\b(?:discussed\s+earlier|talked\s+about\s+earlier|we\s+looked\s+at\s+earlier|earlier\s+property)\b",
    re.IGNORECASE,
)
_COMPARE_CUE_RE = re.compile(
    r"\b(?:compare|comparison|side\s+by\s+side|cheapest|most\s+expensive|least\s+expensive|difference\s+between|which\s+(?:of\s+these|one)\s+is\s+(?:cheaper|cheapest|expensive))\b",
    re.IGNORECASE,
)
_ALL_THESE_RE = re.compile(
    r"\b(?:all\s+(?:these|of\s+these|the\s+above)|these\s+properties|of\s+these)\b",
    re.IGNORECASE,
)
_SINGULAR_IT_RE = re.compile(
    r"\b(?:it|its|this\s+(?:property|listing|flat|apartment|one)|that\s+(?:property|listing|one))\b",
    re.IGNORECASE,
)
_EXT_ID_RE = re.compile(
    r"(?:(99acres|magicbricks|nobroker|square\s*yards|housing(?:\.com)?)\s+(?:listing\s+)?(?:with\s+)?)?"
    r"\b(?:listing\s+id|external\s+id|\bid)\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9_-]{0,40})\b",
    re.IGNORECASE,
)
_HISTORICAL_ID_RE = re.compile(r"\bproperty\s+id\s+\d+\b", re.IGNORECASE)
_REFRESH_OR_NEW_SEARCH_RE = re.compile(
    r"\b(?:search\s+(?:again|for\s+new)|fresh\s+search|find\s+(?:new|another|other)|new\s+search)\b",
    re.IGNORECASE,
)

_ATTR_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("price", re.compile(r"\b(?:price|cost|how\s+much|worth)\b", re.IGNORECASE)),
    ("furnishing", re.compile(r"\b(?:furnish\w*|unfurnished|semi[\s-]?furnished)\b", re.IGNORECASE)),
    ("carpet_area", re.compile(r"\bcarpet\s+area\b", re.IGNORECASE)),
    ("builtup_area", re.compile(r"\bbuilt[\s-]?up\s+area\b", re.IGNORECASE)),
    ("area", re.compile(r"\b(?:area|size|how\s+large|how\s+big|sq\.?\s*ft|sqft)\b", re.IGNORECASE)),
    ("parking", re.compile(r"\bparking\b", re.IGNORECASE)),
    ("possession", re.compile(r"\b(?:ready\s+to\s+move|possession|under\s+construction)\b", re.IGNORECASE)),
    ("availability", re.compile(r"\b(?:still\s+available|available\s+now|availability)\b", re.IGNORECASE)),
    ("location", re.compile(r"\b(?:where\s+is|located|location|locality|address)\b", re.IGNORECASE)),
    ("link", re.compile(r"\b(?:link|url|website)\b", re.IGNORECASE)),
]


@dataclass(frozen=True)
class LiveMemoryState:
    displayed: tuple[dict[str, Any], ...]
    latest_was_empty_or_failed: bool
    latest_error_message: Optional[str]
    last_referenced_indices: tuple[int, ...]


@dataclass(frozen=True)
class LiveReferenceParse:
    status: str  # "details" | "compare" | "interest" | "withdraw" | "callback_property" | "clarify" | "none"
    indices: tuple[int, ...] = ()
    attribute: Optional[str] = None
    compare_focus: Optional[str] = None  # "cheapest" | "most_expensive" | None
    message: Optional[str] = None
    no_contact_requested: bool = False
    callback_mode: Optional[str] = None  # "replace" | "add" | None


def _clean_text(val: Any, limit: int = 120) -> Optional[str]:
    if not isinstance(val, str):
        return None
    s = re.sub(r"<[^>]+>", " ", val)
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if not s:
        return None
    return s[:limit].rstrip() if len(s) > limit else s


def _safe_decimal(val: Any) -> Optional[Decimal]:
    if val is None or isinstance(val, bool):
        return None
    try:
        d = Decimal(str(val).strip())
        return d if d >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def resolve_displayed_live_listings(
    session: Session,
    conversation_id: int,
) -> LiveMemoryState:
    """Recover the latest displayed live listings for this conversation from tool audit."""
    rows = (
        session.query(MessageModel.message_id, MessageModel.tool_name, MessageModel.tool_result)
        .filter(
            MessageModel.conversation_id == conversation_id,
            MessageModel.tool_name.in_(("search_live_properties", "live_property_reference")),
        )
        .order_by(MessageModel.message_id.desc())
        .all()
    )

    last_ref: tuple[int, ...] = ()
    for _mid, tname, res in rows:
        if tname == "live_property_reference" and isinstance(res, dict):
            idxs = res.get("indices")
            if isinstance(idxs, list) and all(isinstance(i, int) for i in idxs):
                last_ref = tuple(idxs)
            break

    latest_empty_or_failed = False
    latest_err_msg: Optional[str] = None
    displayed: list[dict[str, Any]] = []

    for msg_id, tname, res in rows:
        if tname != "search_live_properties" or not isinstance(res, dict):
            continue
        if res.get("error") == "search_not_requested":
            continue

        if res.get("error"):
            if not displayed:
                latest_empty_or_failed = True
                latest_err_msg = res.get("message") or "The latest live search did not succeed."
            continue

        items = [it for it in (res.get("items") or []) if isinstance(it, dict)][:5]
        if not items:
            if not displayed:
                latest_empty_or_failed = True
                latest_err_msg = "Your most recent live search returned no matching listings."
            continue

        ev_list = res.get("_evidence") if isinstance(res.get("_evidence"), list) else []
        for i, raw_item in enumerate(items):
            ev = ev_list[i] if i < len(ev_list) and isinstance(ev_list[i], dict) else {}
            merged = {
                **{k: v for k, v in ev.items() if v is not None},
                **raw_item,
                "_canonical_source": ev.get("source") or raw_item.get("source"),
                "_source_message_id": msg_id,
                "_position": i + 1,
                "_has_evidence": bool(ev),
                "_fetched_at": raw_item.get("fetched_at") or res.get("fetched_at"),
                "_served_from_cache": bool(res.get("served_from_our_cache") or ev.get("cached") is True),
            }
            displayed.append(merged)
        break

    return LiveMemoryState(
        displayed=tuple(displayed),
        latest_was_empty_or_failed=latest_empty_or_failed,
        latest_error_message=latest_err_msg,
        last_referenced_indices=last_ref,
    )


def _detect_attribute(text: str) -> Optional[str]:
    for name, pat in _ATTR_PATTERNS:
        if pat.search(text):
            return name
    return None


def parse_live_reference_request(
    text: str,
    memory: LiveMemoryState,
) -> LiveReferenceParse:
    """Conservatively parse ordinal, external-ID, comparison, or singular live follow-ups."""
    if not text or not text.strip():
        return LiveReferenceParse(status="none")
    if is_more_results_request(text) or _REFRESH_OR_NEW_SEARCH_RE.search(text):
        return LiveReferenceParse(status="none")

    has_compare = bool(_COMPARE_CUE_RE.search(text))
    has_withdraw = bool(_WITHDRAW_CUE_RE.search(text))
    has_interest = bool(_INTEREST_CUE_RE.search(text)) and not has_withdraw
    no_contact = bool(_NO_CONTACT_RE.search(text))
    has_callback = bool(_CALLBACK_CUE_RE.search(text)) and not no_contact
    has_discussed_earlier = bool(_DISCUSSED_EARLIER_RE.search(text))
    has_provider_mention = bool(_PROVIDER_MENTION_RE.search(text))
    attr = _detect_attribute(text)
    has_detail_cue = bool(
        re.search(r"\b(?:tell\s+me\s+more|details?\s+(?:of|for|about)|more\s+about|send\s+(?:me\s+)?the\s+link)\b", text, re.IGNORECASE)
        or attr is not None
    )
    has_ord = bool(_ORDINAL_RE.search(text))
    has_all = bool(_ALL_THESE_RE.search(text))
    has_ext_id = bool(_EXT_ID_RE.search(text))
    has_it = bool(_SINGULAR_IT_RE.search(text))

    # Do not intercept genuine new property search requests
    if is_property_search_intent(text) and not (
        has_ord or has_all or has_ext_id or has_interest or has_withdraw or has_callback or has_provider_mention
    ):
        return LiveReferenceParse(status="none")

    if not (
        has_compare
        or has_ord
        or has_all
        or has_ext_id
        or has_it
        or (has_callback and (has_provider_mention or has_discussed_earlier))
    ):
        return LiveReferenceParse(status="none")

    # Mixed historical + live reference -> clarify safely
    if _HISTORICAL_ID_RE.search(text) and (has_ord or has_all or has_ext_id):
        return LiveReferenceParse(
            status="clarify",
            message="I cannot mix historical dataset property IDs with live displayed listings in one request. Please refer to either the numbered live listings (1 to 5) or a historical property ID separately.",
        )

    if memory.latest_was_empty_or_failed and not memory.displayed:
        return LiveReferenceParse(
            status="clarify",
            message=memory.latest_error_message or "No live listings are currently displayed to reference.",
        )

    if not memory.displayed:
        return LiveReferenceParse(
            status="clarify",
            message="No live listings have been displayed in this conversation yet. Please run a property search first.",
        )

    if memory.latest_was_empty_or_failed and memory.displayed:
        return LiveReferenceParse(
            status="clarify",
            message=(
                f"{memory.latest_error_message} If you want details or comparisons from the earlier displayed live listings, "
                "please say 'from the earlier results' or start a new search."
            ),
        )

    # Resolve requested indices
    indices: list[int] = []
    for m in _ORDINAL_RE.finditer(text):
        if m.group(1):
            indices.append(_ORDINAL_WORDS[m.group(1).lower()])
        elif m.group(2):
            raw_g2 = m.group(2).lower()
            indices.append(_ORDINAL_WORDS[raw_g2] if raw_g2 in _ORDINAL_WORDS else int(raw_g2))
        elif m.group(3):
            for num in re.findall(r"\d{1,2}", m.group(3)):
                indices.append(int(num))

    # External ID resolution (e.g. "99acres listing with ID SHARED-123" or "ID 99-1")
    for m in _EXT_ID_RE.finditer(text):
        prov_hint = (m.group(1) or "").strip().lower()
        ext_id = m.group(2).strip()
        matches: list[int] = []
        for idx, item in enumerate(memory.displayed, 1):
            lid = str(item.get("listing_id") or item.get("external_id") or "")
            if lid.lower() == ext_id.lower():
                src = str(item.get("source") or "").lower()
                if prov_hint:
                    norm_hint = prov_hint.replace(" ", "").replace(".com", "")
                    if norm_hint in src.replace(" ", "").replace(".com", ""):
                        matches.append(idx)
                else:
                    matches.append(idx)
        if not matches:
            return LiveReferenceParse(
                status="clarify",
                message=f"I couldn't find displayed live listing ID '{ext_id}' in the current results.",
            )
        if len(matches) > 1:
            sources = ", ".join(str(memory.displayed[i - 1].get("source")) for i in matches)
            return LiveReferenceParse(
                status="clarify",
                message=f"Listing ID '{ext_id}' appears on multiple providers ({sources}). Please specify which provider's listing you mean.",
            )
        indices.append(matches[0])

    # Provider-only mention (e.g. "the Housing.com listing") when no ordinal/external ID was given
    if not indices and has_provider_mention and not has_ext_id and (has_callback or has_interest or has_withdraw or has_detail_cue):
        pm = _PROVIDER_MENTION_RE.search(text)
        prov_norm = re.sub(r"[^a-z0-9]", "", pm.group(1).lower().replace(".com", "")) if pm else ""
        p_matches: list[int] = []
        for idx, item in enumerate(memory.displayed, 1):
            src_norm = re.sub(r"[^a-z0-9]", "", str(item.get("source") or "").lower().replace(".com", ""))
            canon_norm = re.sub(r"[^a-z0-9]", "", str(item.get("_canonical_source") or "").lower())
            if prov_norm and (prov_norm in src_norm or prov_norm in canon_norm):
                p_matches.append(idx)
        if not p_matches:
            return LiveReferenceParse(
                status="clarify",
                message=f"I couldn't find a displayed {pm.group(1)} listing in the current results.",
            )
        if len(p_matches) > 1:
            return LiveReferenceParse(
                status="clarify",
                message=f"Multiple displayed listings are from {pm.group(1)} (positions {', '.join(str(i) for i in p_matches)}). Please specify which property number or listing ID you mean.",
            )
        indices = [p_matches[0]]

    # "the property we discussed earlier" or singular "it"
    if not indices and (has_it or has_discussed_earlier):
        if len(memory.last_referenced_indices) == 1:
            indices = [memory.last_referenced_indices[0]]
        else:
            return LiveReferenceParse(
                status="clarify",
                message=f"Which of the {len(memory.displayed)} displayed properties do you mean (1 to {len(memory.displayed)})?",
            )

    # "all these" / "cheapest" without explicit numbers -> all displayed
    if not indices and (has_all or has_compare):
        indices = list(range(1, len(memory.displayed) + 1))

    # Deduplicate preserving requested order
    deduped: list[int] = []
    for i in indices:
        if i not in deduped:
            deduped.append(i)

    if not deduped:
        return LiveReferenceParse(status="none")

    out_of_range = [i for i in deduped if i < 1 or i > len(memory.displayed)]
    if out_of_range:
        return LiveReferenceParse(
            status="clarify",
            message=f"Only {len(memory.displayed)} live listing(s) are currently displayed (positions 1 to {len(memory.displayed)}).",
        )

    if has_withdraw and deduped:
        return LiveReferenceParse(status="withdraw", indices=tuple(deduped))

    if has_callback and deduped:
        cb_mode = None
        if re.search(r"\b(?:instead|change\b[^.?!]{0,20}\bto|switch\b[^.?!]{0,20}\bto|replace)\b", text, re.IGNORECASE):
            cb_mode = "replace"
        elif re.search(r"\b(?:also|add|include|plus)\b", text, re.IGNORECASE):
            cb_mode = "add"
        return LiveReferenceParse(status="callback_property", indices=tuple(deduped), callback_mode=cb_mode)

    if has_interest and deduped and not has_compare:
        return LiveReferenceParse(
            status="interest",
            indices=tuple(deduped),
            no_contact_requested=no_contact,
        )

    if has_compare:
        if len(deduped) < 2:
            return LiveReferenceParse(
                status="clarify",
                message="Please specify at least two displayed properties to compare (for example, 'Compare the first and third properties').",
            )
        if len(deduped) > 5:
            return LiveReferenceParse(
                status="clarify",
                message="I can compare up to 5 displayed properties at once.",
            )
        focus = None
        if re.search(r"\b(?:cheapest|cheaper|least\s+expensive)\b", text, re.IGNORECASE):
            focus = "cheapest"
        elif re.search(r"\bmost\s+expensive\b", text, re.IGNORECASE):
            focus = "most_expensive"
        return LiveReferenceParse(status="compare", indices=tuple(deduped), compare_focus=focus)

    if len(deduped) == 1 and (has_detail_cue or has_ord or has_ext_id or has_it):
        return LiveReferenceParse(status="details", indices=(deduped[0],), attribute=attr)

    return LiveReferenceParse(status="none")


def _format_exact_price(item: dict[str, Any]) -> tuple[str, str, Optional[Decimal], Optional[Decimal], str, bool]:
    """Return (display, spoken, pmin, pmax, currency, is_rent)."""
    p = _safe_decimal(item.get("price"))
    pmax = _safe_decimal(item.get("price_max"))
    currency = str(item.get("currency") or "INR").strip().upper()
    purpose = str(item.get("purpose") or "").strip().lower()
    is_rent = purpose in {"rent", "lease"}

    if p is not None and pmax is not None and p != pmax:
        if currency == "INR":
            disp = format_budget_range(p, pmax) or f"{format_inr(p)} - {format_inr(pmax)}"
            spk = format_budget_range_spoken(p, pmax) or f"{format_inr_spoken(p)} to {format_inr_spoken(pmax)}"
        else:
            disp = f"{currency} {p:,.0f} - {pmax:,.0f}"
            spk = f"{currency} {p:,.0f} to {pmax:,.0f}"
        lo, hi = (p, pmax) if p <= pmax else (pmax, p)
    elif p is not None:
        if currency == "INR":
            disp = format_inr(p)
            spk = format_inr_spoken(p)
        else:
            disp = f"{currency} {p:,.0f}"
            spk = disp
        lo = hi = p
    else:
        raw_disp = item.get("price_display") or item.get("price_text")
        if raw_disp:
            return str(raw_disp), str(raw_disp), None, None, currency, is_rent
        return "Not recorded", "not recorded", None, None, currency, is_rent

    if is_rent and "/mo" not in disp.lower() and "month" not in disp.lower():
        disp = f"{disp}/month"
        spk = f"{spk} per month"
    return disp, spk, lo, hi, currency, is_rent


def _format_area(item: dict[str, Any]) -> str:
    if item.get("carpet_sqft") is not None:
        return f"{item['carpet_sqft']} sq ft (carpet)"
    if item.get("builtup_sqft") is not None:
        return f"{item['builtup_sqft']} sq ft (built-up)"
    if item.get("super_builtup_sqft") is not None:
        return f"{item['super_builtup_sqft']} sq ft (super built-up)"
    if item.get("covered_area") is not None:
        return f"{item['covered_area']} {item.get('covered_area_unit') or 'sq ft'} (covered)"
    if item.get("plot_area") is not None:
        return f"{item['plot_area']} {item.get('plot_area_unit') or 'sq ft'} (plot)"
    if item.get("area_text"):
        return _clean_text(str(item["area_text"]), 60) or "Not provided"
    return "Not provided"


def render_live_property_details(
    item: dict[str, Any],
    *,
    attribute: Optional[str] = None,
) -> tuple[str, str]:
    """Render deterministic grounded details or a focused attribute answer for one live listing."""
    pos = item.get("_position")
    title = _clean_text(item.get("title"), 100) or f"Listing #{pos}"
    src = _clean_text(item.get("source"), 80) or "Configured data service"
    lid = str(item.get("listing_id") or item.get("external_id") or "N/A")
    loc = _clean_text(item.get("locality") or item.get("city"), 80) or "Not provided"
    city = _clean_text(item.get("city"), 60) or "Not provided"
    price_disp, price_spk, _, _, currency, is_rent = _format_exact_price(item)
    furn = _clean_text(item.get("furnishing"), 50) or "Not provided (not stated on listing)"
    poss = _clean_text(item.get("possession_text") or item.get("construction_status"), 60) or "Not provided (not verified)"
    url = str(item.get("url") or "").strip()
    url_str = url if url.startswith(("http://", "https://")) else "Not provided"
    area_disp = _format_area(item)

    if attribute == "price":
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Recorded price is **{price_disp}** ({currency})."
        spk = f"The recorded price for {title} is {price_spk}."
        return disp, spk
    if attribute == "furnishing":
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Furnishing is **{furn}**."
        spk = f"Furnishing for {title} is {furn}."
        return disp, spk
    if attribute == "carpet_area":
        ca = f"{item['carpet_sqft']} sq ft" if item.get("carpet_sqft") is not None else "Not provided (carpet area not recorded)"
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Carpet area is **{ca}**."
        spk = f"Carpet area for {title} is {ca}."
        return disp, spk
    if attribute == "builtup_area":
        ba = f"{item['builtup_sqft']} sq ft" if item.get("builtup_sqft") is not None else "Not provided (built-up area not recorded)"
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Built-up area is **{ba}**."
        spk = f"Built-up area for {title} is {ba}."
        return disp, spk
    if attribute == "area":
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Recorded area is **{area_disp}**."
        spk = f"Recorded area for {title} is {area_disp}."
        return disp, spk
    if attribute == "parking":
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Parking information was **not provided** in the recorded listing."
        spk = f"Parking details were not provided for {title}."
        return disp, spk
    if attribute == "possession":
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Possession status is **{poss}**."
        spk = f"Possession status for {title} is {poss}."
        return disp, spk
    if attribute == "availability":
        disp = (
            f"**{title}** (#{pos}, ID `{lid}`, {src}): The recorded live listing does **not** establish current availability "
            f"(fetched at {item.get('_fetched_at') or 'earlier retrieval'}; please confirm directly on the listing link: {url_str})."
        )
        spk = f"Current availability is not verified from the recorded listing for {title}. Please check the listing link."
        return disp, spk
    if attribute == "location":
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Locality is **{loc}** (City: {city})."
        spk = f"{title} is located in {loc}."
        return disp, spk
    if attribute == "link":
        disp = f"**{title}** (#{pos}, ID `{lid}`, {src}): Listing link: {url_str}"
        spk = f"Here is the listing link for {title} on screen."
        return disp, spk

    if item.get("bedrooms") is not None:
        bhk = f"{item['bedrooms']} BHK"
    elif item.get("bedrooms_min") is not None:
        bhk = f"{item['bedrooms_min']}+ BHK"
    else:
        bhk = "Not provided"

    cached_note = " (cached)" if item.get("_served_from_cache") else ""
    lines = [
        f"**{title}** (Displayed #{pos})",
        f"- Source: {src} | ID: `{lid}` | Kind: `{item.get('kind') or 'property'}`",
        f"- Price: **{price_disp}** ({currency}, {'Rent' if is_rent else 'Buy/Sale'})",
        f"- Location: {loc} (City: {city})",
        f"- Configuration: {bhk} | Type: {_clean_text(item.get('property_type_text'), 50) or 'Not provided'}",
        f"- Area: {area_disp}",
        f"- Bathrooms: {item.get('bathrooms') if item.get('bathrooms') is not None else 'Not provided'} | Balconies: {item.get('balconies') if item.get('balconies') is not None else 'Not provided'}",
        f"- Furnishing: {furn} | Possession: {poss}",
        f"- Retrieved: {item.get('_fetched_at') or 'Not recorded'}{cached_note}",
        f"- Link: {url_str}",
        "- Availability: Unverified (live retrieval does not confirm current availability).",
    ]
    disp = "\n".join(lines)
    spk = f"{title} in {loc} has a recorded price of {price_spk}, {bhk}, area {area_disp}. Availability is unverified."
    return disp, spk


def _evaluate_live_compatibility(item: dict[str, Any], saved: Optional[CustomerRequirements]) -> str:
    if saved is None:
        return "No saved requirements"
    statuses: list[str] = []
    if saved.location:
        item_loc = str(item.get("locality") or item.get("city") or "")
        if not item_loc:
            statuses.append("location: unknown")
        else:
            req_parts = [p.strip() for p in saved.location.split(",") if p.strip()]
            req_city = req_parts[-1] if req_parts else saved.location
            req_loc = req_parts[0] if len(req_parts) >= 2 else ""
            if req_loc and req_loc.lower() in item_loc.lower():
                statuses.append("locality: match")
            elif resolve_locations(req_city) & resolve_locations(str(item.get("city") or item_loc)):
                statuses.append("city: match (locality unconfirmed)")
            else:
                statuses.append("location: mismatch")
    if saved.configuration:
        m = re.search(r"\d+", saved.configuration)
        req_bhk = int(m.group(0)) if m else None
        if item.get("bedrooms") is not None and req_bhk is not None:
            statuses.append("BHK: match" if item["bedrooms"] == req_bhk else "BHK: mismatch")
        elif item.get("bedrooms_min") is not None and req_bhk is not None:
            statuses.append("BHK: unknown (4+ BHK)" if req_bhk >= item["bedrooms_min"] else "BHK: mismatch")
        else:
            statuses.append("BHK: unknown")
    if saved.budget_min is not None or saved.budget_max is not None:
        _, _, lo, hi, curr, is_rent = _format_exact_price(item)
        if lo is None or curr != "INR" or is_rent:
            statuses.append("budget: unknown")
        else:
            bmin = Decimal(str(saved.budget_min)) if saved.budget_min is not None else None
            bmax = Decimal(str(saved.budget_max)) if saved.budget_max is not None else None
            if (bmin is not None and hi < bmin) or (bmax is not None and lo > bmax):
                statuses.append("budget: mismatch")
            elif (bmin is not None and lo < bmin) or (bmax is not None and hi > bmax):
                statuses.append("budget: partial/range")
            else:
                statuses.append("budget: match")
    return ", ".join(statuses) if statuses else "Compatible"


def render_live_property_comparison(
    selected: list[dict[str, Any]],
    *,
    saved_reqs: Optional[CustomerRequirements] = None,
    focus: Optional[str] = None,
) -> tuple[str, str]:
    """Compare 2-5 displayed live listings using exact Decimal arithmetic."""
    rows: list[dict[str, Any]] = []
    for item in selected:
        disp, spk, lo, hi, curr, is_rent = _format_exact_price(item)
        rows.append({
            "pos": item.get("_position"),
            "title": _clean_text(item.get("title"), 60) or f"Listing #{item.get('_position')}",
            "source": _clean_text(item.get("source"), 50) or "Configured service",
            "lid": str(item.get("listing_id") or item.get("external_id") or "N/A"),
            "price_disp": disp,
            "price_spk": spk,
            "lo": lo,
            "hi": hi,
            "curr": curr,
            "is_rent": is_rent,
            "area": _format_area(item),
            "furnishing": _clean_text(item.get("furnishing"), 30) or "Not provided",
            "bhk": f"{item['bedrooms']} BHK" if item.get("bedrooms") is not None else (f"{item['bedrooms_min']}+ BHK" if item.get("bedrooms_min") is not None else "Not provided"),
            "compat": _evaluate_live_compatibility(item, saved_reqs),
        })

    header = "| # | Title | Price | Config | Area | Furnishing | Source | Saved Criteria |"
    sep = "|---:|---|---|---|---|---|---|---|"
    table_lines = [header, sep]
    for r in rows:
        table_lines.append(
            f"| {r['pos']} | {r['title']} (`{r['lid']}`) | {r['price_disp']} | {r['bhk']} | {r['area']} | {r['furnishing']} | {r['source']} | {r['compat']} |"
        )

    # Exact monetary comparison
    currencies = {r["curr"] for r in rows if r["lo"] is not None}
    rent_flags = {r["is_rent"] for r in rows if r["lo"] is not None}
    missing = [r for r in rows if r["lo"] is None]

    if missing or len(currencies) != 1 or len(rent_flags) != 1:
        summary = (
            "Exact numeric price comparison cannot be completed across all selected properties "
            "(missing exact numeric evidence, mixed currencies, or mixed sale/rental prices)."
        )
        spk = summary
    else:
        curr = next(iter(currencies))
        is_rent = next(iter(rent_flags))
        # Check for overlapping price ranges
        min_hi = min(r["hi"] for r in rows)
        max_lo = max(r["lo"] for r in rows)
        cheapest_cands = [r for r in rows if r["lo"] <= min_hi and r["hi"] <= min_hi]
        # Exact point or non-overlapping cheapest/most expensive
        exact_all = all(r["lo"] == r["hi"] for r in rows)
        if not exact_all:
            # Check strict non-overlapping min and max
            strict_min = min(rows, key=lambda r: r["hi"])
            others_above_min = all(r["lo"] > strict_min["hi"] for r in rows if r is not strict_min)
            if not others_above_min:
                summary = "The selected properties have overlapping price ranges, so a single definitively cheapest property cannot be established."
                spk = summary
            else:
                summary = f"Property #{strict_min['pos']} ({strict_min['title']}) is definitively cheaper at {strict_min['price_disp']} (non-overlapping range)."
                spk = summary
        else:
            vals = [r["lo"] for r in rows]
            lo_val = min(vals)
            hi_val = max(vals)
            if lo_val == hi_val:
                summary = f"All {len(rows)} compared properties have the same recorded price ({rows[0]['price_disp']})."
                spk = f"All compared properties have the same recorded price of {rows[0]['price_spk']}."
            else:
                cheapest = [r for r in rows if r["lo"] == lo_val]
                priciest = [r for r in rows if r["lo"] == hi_val]
                diff = hi_val - lo_val
                pct = ((diff / lo_val) * Decimal("100")).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) if lo_val > 0 else Decimal("0")
                diff_disp = format_inr(diff) if curr == "INR" else f"{curr} {diff:,.0f}"
                diff_spk = format_inr_spoken(diff) if curr == "INR" else diff_disp
                if is_rent:
                    diff_disp += "/month"
                    diff_spk += " per month"
                ch_lbl = ", ".join(f"#{r['pos']} ({r['title']})" for r in cheapest)
                ex_lbl = ", ".join(f"#{r['pos']} ({r['title']})" for r in priciest)
                summary = (
                    f"Cheapest: {ch_lbl} at {cheapest[0]['price_disp']}. "
                    f"Most expensive: {ex_lbl} at {priciest[0]['price_disp']}. "
                    f"Difference: {diff_disp} ({pct}% higher than the cheapest price)."
                )
                spk = f"The cheapest is {ch_lbl} at {cheapest[0]['price_spk']}, and the difference to the most expensive is {diff_spk}."

    display = "\n".join(table_lines) + "\n\n" + summary + "\n\nAvailability is unverified; please confirm on the listing links."
    return display, spk
