"""Conservative deterministic parser for explicit local property-ID requests."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

MAX_EXPLICIT_PROPERTY_IDS = 5
MAX_PROPERTY_ID_VALUE = 2_147_483_647

_LIVE_OR_EXTERNAL_RE = re.compile(
    r"\b(?:live\s+(?:listings?|propert\w*|data|search)|current\s+(?:market\s+)?listings?|"
    r"99acres|magicbricks|nobroker|square\s*yards|housing\.com|mappls|"
    r"nearby\s+amenities|amenities\s+near)\b",
    re.IGNORECASE,
)

_MIXED_OR_UNSUPPORTED_RE = re.compile(
    r"\b(?:(?:update|change|set|save|modify|remove|clear)\b[^.?!\n]{0,40}"
    r"\b(?:budget|location|locality|area|configuration|bhk|preferences?|requirements?)|"
    r"callback|call\s*back|schedule|book\s+a?\s*visit|arrange\s+a?\s*call|"
    r"register\s+my\s+interest|register\s+(?:me\s+)?as\s+a?\s*lead|register_lead|consent|permission|opt\s*out|"
    r"search\s+(?!results?\b|records?\b|history\b)[A-Za-z0-9]+|"
    r"look\s+for\b|filter\s+(?:my\s+)?results\b|more\s+properties\b|next\s+page\b|"
    r"other\s+properties\b|same\s+locality\b|"
    r"(?:find|show(?:\s+me)?)\s+(?:similar|more|other|new|\d+\s*-?\s*bhk|"
    r"properties|apartments|flats|villas|homes|plots)\b|"
    r"within\s+my\s+\d+|under\s+\d+\s*(?:lakh|lac|crore)|"
    r"has\s+\d+\s+(?:bhk|bedrooms?),?\s+right)\b",
    re.IGNORECASE,
)

_CLAUSE_SPLIT_RE = re.compile(
    r"[.?!;\n]+|"
    r",?\s*\b(?:but|however|instead|then|also)\b|"
    r",\s*(?=(?:do\s+not|don't|never|without|no\s+new|search|find|update|change|set|save|modify|remove|clear|book|schedule|register|arrange|filter|look)\b)|"
    r"(?=\bwithout\s+(?:chang|updat|modify|search|sav))",
    re.IGNORECASE,
)

_LEADING_PROHIBITION_RE = re.compile(
    r"^(?:and\s+)?(?:do\s+not|don't|never|without|no\s+new)\b",
    re.IGNORECASE,
)

_AMBIGUOUS_AND_OP_RE = re.compile(
    r"\band\s+(?:search|find|update|change|set|save|modify|remove|clear|book|schedule|register|arrange|filter|look)\b",
    re.IGNORECASE,
)


def _extract_non_negated_clauses_text(text: str) -> str:
    """Return text with clearly scoped read-only prohibition clauses omitted."""
    kept: list[str] = []
    for raw_clause in _CLAUSE_SPLIT_RE.split(text):
        clause = raw_clause.strip()
        if not clause:
            continue
        if _LEADING_PROHIBITION_RE.match(clause):
            ambig = _AMBIGUOUS_AND_OP_RE.search(clause)
            if ambig:
                # Preserve the affirmative/ambiguous tail after 'and <op>'
                kept.append(clause[ambig.start() :])
            continue
        kept.append(clause)
    return " . ".join(kept)

_UNSUPPORTED_OPERATION_RE = re.compile(
    r"\b(?:rental\s+yield|rental\s+income|roi|return\s+on\s+investment|"
    r"investment\s+returns?|good\s+investment|appreciation|predict|forecast|"
    r"emi|mortgage|loan\s+(?:amount|eligibility)|"
    r"verified\s+current\s+market\s+prices?|current\s+market\s+(?:price|value|valuation)|"
    r"verify\s+(?:the\s+|their\s+)?current\s+(?:exact\s+)?(?:address|location|locality|status|availability)|"
    r"legally\s+approved|legal\s+(?:approval|title|status|documentation|clearance)|"
    r"clear\s+(?:legal\s+)?title|rera\s+(?:registered|approved|registration|id|number)|"
    r"near\s+property|how\s+far\s+is|distance\s+(?:from|to)|"
    r"schools?\s+near|hospitals?\s+near|metro\s+near|"
    r"nearby\s+(?:schools?|hospitals?|metro|parks?|restaurants?|stations?|malls?)|negotiat(?:e|ion))\b",
    re.IGNORECASE,
)

_AMBIGUOUS_REF_RE = re.compile(
    r"\b(?:the\s+(?:first|second|third|last|previous|next)\s+(?:one|property)|"
    r"these\s+two\s+properties|those\s+(?:two\s+)?properties)\b",
    re.IGNORECASE,
)

_NON_ASCII_DIGIT_AFTER_ID_RE = re.compile(
    r"(?:\bpropert(?:y|ies)\s*(?:ids?|numbers?|nos?\.?|#)?|\bids?)\s*(?::|#)?\s*"
    r"[^\x00-\x7F]*\d",
    re.IGNORECASE,
)

_MALFORMED_TOKEN_PATTERN = (
    r"(?:[0-9]+[A-Za-z_][A-Za-z0-9_]*|"
    r"[0-9]+/[0-9]+|"
    r"[0-9]+-[0-9]+|"
    r"-[0-9]+(?:\.[0-9]+)?|"
    r"[0-9]+\.[0-9]+|"
    r"\b0+\b|"
    r"[0-9]{11,})"
)

_MALFORMED_EXPLICIT_ID_RE = re.compile(
    r"(?:\bpropert(?:y|ies)\s*(?:ids?|numbers?|nos?\.?|#)?|\bids?)\s*(?::|#)?\s*"
    r"(?:[0-9]{1,10}\s*(?:,\s*(?:and|or|&)\b|,|\band\b|\bor\b|&|\bvs\.?\b|\bversus\b|\bwith\b)\s*"
    r"(?:propert(?:y|ies)\s*(?:ids?|numbers?|nos?\.?|#)?\s*(?::|#)?)?\s*)*"
    + _MALFORMED_TOKEN_PATTERN,
    re.IGNORECASE | re.ASCII,
)

_EXPLICIT_ID_CLAUSE_RE = re.compile(
    r"\b(?:propert(?:y|ies)\s*(?:ids?|numbers?|nos?\.?|#)?|ids?)\s*(?::|#)?\s*"
    r"([0-9]{1,10}(?!\.\d)(?![A-Za-z0-9_/-])(?:\s*(?:,\s*(?:and|or|&)\b|,|\band\b|\bor\b|&|\bvs\.?\b|\bversus\b|\bwith\b)\s*"
    r"(?:propert(?:y|ies)\s*(?:ids?|numbers?|nos?\.?|#)?\s*(?::|#)?)?[0-9]{1,10}(?!\.\d)(?![A-Za-z0-9_/-]))*)",
    re.IGNORECASE | re.ASCII,
)

_COMPARISON_CUE_RE = re.compile(
    r"\b(?:compare|comparison|versus|vs\.?|side[\s-]+by[\s-]+side|differences?\s+between|"
    r"which\s+(?:is|one\s+is)\s+(?:cheaper|better))\b",
    re.IGNORECASE,
)

_SUPPORTED_SINGLE_CUE_RE = re.compile(
    r"\b(?:details?|tell\s+me\s+(?:about|everything)|show|check|describe|info(?:rmation)?|"
    r"summary|overview|recorded\s+price|price|cost|location|locality|located|where|address|area|neighbou?rhood|city|"
    r"project\s+name|furnish(?:ed|ing)|amenit(?:y|ies)|possession|ready\s+to\s+move|"
    r"availab(?:le|ility)|config(?:uration)?|bhk|type)\b",
    re.IGNORECASE,
)

_NON_ID_UNIT_AFTER_RE = re.compile(
    r"^\s*(?:bhk|bedrooms?|lakhs?|lacs?|crores?|cr\b|pm\b|am\b|sq\.?\s*ft|sqft|properties|options|results|flats|apartments)",
    re.IGNORECASE,
)

_BARE_COMP_PAIR_RE = re.compile(
    r"(?:(?:compare|cheaper|between|versus|vs\.?)\b[^.?!\n]{0,30}?|\b)"
    r"([0-9]{1,10})(?!\.\d)(?![A-Za-z0-9_/-])\s*(?:and|or|vs\.?|versus|with|,)\s*([0-9]{1,10})(?!\.\d)(?![A-Za-z0-9_/-])\b",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class ExplicitPropertyParseResult:
    """Result of deterministic explicit property-ID parsing."""

    eligible: bool
    status: str = "ineligible"  # "ok" | "invalid_id" | "oversized" | "ineligible"
    property_ids: list[int] = field(default_factory=list)
    message: Optional[str] = None
    reason: Optional[str] = None


def _has_non_ascii_digit_id(text: str) -> bool:
    for match in _NON_ASCII_DIGIT_AFTER_ID_RE.finditer(text):
        snippet = match.group(0)
        if any(ch.isdigit() and not ch.isascii() for ch in snippet):
            return True
    return False


_BARE_SINGLE_ID_QUERY_RE = re.compile(
    r"^\s*(?:propert(?:y|ies)\s*(?:ids?|numbers?|nos?\.?|#)?|ids?)\s*(?::|#)?\s*[0-9]{1,10}\s*[.?!]*\s*$",
    re.IGNORECASE | re.ASCII,
)


def _is_supported_deterministic_operation(text: str, distinct_ids: list[int]) -> bool:
    if _COMPARISON_CUE_RE.search(text) or _SUPPORTED_SINGLE_CUE_RE.search(text):
        return True
    if len(distinct_ids) == 1 and _BARE_SINGLE_ID_QUERY_RE.match(text):
        return True
    return False


def parse_explicit_property_references(text: str) -> ExplicitPropertyParseResult:
    """Parse explicit local property IDs conservatively without broad numeric guessing."""
    if not text or not text.strip():
        return ExplicitPropertyParseResult(eligible=False, reason="empty")

    if _LIVE_OR_EXTERNAL_RE.search(text):
        return ExplicitPropertyParseResult(eligible=False, reason="live_or_external")

    if _MIXED_OR_UNSUPPORTED_RE.search(_extract_non_negated_clauses_text(text)):
        return ExplicitPropertyParseResult(eligible=False, reason="mixed_or_unsupported")

    if _UNSUPPORTED_OPERATION_RE.search(text):
        return ExplicitPropertyParseResult(eligible=False, reason="unsupported_operation")

    if _AMBIGUOUS_REF_RE.search(text):
        return ExplicitPropertyParseResult(eligible=False, reason="ambiguous_reference")

    if _MALFORMED_EXPLICIT_ID_RE.search(text) or _has_non_ascii_digit_id(text):
        return ExplicitPropertyParseResult(
            eligible=True,
            status="invalid_id",
            message=(
                "One or more property IDs are not valid positive whole numbers. "
                "Please provide valid numeric property IDs (for example, property ID 16830)."
            ),
        )

    extracted: list[int] = []
    for match in _EXPLICIT_ID_CLAUSE_RE.finditer(text):
        clause = match.group(1)
        for num_match in re.finditer(r"([0-9]{1,10})", clause):
            # Ignore numbers immediately followed by non-ID units such as BHK/lakh/crore
            tail = text[match.start(1) + num_match.end() :]
            if _NON_ID_UNIT_AFTER_RE.match(tail):
                continue
            val = int(num_match.group(1))
            if val <= 0 or val > MAX_PROPERTY_ID_VALUE:
                return ExplicitPropertyParseResult(
                    eligible=True,
                    status="invalid_id",
                    message=(
                        "One or more property IDs are out of valid range. "
                        "Please provide positive whole-number property IDs."
                    ),
                )
            extracted.append(val)

    # Also support bare comparison pairs like "Which is cheaper, 16830 or 17960?"
    if not extracted and _COMPARISON_CUE_RE.search(text):
        for m in _BARE_COMP_PAIR_RE.finditer(text):
            after1 = text[m.end(1) :]
            after2 = text[m.end(2) :]
            if _NON_ID_UNIT_AFTER_RE.match(after1) or _NON_ID_UNIT_AFTER_RE.match(after2):
                continue
            v1, v2 = int(m.group(1)), int(m.group(2))
            if v1 <= 0 or v2 <= 0 or v1 > MAX_PROPERTY_ID_VALUE or v2 > MAX_PROPERTY_ID_VALUE:
                return ExplicitPropertyParseResult(
                    eligible=True,
                    status="invalid_id",
                    message="Please provide valid positive whole-number property IDs.",
                )
            extracted.extend([v1, v2])

    if not extracted:
        return ExplicitPropertyParseResult(eligible=False, reason="no_explicit_id")

    distinct_ids = list(dict.fromkeys(extracted))
    if not _is_supported_deterministic_operation(text, distinct_ids):
        return ExplicitPropertyParseResult(eligible=False, reason="unsupported_operation")

    if len(distinct_ids) > MAX_EXPLICIT_PROPERTY_IDS:
        return ExplicitPropertyParseResult(
            eligible=True,
            status="oversized",
            property_ids=distinct_ids,
            message=(
                f"I can look up or compare up to {MAX_EXPLICIT_PROPERTY_IDS} distinct property IDs at a time "
                f"(you requested {len(distinct_ids)}). Please narrow your request to {MAX_EXPLICIT_PROPERTY_IDS} or fewer property IDs."
            ),
        )

    return ExplicitPropertyParseResult(
        eligible=True,
        status="ok",
        property_ids=distinct_ids,
    )
