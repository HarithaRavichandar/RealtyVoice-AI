# -*- coding: utf-8 -*-
"""SQLAlchemy model for derived, versioned historical property enrichments."""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    UniqueConstraint,
)

from ..database import Base
from ._time import utc_now


class PropertyEnrichment(Base):
    """Derived offline attribute recovery record linked to an original Property."""

    __tablename__ = "property_enrichments"
    __table_args__ = (
        UniqueConstraint(
            "property_id",
            "extraction_version",
            name="uq_property_enrichment_version",
        ),
        Index("ix_property_enrichments_property_id", "property_id"),
        Index("ix_property_enrichments_furnishing", "furnishing"),
    )

    enrichment_id = Column(Integer, primary_key=True, autoincrement=True)
    property_id = Column(
        Integer,
        ForeignKey("properties.property_id", ondelete="CASCADE"),
        nullable=False,
    )
    extraction_version = Column(String(32), nullable=False)
    source_fingerprint = Column(String(64), nullable=False)

    normalized_title = Column(String, nullable=True)
    furnishing = Column(String(32), nullable=True)
    bathrooms = Column(Integer, nullable=True)
    bathrooms_min = Column(Boolean, nullable=False, default=False)
    balconies = Column(Integer, nullable=True)
    balconies_min = Column(Boolean, nullable=False, default=False)

    floor_number = Column(Integer, nullable=True)
    total_floors = Column(Integer, nullable=True)
    floor_category = Column(String(32), nullable=True)
    floor_raw = Column(String, nullable=True)

    carpet_area_sqft = Column(Numeric(precision=12, scale=2), nullable=True)
    carpet_area_raw = Column(String, nullable=True)
    carpet_area_unit = Column(String(32), nullable=True)
    super_area_sqft = Column(Numeric(precision=12, scale=2), nullable=True)
    super_area_raw = Column(String, nullable=True)
    super_area_unit = Column(String(32), nullable=True)

    parking_count = Column(Integer, nullable=True)
    parking_type = Column(String(32), nullable=True)

    facing = Column(String(32), nullable=True)
    overlooking = Column(String, nullable=True)
    ownership = Column(String(64), nullable=True)
    transaction_type = Column(String(64), nullable=True)
    historical_possession_status = Column(String(64), nullable=True)
    historical_rate_per_sqft = Column(Numeric(precision=12, scale=2), nullable=True)

    field_provenance = Column(JSON, nullable=False, default=dict)
    validation_warnings = Column(JSON, nullable=False, default=list)
    enriched_at = Column(DateTime, default=utc_now, nullable=False)
