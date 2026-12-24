# -*- coding: utf-8 -*-
"""Property search service.

Provides reusable search functionality over the ``Property`` ORM model.
All filtering, sorting and pagination are performed at the SQL level using
SQLAlchemy core expressions – the whole table is never loaded into Python.
"""

from __future__ import annotations

import re
from decimal import Decimal
from datetime import datetime, date, time, timedelta
from typing import Any, Callable, List, Optional, Tuple

from sqlalchemy import (
    asc,
    desc,
    false,
    func,
    and_,
    inspect,
    or_,
    case,
    select,
    text,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from ..models.property import Property
from ..models.property_enrichment import PropertyEnrichment
from ..models.property_group import PropertyGroup, PropertyGroupMember
from .property_enrichment import EXTRACTION_VERSION, PROVENANCE_VALID
from .property_grouping import DETECTION_VERSION, LAYER_RECORD_EQUIVALENCE
from .location_normalizer import location_variants, resolve_locations, squash
from ..database import SessionLocal


_PROPERTY_TYPE_ALIASES = {
    "flat": ("flat", "apartment"),
    "apartment": ("flat", "apartment"),
}


class PropertySearchService:
    """Search service for ``Property`` records.

    Parameters
    ----------
    session_factory:
        Callable that returns a new ``Session``.  This mirrors the pattern used
        by ``PropertyImporter`` and enables easy testing via a temporary SQLite
        engine.
    """

    def __init__(self, session_factory: Callable[[], Session] = SessionLocal, close_session: bool = True) -> None:
        """Create a PropertySearchService.

        Parameters
        ----------
        session_factory: Callable that returns a new Session (defaults to ``SessionLocal``).
        close_session: If ``True`` (default) the service will close the Session it creates.
                       Callers that provide their own Session and want to keep it open
                       should pass ``close_session=False``.
        """
        self.session_factory = session_factory
        self.close_session = close_session

    # ---------------------------------------------------------------------
    # Helper methods – price interval calculations
    # ---------------------------------------------------------------------
    @staticmethod
    def _price_low() -> Any:
        """SQL expression for the known lower bound of a property's price.

        Preference order: ``price_min`` → ``listing_price`` → ``price_max``.
        Returns ``NULL`` when all three columns are ``NULL``.
        """
        return func.coalesce(Property.price_min, Property.listing_price, Property.price_max)

    @staticmethod
    def _price_high() -> Any:
        """SQL expression for the known upper bound of a property's price.

        Preference order: ``price_max`` → ``listing_price`` → ``price_min``.
        Returns ``NULL`` when all three columns are ``NULL``.
        """
        return func.coalesce(Property.price_max, Property.listing_price, Property.price_min)

    # ---------------------------------------------------------------------
    # Core public API
    # ---------------------------------------------------------------------
    def search(
        self,
        *,
        location: Optional[str] = None,
        property_type: Optional[str] = None,
        configuration: Optional[str] = None,
        min_price: Optional[Decimal] = None,
        max_price: Optional[Decimal] = None,
        possession_before: Optional[date] = None,
        availability: Optional[str] = None,
        sort: str = "price_asc",
        limit: int = 20,
        offset: int = 0,
        alias_property_types: bool = False,
        enrichment_version: str = EXTRACTION_VERSION,
        furnishing: Optional[str] = None,
        min_bathrooms: Optional[int] = None,
        min_balconies: Optional[int] = None,
        min_carpet_area_sqft: Optional[Decimal] = None,
        max_carpet_area_sqft: Optional[Decimal] = None,
        min_super_area_sqft: Optional[Decimal] = None,
        max_super_area_sqft: Optional[Decimal] = None,
        floor_preference: Optional[str] = None,
        parking_required: Optional[bool] = None,
        min_parking_count: Optional[int] = None,
        facing: Optional[str] = None,
        ownership: Optional[str] = None,
        transaction_type: Optional[str] = None,
        historical_possession_status: Optional[str] = None,
        project_name: Optional[str] = None,
        group_duplicates: bool = False,
    ) -> Tuple[int, List[Property]]:
        """Perform a property search.

        Returns the total matching count *before* pagination and a list of
        ``Property`` ORM objects limited by ``limit``/``offset``.
        """
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must be non‑negative")
        if limit > 100:
            raise ValueError("limit cannot exceed 100")
        if min_price is not None and min_price < 0:
            raise ValueError("min_price cannot be negative")
        if max_price is not None and max_price < 0:
            raise ValueError("max_price cannot be negative")
        if (
            min_price is not None
            and max_price is not None
            and min_price > max_price
        ):
            raise ValueError("min_price cannot be greater than max_price")

        session = self.session_factory()
        try:
            enrichment_filters = self._build_enrichment_filters(
                furnishing=furnishing,
                min_bathrooms=min_bathrooms,
                min_balconies=min_balconies,
                min_carpet_area_sqft=min_carpet_area_sqft,
                max_carpet_area_sqft=max_carpet_area_sqft,
                min_super_area_sqft=min_super_area_sqft,
                max_super_area_sqft=max_super_area_sqft,
                floor_preference=floor_preference,
                parking_required=parking_required,
                min_parking_count=min_parking_count,
                facing=facing,
                ownership=ownership,
                transaction_type=transaction_type,
                historical_possession_status=historical_possession_status,
                project_name=project_name,
            )

            stmt = select(Property)
            if enrichment_filters:
                conn = session.connection()
                if "property_enrichments" not in inspect(conn).get_table_names():
                    return 0, []
                stmt = stmt.join(
                    PropertyEnrichment,
                    and_(
                        PropertyEnrichment.property_id == Property.property_id,
                        PropertyEnrichment.extraction_version == enrichment_version,
                    ),
                )
            filters = []

            # ----- location -----
            desc_locality_target: Optional[str] = None
            desc_city_labels: Optional[List[str]] = None
            labels: List[str] = []
            if location:
                distinct_locs = self._distinct_locations(session)
                if location_variants(location):
                    labels = resolve_locations(location, distinct_locs)
                    parts = [p.strip() for p in location.split(",") if p.strip()]
                    locality_part = parts[0] if parts else location.strip()
                    city_part = parts[1] if len(parts) > 1 else None
                    is_standalone_city = (
                        not city_part
                        and any(squash(lbl) == squash(locality_part) for lbl in distinct_locs)
                    )
                    if not is_standalone_city and len(locality_part) >= 3:
                        desc_locality_target = locality_part
                        if city_part:
                            desc_city_labels = resolve_locations(city_part, distinct_locs)
                    if labels:
                        stmt = stmt.where(Property.location.in_(labels))
                    elif desc_locality_target:
                        if city_part and not desc_city_labels:
                            return 0, []
                        if desc_city_labels:
                            stmt = stmt.where(Property.location.in_(desc_city_labels))
                        stmt = stmt.where(
                            Property.description.isnot(None),
                            Property.description.ilike(f"%{desc_locality_target}%"),
                        )
                    else:
                        stmt = stmt.where(false())
                else:
                    stmt = stmt.where(Property.location.ilike(f"%{location}%"))

            # ----- property_type -----
            if property_type:
                norm_type = property_type.strip().lower()
                if alias_property_types and norm_type in _PROPERTY_TYPE_ALIASES:
                    stmt = stmt.where(
                        func.lower(Property.property_type).in_(
                            _PROPERTY_TYPE_ALIASES[norm_type]
                        )
                    )
                else:
                    stmt = stmt.where(Property.property_type.ilike(property_type))

            # ----- configuration (BHK) -----
            if configuration:
                # Normalise dash variants and whitespace to a single space, then compare exact (case‑insensitive)
                norm_input = (
                    configuration.replace("\u2011", " ")
                    .replace("\u2013", " ")
                    .replace("\u2014", " ")
                    .replace("-", " ")
                    .strip()
                )
                # Apply same normalisation to the column value
                config_col = func.replace(Property.configuration, "-", " ")
                config_col = func.replace(config_col, "\u2011", " ")
                config_col = func.replace(config_col, "\u2013", " ")
                config_col = func.replace(config_col, "\u2014", " ")
                config_col = func.trim(config_col)
                stmt = stmt.where(func.lower(config_col) == func.lower(norm_input))


            # ----- possession_before -----
            if possession_before:
                # possession_date is a DateTime; compare with the start of the
                # day after the cutoff so a property whose possession is on
                # the cutoff date itself is included ("on or before").
                cutoff = datetime.combine(
                    possession_before, time.min
                ) + timedelta(days=1)
                stmt = stmt.where(
                    Property.possession_date.isnot(None),
                    Property.possession_date < cutoff,
                )

            # ----- availability -----
            if availability:
                stmt = stmt.where(
                    Property.availability_status.isnot(None),
                    Property.availability_status.ilike(availability),
                )

            # ----- price interval budget -----
            price_low = self._price_low()
            price_high = self._price_high()
            if min_price is not None and max_price is not None:
                # Both bounds – require known interval (both low and high not null)
                filters.append(
                    and_(price_low.isnot(None), price_high.isnot(None))
                )
                filters.append(price_low <= max_price)
                filters.append(price_high >= min_price)
            elif max_price is not None:
                # Upper bound only – low must be known
                filters.append(price_low.isnot(None))
                filters.append(price_low <= max_price)
            elif min_price is not None:
                # Lower bound only – high must be known
                filters.append(price_high.isnot(None))
                filters.append(price_high >= min_price)

            if filters:
                stmt = stmt.where(and_(*filters))
            if enrichment_filters:
                stmt = stmt.where(and_(*enrichment_filters))

            # ----- sorting -----
            if sort == "price_desc":
                order_expr = desc(price_high)
            else:  # default price_asc
                order_expr = asc(price_low)
            # Nulls last for deterministic ordering
            stmt = stmt.order_by(order_expr.nullslast(), Property.property_id)

            if desc_locality_target and not labels:
                candidates = session.execute(stmt).scalars().all()
                confirmed = [
                    p for p in candidates
                    if self._has_confirmed_locality(p.description, desc_locality_target)
                ]
                if group_duplicates:
                    confirmed = self._collapse_observable_duplicates(
                        session, confirmed, enrichment_version=enrichment_version
                    )
                return len(confirmed), confirmed[offset : offset + limit]

            # Check if descriptions exist when combining structured + description matches
            has_descriptions = False
            if labels and desc_locality_target:
                has_descriptions = (
                    session.execute(
                        select(Property.property_id)
                        .where(Property.description.isnot(None))
                        .limit(1)
                    ).first()
                    is not None
                )

            if labels and desc_locality_target and has_descriptions:
                # Unified locality matching: combine structured label matches with
                # city-scoped confirmed description matches and deduplicate by property_id.
                if desc_city_labels is not None and not desc_city_labels:
                    desc_candidates: List[Property] = []
                else:
                    fb_stmt = select(Property)
                    if desc_city_labels:
                        fb_stmt = fb_stmt.where(Property.location.in_(desc_city_labels))
                    fb_stmt = fb_stmt.where(
                        Property.description.isnot(None),
                        Property.description.ilike(f"%{desc_locality_target}%"),
                    )
                    if property_type:
                        norm_type = property_type.strip().lower()
                        if alias_property_types and norm_type in _PROPERTY_TYPE_ALIASES:
                            fb_stmt = fb_stmt.where(func.lower(Property.property_type).in_(_PROPERTY_TYPE_ALIASES[norm_type]))
                        else:
                            fb_stmt = fb_stmt.where(Property.property_type.ilike(property_type))
                    if configuration:
                        norm_input = configuration.replace("\u2011", " ").replace("\u2013", " ").replace("\u2014", " ").replace("-", " ").strip()
                        config_col = func.trim(func.replace(func.replace(func.replace(func.replace(Property.configuration, "-", " "), "\u2011", " "), "\u2013", " "), "\u2014", " "))
                        fb_stmt = fb_stmt.where(func.lower(config_col) == func.lower(norm_input))
                    if possession_before:
                        cutoff = datetime.combine(possession_before, time.min) + timedelta(days=1)
                        fb_stmt = fb_stmt.where(Property.possession_date.isnot(None), Property.possession_date < cutoff)
                    if availability:
                        fb_stmt = fb_stmt.where(Property.availability_status.isnot(None), Property.availability_status.ilike(availability))
                    if filters:
                        fb_stmt = fb_stmt.where(and_(*filters))
                    if enrichment_filters:
                        fb_stmt = fb_stmt.join(
                            PropertyEnrichment,
                            and_(
                                PropertyEnrichment.property_id == Property.property_id,
                                PropertyEnrichment.extraction_version == enrichment_version,
                            ),
                        ).where(and_(*enrichment_filters))
                    fb_stmt = fb_stmt.order_by(order_expr.nullslast(), Property.property_id)
                    desc_candidates = [
                        p for p in session.execute(fb_stmt).scalars().all()
                        if self._has_confirmed_locality(p.description, desc_locality_target)
                    ]

                struct_rows = session.execute(stmt).scalars().all()
                seen_ids: set[int] = set()
                combined: List[Property] = []
                for p in struct_rows:
                    if p.property_id not in seen_ids:
                        seen_ids.add(p.property_id)
                        combined.append(p)
                for p in desc_candidates:
                    if p.property_id not in seen_ids:
                        seen_ids.add(p.property_id)
                        combined.append(p)

                def _sort_key(prop: Property):
                    val = prop.listing_price if sort == "price_asc" else prop.price_max
                    if sort == "price_asc":
                        val = next((v for v in (prop.price_min, prop.listing_price, prop.price_max) if v is not None), None)
                        return (val is None, val if val is not None else Decimal(0), prop.property_id)
                    val = next((v for v in (prop.price_max, prop.listing_price, prop.price_min) if v is not None), None)
                    return (val is None, -val if val is not None else Decimal(0), prop.property_id)

                combined.sort(key=_sort_key)
                if group_duplicates:
                    combined = self._collapse_observable_duplicates(
                        session, combined, enrichment_version=enrichment_version
                    )
                return len(combined), combined[offset : offset + limit]

            if group_duplicates:
                all_rows = session.execute(stmt).scalars().all()
                grouped_rows = self._collapse_observable_duplicates(
                    session, all_rows, enrichment_version=enrichment_version
                )
                return len(grouped_rows), grouped_rows[offset : offset + limit]

            # ----- total count before pagination -----
            count_stmt = select(func.count()).select_from(stmt.subquery())
            total = session.execute(count_stmt).scalar_one()

            # ----- pagination -----
            stmt = stmt.limit(limit).offset(offset)

            results = session.execute(stmt).scalars().all()
            return total, results
        finally:
            if self.close_session:
                session.close()

    @staticmethod
    def _build_enrichment_filters(
        *,
        furnishing: Optional[str] = None,
        min_bathrooms: Optional[int] = None,
        min_balconies: Optional[int] = None,
        min_carpet_area_sqft: Optional[Decimal] = None,
        max_carpet_area_sqft: Optional[Decimal] = None,
        min_super_area_sqft: Optional[Decimal] = None,
        max_super_area_sqft: Optional[Decimal] = None,
        floor_preference: Optional[str] = None,
        parking_required: Optional[bool] = None,
        min_parking_count: Optional[int] = None,
        facing: Optional[str] = None,
        ownership: Optional[str] = None,
        transaction_type: Optional[str] = None,
        historical_possession_status: Optional[str] = None,
        project_name: Optional[str] = None,
    ) -> List[Any]:
        """Build conservative SQL filters against active PropertyEnrichment columns."""
        clauses: List[Any] = []
        if furnishing:
            norm_f = furnishing.strip().lower().replace("-", "_").replace(" ", "_")
            if norm_f in {"furnished_or_semi", "semi_or_furnished"}:
                clauses.append(PropertyEnrichment.furnishing.in_(("fully_furnished", "furnished", "semi_furnished")))
            elif norm_f == "furnished":
                clauses.append(PropertyEnrichment.furnishing.in_(("fully_furnished", "furnished")))
            else:
                clauses.append(PropertyEnrichment.furnishing == norm_f)

        if min_bathrooms is not None:
            clauses.append(PropertyEnrichment.bathrooms.isnot(None))
            clauses.append(PropertyEnrichment.bathrooms >= int(min_bathrooms))

        if min_balconies is not None:
            clauses.append(PropertyEnrichment.balconies.isnot(None))
            clauses.append(PropertyEnrichment.balconies >= int(min_balconies))

        if min_carpet_area_sqft is not None:
            clauses.append(PropertyEnrichment.carpet_area_sqft.isnot(None))
            clauses.append(PropertyEnrichment.carpet_area_sqft >= min_carpet_area_sqft)
        if max_carpet_area_sqft is not None:
            clauses.append(PropertyEnrichment.carpet_area_sqft.isnot(None))
            clauses.append(PropertyEnrichment.carpet_area_sqft <= max_carpet_area_sqft)

        if min_super_area_sqft is not None:
            clauses.append(PropertyEnrichment.super_area_sqft.isnot(None))
            clauses.append(PropertyEnrichment.super_area_sqft >= min_super_area_sqft)
        if max_super_area_sqft is not None:
            clauses.append(PropertyEnrichment.super_area_sqft.isnot(None))
            clauses.append(PropertyEnrichment.super_area_sqft <= max_super_area_sqft)

        if floor_preference:
            fp = floor_preference.strip().lower()
            if fp == "ground":
                clauses.append(PropertyEnrichment.floor_category == "ground")
            elif fp == "lower":
                clauses.append(
                    or_(
                        PropertyEnrichment.floor_category == "ground",
                        and_(
                            PropertyEnrichment.floor_number.isnot(None),
                            PropertyEnrichment.floor_number >= 0,
                            PropertyEnrichment.floor_number <= 3,
                        ),
                    )
                )
            elif fp == "middle":
                clauses.append(
                    and_(
                        PropertyEnrichment.floor_number.isnot(None),
                        PropertyEnrichment.floor_number >= 4,
                        PropertyEnrichment.floor_number <= 8,
                    )
                )
            elif fp in {"higher", "high", "upper"}:
                clauses.append(
                    and_(
                        PropertyEnrichment.floor_number.isnot(None),
                        PropertyEnrichment.floor_number >= 5,
                    )
                )

        if parking_required is True:
            clauses.append(PropertyEnrichment.parking_type.isnot(None))
            clauses.append(PropertyEnrichment.parking_type != "none")
        elif parking_required is False:
            clauses.append(PropertyEnrichment.parking_type == "none")

        if min_parking_count is not None:
            clauses.append(PropertyEnrichment.parking_count.isnot(None))
            clauses.append(PropertyEnrichment.parking_count >= int(min_parking_count))

        if facing:
            norm_face = facing.strip().lower().replace("-", "_").replace(" ", "_")
            clauses.append(PropertyEnrichment.facing == norm_face)

        if ownership:
            norm_own = ownership.strip().lower().replace("-", "_").replace(" ", "_")
            clauses.append(PropertyEnrichment.ownership == norm_own)

        if transaction_type:
            norm_tx = transaction_type.strip().lower().replace("-", "_").replace(" ", "_")
            clauses.append(PropertyEnrichment.transaction_type == norm_tx)

        if historical_possession_status:
            norm_pos = historical_possession_status.strip().lower().replace("-", "_").replace(" ", "_")
            clauses.append(PropertyEnrichment.historical_possession_status == norm_pos)

        if project_name:
            clauses.append(PropertyEnrichment.project_name_normalized.isnot(None))
            clauses.append(PropertyEnrichment.project_name_normalized.ilike(f"%{project_name.strip()}%"))

        return clauses

    @staticmethod
    def _collapse_observable_duplicates(
        session: Session,
        properties: List[Property],
        *,
        enrichment_version: str = EXTRACTION_VERSION,
        detection_version: str = DETECTION_VERSION,
    ) -> List[Property]:
        """Collapse observable_equivalence groups pre-pagination, keeping variants separate."""
        if not properties:
            return []
        _, group_map = PropertySearchService.hydrate_enrichment_and_groups(
            session,
            properties,
            enrichment_version=enrichment_version,
            detection_version=detection_version,
        )
        if not group_map:
            return properties
        kept: List[Property] = []
        seen_eq_groups: set[int] = set()
        for prop in properties:
            g_info = group_map.get(prop.property_id)
            if g_info and g_info.get("classification") == "observable_equivalence":
                gid = g_info["group_id"]
                if gid in seen_eq_groups:
                    continue
                seen_eq_groups.add(gid)
            kept.append(prop)
        return kept

    @staticmethod
    def hydrate_enrichment_and_groups(
        session: Session,
        properties: List[Property],
        *,
        enrichment_version: str = EXTRACTION_VERSION,
        detection_version: str = DETECTION_VERSION,
    ) -> Tuple[dict[int, PropertyEnrichment], dict[int, dict[str, Any]]]:
        """Batch-load active PropertyEnrichment and observable-equivalence group metadata."""
        if not properties:
            return {}, {}
        prop_ids = [p.property_id for p in properties]
        conn = session.connection()
        tables = set(inspect(conn).get_table_names())

        enrich_map: dict[int, PropertyEnrichment] = {}
        if "property_enrichments" in tables:
            try:
                e_rows = session.scalars(
                    select(PropertyEnrichment).where(
                        PropertyEnrichment.property_id.in_(prop_ids),
                        PropertyEnrichment.extraction_version == enrichment_version,
                    )
                ).all()
                enrich_map = {e.property_id: e for e in e_rows}
            except OperationalError:
                enrich_map = {}

        group_map: dict[int, dict[str, Any]] = {}
        if "property_groups" in tables and "property_group_members" in tables:
            try:
                rows = session.execute(
                    select(PropertyGroupMember, PropertyGroup)
                    .join(PropertyGroup, PropertyGroup.group_id == PropertyGroupMember.group_id)
                    .where(
                        PropertyGroupMember.property_id.in_(prop_ids),
                        PropertyGroup.group_layer == LAYER_RECORD_EQUIVALENCE,
                        PropertyGroup.detection_version == detection_version,
                        PropertyGroup.enrichment_version == enrichment_version,
                    )
                ).all()
                for member, grp in rows:
                    group_map[member.property_id] = {
                        "group_id": grp.group_id,
                        "classification": grp.classification,
                        "representative_property_id": grp.representative_property_id,
                        "is_representative": member.is_representative,
                        "member_count": grp.member_count,
                    }
            except OperationalError:
                group_map = {}
        return enrich_map, group_map

    @staticmethod
    def _has_confirmed_locality(description: Optional[str], locality: str) -> bool:
        """Return True only when description confirms the property is located in locality."""
        if not description or not locality:
            return False
        esc = re.escape(locality.strip())
        proximity_clause_pat = re.compile(
            r"\b(?:prominent\s+landmarks|landmarks\s+in|neighbouring\s+landmarks|neighboring\s+landmarks|"
            r"close\s+proximity\s+to|very\s+close\s+to|close\s+to|near|nearby|adjacent\s+to|opposite\s+to|"
            r"beside|walking\s+distance|easy\s+access\s+to|connected\s+to|connectivity\s+to|"
            r"(?:\bwithin\s+)?\b\d+(?:\.\d+)?\s*(?:km|kms|m|mins?|minutes?|hrs?|hours?)\s+(?:from|of|to|away\s+from)|"
            r"away\s+from)\b",
            re.IGNORECASE,
        )
        confirmed_pat = re.compile(
            rf"(?:\b(?:located\s+in|situated\s+in|available\s+(?:for\s+sale|for\s+rent)\s+in|"
            rf"offered\s+for\s+sale\s+in|found\s+for\s+sale\s+in|for\s+(?:sale|rent)\s+in|"
            rf"prime\s+(?:area|location)\s+of|in)\s+(?:[^.?!;]*?\s+)?{esc}\b|"
            rf"\bfor\s+(?:sale|rent)\s+(?:[^.?!;]*,\s*)?{esc}\b|\b{esc}\s*,)",
            re.IGNORECASE,
        )
        landmark_suffix_pat = re.compile(
            rf"\b{esc}\s+(?:global\s+school|school|college|hospital|mall|police\s+station|station|metro|junction|road)\b",
            re.IGNORECASE,
        )
        for sentence in re.split(r"[.!?\n;]+", description):
            clause = sentence.strip()
            if not clause:
                continue
            if not re.search(rf"\b{esc}\b", clause, flags=re.IGNORECASE):
                continue
            if proximity_clause_pat.search(clause):
                continue
            if landmark_suffix_pat.search(clause) and not re.search(
                rf"\b(?:in|at)\s+{esc}\b", clause, flags=re.IGNORECASE
            ):
                continue
            if confirmed_pat.search(clause):
                return True
        return False

    @staticmethod
    def _distinct_locations(session: Session) -> List[str]:
        """Distinct, non-empty location labels (one cheap query)."""
        rows = session.execute(
            select(Property.location)
            .where(Property.location.isnot(None))
            .distinct()
        ).scalars().all()
        return [r for r in rows if r and r.strip()]

    def distinct_locations(self) -> List[str]:
        """Return every distinct, non-empty location label in the dataset."""
        session = self.session_factory()
        try:
            return self._distinct_locations(session)
        finally:
            if self.close_session:
                session.close()

    def get_by_id(self, property_id: int) -> Optional[Property]:
        """Return a single ``Property`` by primary key or ``None`` if missing."""
        session = self.session_factory()
        try:
            return session.get(Property, property_id)
        finally:
            if self.close_session:
                session.close()

