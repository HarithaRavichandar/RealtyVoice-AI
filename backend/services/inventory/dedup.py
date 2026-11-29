# -*- coding: utf-8 -*-
"""Source-aware de-duplication.

Identity is ``source + record kind + external id``. A project id and a
property id are different things even when the numbers are equal, and records
from different sources (demo vs live) are never compared with each other.
"""

from __future__ import annotations

from typing import Iterable, List, Tuple

from .models import NormalizedProperty


def dedupe(listings: Iterable[NormalizedProperty]) -> Tuple[List[NormalizedProperty], int]:
    """Keep the first listing for each identity. Returns ``(kept, removed)``."""
    seen = set()
    kept: List[NormalizedProperty] = []
    removed = 0
    for listing in listings:
        key = listing.ref.key
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        kept.append(listing)
    return kept, removed


# ---------------------------------------------------------------------------
# Cross-portal grouping
# ---------------------------------------------------------------------------
import re
from dataclasses import dataclass
from typing import Optional, Tuple as _Tuple


def _norm(text: Optional[str]) -> Optional[str]:
    if not text or not text.strip():
        return None
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() or None


def _area(listing: NormalizedProperty) -> Optional[float]:
    for value in (listing.carpet_sqft, listing.super_builtup_sqft, listing.builtup_sqft):
        if value:
            return round(float(value))
    return None


def group_key(listing: NormalizedProperty) -> Optional[_Tuple]:
    """Evidence that two listings are the same property, or None.

    Deliberately strict: it needs a normalised title, locality, city, bedrooms,
    area and price all present and equal. Locality plus BHK alone never
    matches. Listings without enough evidence are never grouped.
    """
    parts = (
        _norm(listing.title), _norm(listing.locality), _norm(listing.city),
        listing.bedrooms, _area(listing),
        float(listing.price) if listing.price is not None else None,
    )
    if any(part is None for part in parts):
        return None
    return parts


@dataclass(frozen=True)
class DuplicateGroup:
    """One property listed on several portals; every source URL is kept."""

    primary: NormalizedProperty
    others: _Tuple[NormalizedProperty, ...]


def group_across_sources(
    listings: Iterable[NormalizedProperty],
) -> _Tuple[List[NormalizedProperty], List[DuplicateGroup]]:
    """Keep the first listing of each group and report the rest as groups.

    Only listings from different sources are grouped; two records of one
    source stay separate (``dedupe`` handles identical ids).
    """
    kept: List[NormalizedProperty] = []
    by_key: dict = {}
    members: dict = {}
    for listing in listings:
        key = group_key(listing)
        if key is not None and key in by_key and by_key[key].ref.source != listing.ref.source:
            members[key].append(listing)
            continue
        kept.append(listing)
        if key is not None and key not in by_key:
            by_key[key] = listing
            members[key] = []
    groups = [
        DuplicateGroup(by_key[key], tuple(others))
        for key, others in members.items() if others
    ]
    return kept, groups
