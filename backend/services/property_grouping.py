# -*- coding: utf-8 -*-
"""Deterministic, provider-independent duplicate detection and property grouping."""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Iterable, Mapping, Optional, Sequence

from sqlalchemy import create_engine, delete, event, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from ..models.property import Property
from ..models.property_enrichment import PropertyEnrichment
from ..models.property_group import PropertyGroup, PropertyGroupMember
from .property_enrichment import (
    EXTRACTION_VERSION,
    PROVENANCE_VALID,
    SYNTHETIC_SOURCE_NAMES,
    assert_disposable_database,
)
from .schema_upgrades import ensure_property_grouping_tables

DETECTION_VERSION = "7i54.v1"

LAYER_RECORD_EQUIVALENCE = "record_equivalence"
LAYER_PROPERTY_VARIANT = "property_variant"
LAYER_PROJECT_CLUSTER = "project_cluster"
LAYER_RUN_MANIFEST = "run_manifest"

CLASS_CONFIRMED_SOURCE = "confirmed_source_identity"
CLASS_OBSERVABLE_EQUIVALENCE = "observable_equivalence"
CLASS_PROBABLE_DUPLICATE = "probable_duplicate"
CLASS_SAME_PROJECT_VARIANT = "same_project_variant"
CLASS_AMBIGUOUS = "ambiguous"
CLASS_DISTINCT = "distinct"

_PROPERTY_TYPE_MAP = {
    "flat": "apartment",
    "apartment": "apartment",
    "builder floor": "builder_floor",
    "independent house": "house",
    "house": "house",
    "villa": "villa",
    "penthouse": "penthouse",
    "studio": "studio",
    "plot": "plot",
    "residential plot": "plot",
}


def _norm_text(value: Optional[str]) -> Optional[str]:
    if not value or not isinstance(value, str):
        return None
    cleaned = re.sub(r"\s+", " ", value).strip().lower()
    return cleaned or None


def _norm_property_type(value: Optional[str]) -> Optional[str]:
    low = _norm_text(value)
    if not low:
        return None
    return _PROPERTY_TYPE_MAP.get(low, low)


def _norm_config(value: Optional[str]) -> Optional[str]:
    low = _norm_text(value)
    if not low:
        return None
    return re.sub(r"[-–—\u2011]+", " ", low).strip()


def _to_decimal(value: Any) -> Optional[Decimal]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _area_match(a: Optional[Decimal], b: Optional[Decimal], tol: Decimal = Decimal("0.02")) -> bool:
    if a is None or b is None or a <= 0 or b <= 0:
        return False
    return abs(a - b) / max(a, b) <= tol


def _price_match(a: Optional[Decimal], b: Optional[Decimal], tol: Decimal = Decimal("0.05")) -> bool:
    if a is None or b is None or a <= 0 or b <= 0:
        return False
    return abs(a - b) / max(a, b) <= tol


@dataclass(frozen=True)
class PropertyIdentityRecord:
    """Provider-independent normalized identity record for duplicate & grouping analysis."""

    internal_id: int
    source_name: Optional[str] = None
    source_record_id: Optional[str] = None
    record_kind: str = "property"
    city: Optional[str] = None
    locality: Optional[str] = None
    sub_locality: Optional[str] = None
    project_name: Optional[str] = None
    project_conflicting: bool = False
    property_type: Optional[str] = None
    configuration: Optional[str] = None
    listing_price: Optional[Decimal] = None
    price_conflict_status: Optional[str] = None
    normalized_title: Optional[str] = None
    description_raw: Optional[str] = None
    description_hash: Optional[str] = None
    raw_location_norm: Optional[str] = None
    bathrooms: Optional[int] = None
    bathrooms_min: bool = False
    balconies: Optional[int] = None
    balconies_min: bool = False
    furnishing: Optional[str] = None
    floor_number: Optional[int] = None
    total_floors: Optional[int] = None
    floor_category: Optional[str] = None
    carpet_area_sqft: Optional[Decimal] = None
    super_area_sqft: Optional[Decimal] = None
    parking_count: Optional[int] = None
    parking_type: Optional[str] = None
    facing: Optional[str] = None
    ownership: Optional[str] = None
    transaction_type: Optional[str] = None
    historical_possession_status: Optional[str] = None
    source_url: Optional[str] = None
    completeness_score: int = 0
    valid_provenance_count: int = 0


def identity_from_property_and_enrichment(
    prop: Property,
    enrichment: Optional[PropertyEnrichment] = None,
) -> PropertyIdentityRecord:
    """Build a provider-independent identity record from ORM Property + optional PropertyEnrichment."""
    prov: dict[str, str] = (enrichment.field_provenance or {}) if enrichment else {}

    def _valid(field_key: str, val: Any) -> Any:
        if enrichment is None:
            return None
        return val if prov.get(field_key) == PROVENANCE_VALID else None

    city = _norm_text(_valid("city", enrichment.city) if enrichment else prop.location)
    locality = _norm_text(_valid("locality", enrichment.locality)) if enrichment else None
    sub_locality = _norm_text(_valid("sub_locality", enrichment.sub_locality)) if enrichment else None
    project_conflicting = bool(enrichment and prov.get("project_name") == "CONFLICTING")
    project_name = _norm_text(_valid("project_name", enrichment.project_name_normalized)) if enrichment else _norm_text(prop.project_name)
    bathrooms = _valid("bathrooms", enrichment.bathrooms) if enrichment else None
    bathrooms_min = bool(enrichment.bathrooms_min) if enrichment and bathrooms is not None else False
    balconies = _valid("balconies", enrichment.balconies) if enrichment else None
    balconies_min = bool(enrichment.balconies_min) if enrichment and balconies is not None else False
    furnishing = _valid("furnishing", enrichment.furnishing) if enrichment else None
    floor_ok = enrichment is not None and prov.get("floor") == PROVENANCE_VALID
    floor_number = enrichment.floor_number if floor_ok else None
    total_floors = enrichment.total_floors if floor_ok else None
    floor_category = enrichment.floor_category if floor_ok else None
    carpet_sqft = _to_decimal(_valid("carpet_area", enrichment.carpet_area_sqft)) if enrichment else None
    super_sqft = _to_decimal(_valid("super_area", enrichment.super_area_sqft)) if enrichment else None
    parking_ok = enrichment is not None and prov.get("parking") == PROVENANCE_VALID
    parking_count = enrichment.parking_count if parking_ok else None
    parking_type = enrichment.parking_type if parking_ok else None
    facing = _valid("facing", enrichment.facing) if enrichment else None
    ownership = _valid("ownership", enrichment.ownership) if enrichment else None
    transaction_type = _valid("transaction_type", enrichment.transaction_type) if enrichment else None
    possession = _valid("historical_possession_status", enrichment.historical_possession_status) if enrichment else None
    norm_title = _norm_text(_valid("normalized_title", enrichment.normalized_title)) if enrichment else None

    desc_str = prop.description if isinstance(prop.description, str) else None
    desc_hash = hashlib.sha256(desc_str.encode("utf-8")).hexdigest()[:24] if desc_str is not None else None

    populated = [
        city,
        locality,
        project_name,
        bathrooms,
        balconies,
        furnishing,
        floor_number,
        carpet_sqft,
        super_sqft,
        parking_type,
        facing,
        ownership,
        transaction_type,
    ]
    completeness = sum(1 for v in populated if v is not None)
    valid_prov_count = sum(1 for v in prov.values() if v == PROVENANCE_VALID)

    return PropertyIdentityRecord(
        internal_id=prop.property_id,
        source_name=_norm_text(prop.source_name),
        source_record_id=str(prop.source_record_id).strip() if prop.source_record_id is not None else None,
        record_kind="property",
        city=city,
        locality=locality,
        sub_locality=sub_locality,
        project_name=project_name,
        project_conflicting=project_conflicting,
        property_type=_norm_property_type(prop.property_type),
        configuration=_norm_config(prop.configuration),
        listing_price=_to_decimal(prop.listing_price),
        price_conflict_status=enrichment.price_conflict_status if enrichment else None,
        normalized_title=norm_title,
        description_raw=desc_str,
        description_hash=desc_hash,
        raw_location_norm=_norm_text(prop.location),
        bathrooms=bathrooms,
        bathrooms_min=bathrooms_min,
        balconies=balconies,
        balconies_min=balconies_min,
        furnishing=furnishing,
        floor_number=floor_number,
        total_floors=total_floors,
        floor_category=floor_category,
        carpet_area_sqft=carpet_sqft,
        super_area_sqft=super_sqft,
        parking_count=parking_count,
        parking_type=parking_type,
        facing=facing,
        ownership=ownership,
        transaction_type=transaction_type,
        historical_possession_status=possession,
        source_url=prop.source_url,
        completeness_score=completeness,
        valid_provenance_count=valid_prov_count,
    )


def identity_from_normalized_listing(
    listing: Any,
    *,
    internal_id: int = 0,
) -> PropertyIdentityRecord:
    """Adapter for future live NormalizedProperty listings (99acres, Magicbricks, NoBroker, Square Yards, Housing.com)."""
    ref = getattr(listing, "ref", None)
    source = _norm_text(getattr(ref, "source", None))
    ext_id = getattr(ref, "external_id", None)
    kind = str(getattr(ref, "kind", "property"))
    bedrooms = getattr(listing, "bedrooms", None)
    config = f"{bedrooms} bhk" if isinstance(bedrooms, int) and bedrooms > 0 else None
    carpet = _to_decimal(getattr(listing, "carpet_sqft", None))
    super_area = _to_decimal(getattr(listing, "super_builtup_sqft", None) or getattr(listing, "builtup_sqft", None))
    price = _to_decimal(getattr(listing, "price", None))
    title = _norm_text(getattr(listing, "title", None))
    city = _norm_text(getattr(listing, "city", None))
    locality = _norm_text(getattr(listing, "locality", None))
    prop_type = _norm_property_type(getattr(listing, "property_type", None))

    populated = [city, locality, prop_type, config, price, carpet, super_area, title]
    return PropertyIdentityRecord(
        internal_id=internal_id,
        source_name=source,
        source_record_id=str(ext_id).strip() if ext_id is not None else None,
        record_kind=kind,
        city=city,
        locality=locality,
        property_type=prop_type,
        configuration=config,
        listing_price=price,
        normalized_title=title,
        carpet_area_sqft=carpet,
        super_area_sqft=super_area,
        source_url=getattr(listing, "url", None),
        completeness_score=sum(1 for v in populated if v is not None),
        valid_provenance_count=sum(1 for v in populated if v is not None),
    )


@dataclass(frozen=True)
class PairComparisonResult:
    classification: str
    matching_evidence: dict[str, Any] = field(default_factory=dict)
    contradictory_evidence: dict[str, Any] = field(default_factory=dict)
    compatible_for_equivalence: bool = False


def compare_identity_records(a: PropertyIdentityRecord, b: PropertyIdentityRecord) -> PairComparisonResult:
    """Deterministically compare two PropertyIdentityRecords without transitive assumptions."""
    if (
        a.source_name
        and b.source_name
        and a.source_name == b.source_name
        and a.record_kind == b.record_kind
        and a.source_record_id
        and b.source_record_id
        and a.source_record_id == b.source_record_id
    ):
        return PairComparisonResult(
            classification=CLASS_CONFIRMED_SOURCE,
            matching_evidence={"source_identity": f"{a.source_name}:{a.record_kind}:{a.source_record_id}"},
            compatible_for_equivalence=True,
        )

    # Hard geographic / type / configuration boundaries
    if a.city and b.city and a.city != b.city:
        return PairComparisonResult(
            classification=CLASS_DISTINCT,
            contradictory_evidence={"city": [a.city, b.city]},
        )
    if a.locality and b.locality and a.locality != b.locality:
        return PairComparisonResult(
            classification=CLASS_DISTINCT,
            contradictory_evidence={"locality": [a.locality, b.locality]},
        )
    if a.property_type and b.property_type and a.property_type != b.property_type:
        return PairComparisonResult(
            classification=CLASS_DISTINCT,
            contradictory_evidence={"property_type": [a.property_type, b.property_type]},
        )
    if a.configuration and b.configuration and a.configuration != b.configuration:
        return PairComparisonResult(
            classification=CLASS_DISTINCT,
            contradictory_evidence={"configuration": [a.configuration, b.configuration]},
        )
    if a.project_name and b.project_name and a.project_name != b.project_name:
        return PairComparisonResult(
            classification=CLASS_DISTINCT,
            contradictory_evidence={"project_name": [a.project_name, b.project_name]},
        )

    matching: dict[str, Any] = {}
    contradictions: dict[str, Any] = {}

    if a.city and b.city and a.city == b.city:
        matching["city"] = a.city
    if a.locality and b.locality and a.locality == b.locality:
        matching["locality"] = a.locality
    if a.project_name and b.project_name and a.project_name == b.project_name:
        matching["project_name"] = a.project_name
    if a.property_type and b.property_type and a.property_type == b.property_type:
        matching["property_type"] = a.property_type
    if a.configuration and b.configuration and a.configuration == b.configuration:
        matching["configuration"] = a.configuration
    if a.description_hash and b.description_hash and a.description_hash == b.description_hash:
        matching["description"] = "exact"
    if a.normalized_title and b.normalized_title and a.normalized_title == b.normalized_title:
        matching["title"] = a.normalized_title

    # Price evidence (unverified/conflicting price difference alone is not a hard unit contradiction)
    price_diff_only = False
    if a.listing_price is not None and b.listing_price is not None:
        if _price_match(a.listing_price, b.listing_price):
            matching["listing_price"] = str(a.listing_price)
        else:
            price_diff_only = True

    # Unit-specific comparisons (never compare carpet_area directly with super_area)
    if a.carpet_area_sqft is not None and b.carpet_area_sqft is not None:
        if _area_match(a.carpet_area_sqft, b.carpet_area_sqft):
            matching["carpet_area_sqft"] = str(a.carpet_area_sqft)
        else:
            contradictions["carpet_area_sqft"] = [str(a.carpet_area_sqft), str(b.carpet_area_sqft)]

    if a.super_area_sqft is not None and b.super_area_sqft is not None:
        if _area_match(a.super_area_sqft, b.super_area_sqft):
            matching["super_area_sqft"] = str(a.super_area_sqft)
        else:
            contradictions["super_area_sqft"] = [str(a.super_area_sqft), str(b.super_area_sqft)]

    if a.floor_number is not None and b.floor_number is not None:
        if (a.floor_number, a.total_floors, a.floor_category) == (b.floor_number, b.total_floors, b.floor_category):
            matching["floor"] = f"{a.floor_number}/{a.total_floors}"
        else:
            contradictions["floor"] = [f"{a.floor_number}/{a.total_floors}", f"{b.floor_number}/{b.total_floors}"]
    elif a.total_floors is not None and b.total_floors is not None and a.total_floors != b.total_floors:
        contradictions["total_floors"] = [a.total_floors, b.total_floors]

    if a.bathrooms is not None and b.bathrooms is not None:
        if (a.bathrooms, a.bathrooms_min) == (b.bathrooms, b.bathrooms_min):
            matching["bathrooms"] = a.bathrooms
        else:
            contradictions["bathrooms"] = [(a.bathrooms, a.bathrooms_min), (b.bathrooms, b.bathrooms_min)]

    if a.balconies is not None and b.balconies is not None:
        if (a.balconies, a.balconies_min) == (b.balconies, b.balconies_min):
            matching["balconies"] = a.balconies
        else:
            contradictions["balconies"] = [(a.balconies, a.balconies_min), (b.balconies, b.balconies_min)]

    for attr_name in ("furnishing", "facing", "ownership", "transaction_type", "historical_possession_status"):
        va = getattr(a, attr_name)
        vb = getattr(b, attr_name)
        if va is not None and vb is not None:
            if va == vb:
                matching[attr_name] = va
            else:
                contradictions[attr_name] = [va, vb]

    if a.parking_type is not None and b.parking_type is not None:
        if (a.parking_count, a.parking_type) == (b.parking_count, b.parking_type):
            matching["parking"] = f"{a.parking_count} {a.parking_type}"
        else:
            contradictions["parking"] = [f"{a.parking_count} {a.parking_type}", f"{b.parking_count} {b.parking_type}"]

    if contradictions:
        if "project_name" in matching or "description" in matching:
            return PairComparisonResult(
                classification=CLASS_SAME_PROJECT_VARIANT,
                matching_evidence=matching,
                contradictory_evidence=contradictions,
                compatible_for_equivalence=False,
            )
        return PairComparisonResult(
            classification=CLASS_DISTINCT,
            matching_evidence=matching,
            contradictory_evidence=contradictions,
            compatible_for_equivalence=False,
        )

    # Zero unit contradictions
    if (
        "description" in matching
        and "city" in matching
        and "property_type" in matching
        and "configuration" in matching
        and "listing_price" in matching
    ):
        return PairComparisonResult(
            classification=CLASS_OBSERVABLE_EQUIVALENCE,
            matching_evidence=matching,
            compatible_for_equivalence=True,
        )

    # Probable duplicate requires strong geography + non-conflicting project + matching area (and not price-only conflict)
    has_area_match = "carpet_area_sqft" in matching or "super_area_sqft" in matching
    has_strong_geo_proj = (
        "city" in matching
        and ("project_name" in matching or "locality" in matching)
        and not (a.project_conflicting or b.project_conflicting)
    )
    if has_strong_geo_proj and has_area_match and not price_diff_only and (
        "listing_price" in matching or "title" in matching
    ):
        return PairComparisonResult(
            classification=CLASS_PROBABLE_DUPLICATE,
            matching_evidence=matching,
            compatible_for_equivalence=True,
        )

    if "city" in matching and "property_type" in matching and "configuration" in matching:
        return PairComparisonResult(
            classification=CLASS_AMBIGUOUS,
            matching_evidence=matching,
            contradictory_evidence={"price_diff_only": True} if price_diff_only else {},
            compatible_for_equivalence=False,
        )

    return PairComparisonResult(
        classification=CLASS_DISTINCT,
        matching_evidence=matching,
        compatible_for_equivalence=False,
    )


def select_representative(records: Sequence[PropertyIdentityRecord]) -> PropertyIdentityRecord:
    """Select deterministic representative using completeness, valid provenance count, and stable tie-breakers."""
    return min(
        records,
        key=lambda r: (
            -r.completeness_score,
            -r.valid_provenance_count,
            r.source_record_id or "",
            r.internal_id,
        ),
    )


def _group_fingerprint(layer: str, classification: str, member_ids: Sequence[int], evidence: Mapping[str, Any]) -> str:
    payload = {
        "layer": layer,
        "classification": classification,
        "members": sorted(member_ids),
        "evidence": evidence,
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class PlannedGroup:
    group_key: str
    group_layer: str
    classification: str
    representative_property_id: int
    member_ids: list[int]
    matching_evidence: dict[str, Any]
    contradictory_evidence: dict[str, Any]
    input_fingerprint: str


def build_grouping_plan(
    records: Sequence[PropertyIdentityRecord],
) -> tuple[list[PlannedGroup], dict[str, int]]:
    """Build deterministic record-equivalence, property-variant, and project-cluster groups."""
    ordered = sorted(
        records,
        key=lambda r: (-r.completeness_score, -r.valid_provenance_count, r.internal_id),
    )
    by_id = {r.internal_id: r for r in ordered}

    # 1. Baseline audit reproduction + candidate blocking
    baseline_blocks: dict[tuple[Any, ...], list[PropertyIdentityRecord]] = defaultdict(list)
    project_blocks: dict[tuple[Any, ...], list[PropertyIdentityRecord]] = defaultdict(list)
    locality_area_blocks: dict[tuple[Any, ...], list[PropertyIdentityRecord]] = defaultdict(list)

    for r in ordered:
        bkey = (
            r.raw_location_norm,
            r.property_type,
            r.configuration,
            str(r.listing_price) if r.listing_price is not None else None,
            r.description_hash,
        )
        baseline_blocks[bkey].append(r)

        if r.city and r.project_name and not r.project_conflicting:
            pkey = (r.city, r.project_name, r.property_type, r.configuration)
            project_blocks[pkey].append(r)

        area_bucket = None
        if r.super_area_sqft is not None:
            area_bucket = ("super", int(round(float(r.super_area_sqft) / 25.0) * 25))
        elif r.carpet_area_sqft is not None:
            area_bucket = ("carpet", int(round(float(r.carpet_area_sqft) / 25.0) * 25))
        if r.city and r.locality and area_bucket is not None:
            lkey = (r.city, r.locality, r.property_type, r.configuration, area_bucket)
            locality_area_blocks[lkey].append(r)

    baseline_dup_groups = [grp for grp in baseline_blocks.values() if len(grp) > 1]
    baseline_total_rows = sum(len(g) for g in baseline_dup_groups)
    baseline_extra_rows = baseline_total_rows - len(baseline_dup_groups)

    # Track record-equivalence assignment (each property belongs to at most one equivalence group)
    assigned_eq: set[int] = set()
    planned_groups: list[PlannedGroup] = []
    candidate_comparisons = 0
    baseline_identical = 0
    baseline_varying = 0

    def _cluster_block(block: Sequence[PropertyIdentityRecord], *, from_baseline: bool = False) -> None:
        nonlocal candidate_comparisons, baseline_identical, baseline_varying
        # Non-transitive complete-linkage clustering
        clusters: list[tuple[str, list[PropertyIdentityRecord], dict[str, Any]]] = []
        block_has_variation = False

        for rec in block:
            if rec.internal_id in assigned_eq:
                continue
            placed = False
            for idx, (c_class, members, m_ev) in enumerate(clusters):
                all_ok = True
                pair_classes: list[str] = []
                for m in members:
                    candidate_comparisons += 1
                    cmp_res = compare_identity_records(m, rec)
                    if not cmp_res.compatible_for_equivalence:
                        all_ok = False
                        if cmp_res.contradictory_evidence:
                            block_has_variation = True
                        break
                    pair_classes.append(cmp_res.classification)
                if all_ok:
                    members.append(rec)
                    # Upgrade or keep strictness
                    if CLASS_PROBABLE_DUPLICATE in pair_classes and c_class == CLASS_OBSERVABLE_EQUIVALENCE:
                        clusters[idx] = (CLASS_PROBABLE_DUPLICATE, members, m_ev)
                    placed = True
                    break
            if not placed:
                clusters.append((CLASS_OBSERVABLE_EQUIVALENCE, [rec], {}))

        if from_baseline:
            if block_has_variation or len(clusters) > 1:
                baseline_varying += 1
            else:
                baseline_identical += 1

        for c_class, members, _ in clusters:
            if len(members) > 1:
                rep = select_representative(members)
                mids = sorted(m.internal_id for m in members)
                for mid in mids:
                    assigned_eq.add(mid)
                # Confirm classification using representative vs first non-rep
                rep_cmp = compare_identity_records(rep, [m for m in members if m.internal_id != rep.internal_id][0])
                final_class = rep_cmp.classification if rep_cmp.compatible_for_equivalence else c_class
                gkey_raw = f"eq:{final_class}:{','.join(str(x) for x in mids)}"
                gkey = hashlib.sha256(gkey_raw.encode("utf-8")).hexdigest()[:40]
                planned_groups.append(
                    PlannedGroup(
                        group_key=gkey,
                        group_layer=LAYER_RECORD_EQUIVALENCE,
                        classification=final_class,
                        representative_property_id=rep.internal_id,
                        member_ids=mids,
                        matching_evidence=rep_cmp.matching_evidence,
                        contradictory_evidence={},
                        input_fingerprint=_group_fingerprint(
                            LAYER_RECORD_EQUIVALENCE, final_class, mids, rep_cmp.matching_evidence
                        ),
                    )
                )

    for grp in baseline_dup_groups:
        _cluster_block(grp, from_baseline=True)

    for grp in project_blocks.values():
        if len(grp) > 1:
            _cluster_block(grp, from_baseline=False)

    for grp in locality_area_blocks.values():
        if len(grp) > 1:
            _cluster_block(grp, from_baseline=False)

    # 2. Project-level clusters & same-project property variant groups
    project_clusters: dict[tuple[str, str], list[PropertyIdentityRecord]] = defaultdict(list)
    for r in ordered:
        if r.city and r.project_name and not r.project_conflicting:
            project_clusters[(r.city, r.project_name)].append(r)

    variant_groups_count = 0
    project_clusters_count = 0
    for (city, proj), members in sorted(project_clusters.items()):
        if len(members) < 2:
            continue
        rep = select_representative(members)
        mids = sorted(m.internal_id for m in members)
        gkey_proj = hashlib.sha256(f"proj:{city}:{proj}".encode("utf-8")).hexdigest()[:40]
        planned_groups.append(
            PlannedGroup(
                group_key=gkey_proj,
                group_layer=LAYER_PROJECT_CLUSTER,
                classification="project_cluster",
                representative_property_id=rep.internal_id,
                member_ids=mids,
                matching_evidence={"city": city, "project_name": proj},
                contradictory_evidence={},
                input_fingerprint=_group_fingerprint(
                    LAYER_PROJECT_CLUSTER, "project_cluster", mids, {"city": city, "project_name": proj}
                ),
            )
        )
        project_clusters_count += 1

        # Check if this project has distinct unit-specific variants (among representatives of eq groups + ungrouped)
        variant_reps: list[PropertyIdentityRecord] = []
        seen_eq_rep: set[int] = set()
        for m in members:
            if m.internal_id not in assigned_eq:
                variant_reps.append(m)
            else:
                # Keep one per equivalence group
                variant_reps.append(m)
        # Check pairwise against rep to detect unit variants
        has_variant = False
        diff_attrs: set[str] = set()
        for m in members:
            if m.internal_id == rep.internal_id:
                continue
            cmp_res = compare_identity_records(rep, m)
            if cmp_res.classification in (CLASS_SAME_PROJECT_VARIANT, CLASS_DISTINCT) and cmp_res.contradictory_evidence:
                has_variant = True
                diff_attrs.update(cmp_res.contradictory_evidence.keys())
        if has_variant:
            gkey_var = hashlib.sha256(f"var:{city}:{proj}".encode("utf-8")).hexdigest()[:40]
            planned_groups.append(
                PlannedGroup(
                    group_key=gkey_var,
                    group_layer=LAYER_PROPERTY_VARIANT,
                    classification=CLASS_SAME_PROJECT_VARIANT,
                    representative_property_id=rep.internal_id,
                    member_ids=mids,
                    matching_evidence={"city": city, "project_name": proj},
                    contradictory_evidence={"varying_attributes": sorted(diff_attrs)},
                    input_fingerprint=_group_fingerprint(
                        LAYER_PROPERTY_VARIANT,
                        CLASS_SAME_PROJECT_VARIANT,
                        mids,
                        {"city": city, "project_name": proj, "varying": sorted(diff_attrs)},
                    ),
                )
            )
            variant_groups_count += 1

    stats = {
        "baseline_candidate_groups": len(baseline_dup_groups),
        "baseline_total_rows": baseline_total_rows,
        "baseline_extra_rows": baseline_extra_rows,
        "baseline_identical_groups": baseline_identical,
        "baseline_varying_groups": baseline_varying,
        "candidate_comparisons": candidate_comparisons,
        "project_clusters": project_clusters_count,
        "variant_groups": variant_groups_count,
    }
    return planned_groups, stats


@dataclass
class DuplicateDetectionReport:
    database_url: str
    detection_version: str
    enrichment_version: str
    dry_run: bool
    rebuild: bool
    include_synthetic: bool
    total_eligible_records: int = 0
    enriched_records_found: int = 0
    missing_enrichment_records: int = 0
    candidate_groups: int = 0
    candidate_comparisons: int = 0
    observable_equivalence_groups: int = 0
    probable_duplicate_groups: int = 0
    confirmed_source_groups: int = 0
    property_variant_groups: int = 0
    project_cluster_groups: int = 0
    distinct_ungrouped_records: int = 0
    groups_inserted: int = 0
    groups_updated: int = 0
    groups_skipped: int = 0
    stale_groups_removed: int = 0
    elapsed_seconds: float = 0.0
    baseline_stats: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        throughput = (
            round(self.total_eligible_records / self.elapsed_seconds, 2)
            if self.elapsed_seconds > 0
            else 0.0
        )
        return {
            "database_url": self.database_url,
            "detection_version": self.detection_version,
            "enrichment_version": self.enrichment_version,
            "dry_run": self.dry_run,
            "rebuild": self.rebuild,
            "include_synthetic": self.include_synthetic,
            "total_eligible_records": self.total_eligible_records,
            "enriched_records_found": self.enriched_records_found,
            "missing_enrichment_records": self.missing_enrichment_records,
            "candidate_groups": self.candidate_groups,
            "candidate_comparisons": self.candidate_comparisons,
            "observable_equivalence_groups": self.observable_equivalence_groups,
            "probable_duplicate_groups": self.probable_duplicate_groups,
            "confirmed_source_groups": self.confirmed_source_groups,
            "property_variant_groups": self.property_variant_groups,
            "project_cluster_groups": self.project_cluster_groups,
            "distinct_ungrouped_records": self.distinct_ungrouped_records,
            "groups_inserted": self.groups_inserted,
            "groups_updated": self.groups_updated,
            "groups_skipped": self.groups_skipped,
            "stale_groups_removed": self.stale_groups_removed,
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "records_per_second": throughput,
            "baseline_stats": dict(self.baseline_stats),
        }


def get_active_groups_for_properties(
    session: Session,
    property_ids: Sequence[int],
    *,
    detection_version: str = DETECTION_VERSION,
    enrichment_version: str = EXTRACTION_VERSION,
    group_layer: Optional[str] = None,
) -> dict[int, list[dict[str, Any]]]:
    """Safely retrieve active group memberships; returns empty map if grouping tables do not exist."""
    if not property_ids:
        return {}
    bind = session.get_bind()
    if bind is not None:
        tables = set(inspect(bind).get_table_names())
        if "property_groups" not in tables or "property_group_members" not in tables:
            return {}

    stmt = (
        select(PropertyGroupMember, PropertyGroup)
        .join(PropertyGroup, PropertyGroup.group_id == PropertyGroupMember.group_id)
        .where(
            PropertyGroupMember.property_id.in_(list(property_ids)),
            PropertyGroup.detection_version == detection_version,
            PropertyGroup.enrichment_version == enrichment_version,
        )
    )
    if group_layer:
        stmt = stmt.where(PropertyGroup.group_layer == group_layer)

    out: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for member, grp in session.execute(stmt).all():
        out[member.property_id].append(
            {
                "group_id": grp.group_id,
                "group_key": grp.group_key,
                "group_layer": grp.group_layer,
                "classification": grp.classification,
                "representative_property_id": grp.representative_property_id,
                "is_representative": member.is_representative,
                "member_count": grp.member_count,
            }
        )
    return dict(out)


def _compute_dataset_input_fingerprint(
    session: Session,
    *,
    enrichment_version: str,
    include_synthetic: bool,
    limit: Optional[int],
) -> tuple[str, int, int, int]:
    """Compute a deterministic fingerprint over all eligible properties and active enrichments."""
    stmt = (
        select(
            Property.property_id,
            Property.source_name,
            Property.source_record_id,
            Property.project_name,
            Property.location,
            Property.property_type,
            Property.configuration,
            Property.listing_price,
            Property.description,
            PropertyEnrichment.source_fingerprint,
        )
        .outerjoin(
            PropertyEnrichment,
            (PropertyEnrichment.property_id == Property.property_id)
            & (PropertyEnrichment.extraction_version == enrichment_version),
        )
        .order_by(Property.property_id.asc())
    )
    if not include_synthetic:
        stmt = stmt.where(
            (Property.source_name.is_(None))
            | (~Property.source_name.in_(SYNTHETIC_SOURCE_NAMES))
        )
    if limit is not None:
        stmt = stmt.limit(limit)

    h = hashlib.sha256()
    eligible = 0
    enriched = 0
    missing_enr = 0
    for row in session.execute(stmt).all():
        eligible += 1
        if row.source_fingerprint is not None:
            enriched += 1
        else:
            missing_enr += 1
        desc_h = hashlib.sha256(row.description.encode("utf-8")).hexdigest()[:16] if isinstance(row.description, str) else ""
        line = "|".join(
            [
                str(row.property_id),
                str(row.source_name or ""),
                str(row.source_record_id or ""),
                str(row.project_name or ""),
                str(row.location or ""),
                str(row.property_type or ""),
                str(row.configuration or ""),
                str(row.listing_price if row.listing_price is not None else ""),
                desc_h,
                str(row.source_fingerprint or ""),
            ]
        )
        h.update(line.encode("utf-8"))
        h.update(b"\n")
    return h.hexdigest(), eligible, enriched, missing_enr


def run_duplicate_detection(
    database_url: str,
    *,
    execute: bool = False,
    batch_size: int = 1000,
    limit: Optional[int] = None,
    rebuild: bool = False,
    detection_version: str = DETECTION_VERSION,
    enrichment_version: str = EXTRACTION_VERSION,
    include_synthetic: bool = False,
    allow_arbitrary_db: bool = False,
) -> DuplicateDetectionReport:
    """Run deterministic duplicate detection and property grouping against a disposable database."""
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
            ensure_property_grouping_tables(engine)

        SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        report = DuplicateDetectionReport(
            database_url=database_url,
            detection_version=detection_version,
            enrichment_version=enrichment_version,
            dry_run=dry_run,
            rebuild=rebuild,
            include_synthetic=include_synthetic,
        )

        tables = set(inspect(engine).get_table_names())
        has_enrichments = "property_enrichments" in tables
        has_groups_table = "property_groups" in tables and "property_group_members" in tables

        manifest_key = f"manifest:{detection_version}:{enrichment_version}:{int(include_synthetic)}"
        dataset_fp: Optional[str] = None
        if has_enrichments:
            with SessionFactory() as read_session:
                dataset_fp, fp_eligible, fp_enriched, fp_missing = _compute_dataset_input_fingerprint(
                    read_session,
                    enrichment_version=enrichment_version,
                    include_synthetic=include_synthetic,
                    limit=limit,
                )

        if not rebuild and limit is None and has_groups_table and dataset_fp is not None:
            with SessionFactory() as read_session:
                manifest = read_session.scalars(
                    select(PropertyGroup).where(
                        PropertyGroup.group_layer == LAYER_RUN_MANIFEST,
                        PropertyGroup.group_key == manifest_key,
                        PropertyGroup.detection_version == detection_version,
                        PropertyGroup.enrichment_version == enrichment_version,
                    )
                ).first()
                if manifest is not None and manifest.input_fingerprint == dataset_fp:
                    existing_non_manifest = list(
                        read_session.scalars(
                            select(PropertyGroup).where(
                                PropertyGroup.group_layer != LAYER_RUN_MANIFEST,
                                PropertyGroup.detection_version == detection_version,
                                PropertyGroup.enrichment_version == enrichment_version,
                            )
                        ).all()
                    )
                    member_rows_total = sum(g.member_count for g in existing_non_manifest)
                    actual_member_count = read_session.query(PropertyGroupMember).filter(
                        PropertyGroupMember.detection_version == detection_version,
                        PropertyGroupMember.enrichment_version == enrichment_version,
                    ).count()
                    if len(existing_non_manifest) == manifest.member_count and actual_member_count == member_rows_total:
                        report.total_eligible_records = fp_eligible
                        report.enriched_records_found = fp_enriched
                        report.missing_enrichment_records = fp_missing
                        eq_members_seen = 0
                        for g in existing_non_manifest:
                            if g.group_layer == LAYER_RECORD_EQUIVALENCE:
                                report.candidate_groups += 1
                                eq_members_seen += g.member_count
                                if g.classification == CLASS_OBSERVABLE_EQUIVALENCE:
                                    report.observable_equivalence_groups += 1
                                elif g.classification == CLASS_PROBABLE_DUPLICATE:
                                    report.probable_duplicate_groups += 1
                                elif g.classification == CLASS_CONFIRMED_SOURCE:
                                    report.confirmed_source_groups += 1
                            elif g.group_layer == LAYER_PROPERTY_VARIANT:
                                report.property_variant_groups += 1
                            elif g.group_layer == LAYER_PROJECT_CLUSTER:
                                report.project_cluster_groups += 1
                        report.distinct_ungrouped_records = report.total_eligible_records - eq_members_seen
                        report.groups_skipped = len(existing_non_manifest)
                        report.elapsed_seconds = time.perf_counter() - started
                        return report

        records: list[PropertyIdentityRecord] = []
        with SessionFactory() as read_session:
            stmt = select(Property)
            if not include_synthetic:
                stmt = stmt.where(
                    (Property.source_name.is_(None))
                    | (~Property.source_name.in_(SYNTHETIC_SOURCE_NAMES))
                )
            stmt = stmt.order_by(Property.property_id.asc())
            if limit is not None:
                stmt = stmt.limit(limit)
            props = list(read_session.scalars(stmt).all())
            report.total_eligible_records = len(props)

            enrichment_map: dict[int, PropertyEnrichment] = {}
            if has_enrichments and props:
                e_rows = read_session.scalars(
                    select(PropertyEnrichment).where(
                        PropertyEnrichment.extraction_version == enrichment_version
                    )
                ).all()
                enrichment_map = {e.property_id: e for e in e_rows}

            for p in props:
                enr = enrichment_map.get(p.property_id)
                if enr is not None:
                    report.enriched_records_found += 1
                else:
                    report.missing_enrichment_records += 1
                records.append(identity_from_property_and_enrichment(p, enr))

        planned, b_stats = build_grouping_plan(records)
        report.baseline_stats = b_stats
        report.candidate_comparisons = b_stats["candidate_comparisons"]

        eq_member_ids: set[int] = set()
        for g in planned:
            if g.group_layer == LAYER_RECORD_EQUIVALENCE:
                report.candidate_groups += 1
                eq_member_ids.update(g.member_ids)
                if g.classification == CLASS_OBSERVABLE_EQUIVALENCE:
                    report.observable_equivalence_groups += 1
                elif g.classification == CLASS_PROBABLE_DUPLICATE:
                    report.probable_duplicate_groups += 1
                elif g.classification == CLASS_CONFIRMED_SOURCE:
                    report.confirmed_source_groups += 1
            elif g.group_layer == LAYER_PROPERTY_VARIANT:
                report.property_variant_groups += 1
            elif g.group_layer == LAYER_PROJECT_CLUSTER:
                report.project_cluster_groups += 1

        report.distinct_ungrouped_records = report.total_eligible_records - len(eq_member_ids)

        if dry_run:
            existing_fps: dict[tuple[str, str], str] = {}
            if has_groups_table:
                with SessionFactory() as read_session:
                    for g in read_session.scalars(
                        select(PropertyGroup).where(
                            PropertyGroup.group_layer != LAYER_RUN_MANIFEST,
                            PropertyGroup.detection_version == detection_version,
                            PropertyGroup.enrichment_version == enrichment_version,
                        )
                    ).all():
                        existing_fps[(g.group_layer, g.group_key)] = g.input_fingerprint

            planned_keys = {(g.group_layer, g.group_key) for g in planned}
            report.stale_groups_removed = (
                sum(1 for k in existing_fps if k not in planned_keys) if limit is None else 0
            )
            for g in planned:
                k = (g.group_layer, g.group_key)
                if k not in existing_fps:
                    report.groups_inserted += 1
                elif rebuild or existing_fps[k] != g.input_fingerprint:
                    report.groups_updated += 1
                else:
                    report.groups_skipped += 1

            report.elapsed_seconds = time.perf_counter() - started
            return report

        now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
        with SessionFactory() as write_session:
            with write_session.begin():
                if rebuild:
                    existing_groups = list(
                        write_session.scalars(
                            select(PropertyGroup).where(
                                PropertyGroup.detection_version == detection_version,
                                PropertyGroup.enrichment_version == enrichment_version,
                            )
                        ).all()
                    )
                    if existing_groups:
                        write_session.execute(
                            delete(PropertyGroup).where(
                                PropertyGroup.detection_version == detection_version,
                                PropertyGroup.enrichment_version == enrichment_version,
                            )
                        )
                        write_session.flush()
                    existing_map: dict[tuple[str, str], PropertyGroup] = {}
                else:
                    existing_groups = list(
                        write_session.scalars(
                            select(PropertyGroup).where(
                                PropertyGroup.group_layer != LAYER_RUN_MANIFEST,
                                PropertyGroup.detection_version == detection_version,
                                PropertyGroup.enrichment_version == enrichment_version,
                            )
                        ).all()
                    )
                    existing_map = {(g.group_layer, g.group_key): g for g in existing_groups}

                planned_keys = {(g.group_layer, g.group_key) for g in planned}
                stale_ids = (
                    [g.group_id for k, g in existing_map.items() if k not in planned_keys]
                    if limit is None
                    else []
                )
                if stale_ids:
                    for i in range(0, len(stale_ids), batch_size):
                        chunk = stale_ids[i : i + batch_size]
                        write_session.execute(
                            delete(PropertyGroup).where(PropertyGroup.group_id.in_(chunk))
                        )
                    report.stale_groups_removed = len(stale_ids)

                to_insert: list[tuple[PlannedGroup, PropertyGroup]] = []
                for g in planned:
                    k = (g.group_layer, g.group_key)
                    existing = existing_map.get(k)
                    if existing is None:
                        orm_g = PropertyGroup(
                            group_key=g.group_key,
                            group_layer=g.group_layer,
                            classification=g.classification,
                            representative_property_id=g.representative_property_id,
                            member_count=len(g.member_ids),
                            matching_evidence=g.matching_evidence,
                            contradictory_evidence=g.contradictory_evidence,
                            detection_version=detection_version,
                            enrichment_version=enrichment_version,
                            input_fingerprint=g.input_fingerprint,
                            analyzed_at=now_dt,
                        )
                        write_session.add(orm_g)
                        to_insert.append((g, orm_g))
                        report.groups_inserted += 1
                    elif existing.input_fingerprint != g.input_fingerprint:
                        existing.classification = g.classification
                        existing.representative_property_id = g.representative_property_id
                        existing.member_count = len(g.member_ids)
                        existing.matching_evidence = g.matching_evidence
                        existing.contradictory_evidence = g.contradictory_evidence
                        existing.input_fingerprint = g.input_fingerprint
                        existing.analyzed_at = now_dt
                        write_session.execute(
                            delete(PropertyGroupMember).where(
                                PropertyGroupMember.group_id == existing.group_id
                            )
                        )
                        to_insert.append((g, existing))
                        report.groups_updated += 1
                    else:
                        report.groups_skipped += 1

                write_session.flush()
                member_rows: list[dict[str, Any]] = []
                for g, orm_g in to_insert:
                    for mid in g.member_ids:
                        member_rows.append(
                            {
                                "group_id": orm_g.group_id,
                                "property_id": mid,
                                "is_representative": (mid == g.representative_property_id),
                                "member_role": "representative" if mid == g.representative_property_id else "member",
                                "detection_version": detection_version,
                                "enrichment_version": enrichment_version,
                            }
                        )
                if member_rows:
                    for i in range(0, len(member_rows), batch_size * 5):
                        write_session.bulk_insert_mappings(
                            PropertyGroupMember, member_rows[i : i + batch_size * 5]
                        )

                if limit is None and dataset_fp is not None:
                    existing_manifest = write_session.scalars(
                        select(PropertyGroup).where(
                            PropertyGroup.group_layer == LAYER_RUN_MANIFEST,
                            PropertyGroup.group_key == manifest_key,
                            PropertyGroup.detection_version == detection_version,
                            PropertyGroup.enrichment_version == enrichment_version,
                        )
                    ).first()
                    if existing_manifest is None:
                        write_session.add(
                            PropertyGroup(
                                group_key=manifest_key,
                                group_layer=LAYER_RUN_MANIFEST,
                                classification="run_manifest",
                                representative_property_id=None,
                                member_count=len(planned),
                                matching_evidence={"total_eligible_records": report.total_eligible_records},
                                contradictory_evidence={},
                                detection_version=detection_version,
                                enrichment_version=enrichment_version,
                                input_fingerprint=dataset_fp,
                                analyzed_at=now_dt,
                            )
                        )
                    else:
                        existing_manifest.member_count = len(planned)
                        existing_manifest.matching_evidence = {"total_eligible_records": report.total_eligible_records}
                        existing_manifest.input_fingerprint = dataset_fp
                        existing_manifest.analyzed_at = now_dt

        report.elapsed_seconds = time.perf_counter() - started
        return report
    finally:
        engine.dispose()
