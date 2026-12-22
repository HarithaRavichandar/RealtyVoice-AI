# -*- coding: utf-8 -*-
"""SQLAlchemy models for deterministic duplicate detection and property grouping."""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
)

from ..database import Base
from ._time import utc_now


class PropertyGroup(Base):
    """Derived grouping record (record equivalence, property variant, or project cluster)."""

    __tablename__ = "property_groups"
    __table_args__ = (
        UniqueConstraint(
            "group_key",
            "group_layer",
            "detection_version",
            "enrichment_version",
            name="uq_property_group_key_version",
        ),
        Index("ix_property_groups_layer", "group_layer"),
        Index("ix_property_groups_classification", "classification"),
        Index("ix_property_groups_rep_id", "representative_property_id"),
        Index("ix_property_groups_versions", "detection_version", "enrichment_version"),
    )

    group_id = Column(Integer, primary_key=True, autoincrement=True)
    group_key = Column(String(128), nullable=False)
    group_layer = Column(String(32), nullable=False)
    classification = Column(String(64), nullable=False)
    representative_property_id = Column(
        Integer,
        ForeignKey("properties.property_id", ondelete="SET NULL"),
        nullable=True,
    )
    member_count = Column(Integer, nullable=False, default=0)
    matching_evidence = Column(JSON, nullable=False, default=dict)
    contradictory_evidence = Column(JSON, nullable=False, default=dict)
    detection_version = Column(String(32), nullable=False)
    enrichment_version = Column(String(32), nullable=False)
    input_fingerprint = Column(String(64), nullable=False)
    analyzed_at = Column(DateTime, default=utc_now, nullable=False)


class PropertyGroupMember(Base):
    """Relational membership linking a Property to a PropertyGroup."""

    __tablename__ = "property_group_members"
    __table_args__ = (
        UniqueConstraint(
            "group_id",
            "property_id",
            name="uq_property_group_member",
        ),
        Index("ix_property_group_members_property_id", "property_id"),
        Index("ix_property_group_members_group_id", "group_id"),
        Index("ix_property_group_members_versions", "detection_version", "enrichment_version"),
    )

    member_id = Column(Integer, primary_key=True, autoincrement=True)
    group_id = Column(
        Integer,
        ForeignKey("property_groups.group_id", ondelete="CASCADE"),
        nullable=False,
    )
    property_id = Column(
        Integer,
        ForeignKey("properties.property_id", ondelete="CASCADE"),
        nullable=False,
    )
    is_representative = Column(Boolean, nullable=False, default=False)
    member_role = Column(String(32), nullable=False, default="member")
    detection_version = Column(String(32), nullable=False)
    enrichment_version = Column(String(32), nullable=False)
