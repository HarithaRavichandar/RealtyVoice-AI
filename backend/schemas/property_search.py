# -*- coding: utf-8 -*-
"""Pydantic schemas for the property search API.
"""

from __future__ import annotations

from datetime import datetime, date
from decimal import Decimal
from typing import List, Optional

from pydantic import BaseModel, Field, validator, ConfigDict, field_validator, field_serializer, model_validator


class PropertySearchItem(BaseModel):
    """Individual property representation returned by the search endpoint."""

    property_id: int
    project_name: Optional[str] = None
    location: str
    property_type: str
    configuration: Optional[str] = None
    price_min: Optional[Decimal] = None
    price_max: Optional[Decimal] = None
    listing_price: Optional[Decimal] = None
    possession_date: Optional[datetime] = None
    amenities: Optional[List[str]] = None
    nearby_locations: Optional[List[str]] = None
    availability_status: Optional[str] = None
    description: Optional[str] = None
    source_name: Optional[str] = None
    is_synthetic: bool = Field(False, alias="is_synthetic")
    price_note: Optional[str] = None
    normalized_title: Optional[str] = None
    locality: Optional[str] = None
    sub_locality: Optional[str] = None
    project_name_normalized: Optional[str] = None
    furnishing: Optional[str] = None
    bathrooms: Optional[int] = None
    balconies: Optional[int] = None
    floor_number: Optional[int] = None
    total_floors: Optional[int] = None
    carpet_area_sqft: Optional[float] = None
    super_area_sqft: Optional[float] = None
    parking_count: Optional[int] = None
    parking_type: Optional[str] = None
    facing: Optional[str] = None
    ownership: Optional[str] = None
    transaction_type: Optional[str] = None
    historical_possession_status: Optional[str] = None
    price_conflict_status: Optional[str] = None
    validation_warnings: Optional[List[str]] = None
    duplicate_group: Optional[dict] = None
    road_or_street: Optional[str] = None
    sector: Optional[str] = None
    phase: Optional[str] = None
    block: Optional[str] = None
    layout: Optional[str] = None
    pin_code: Optional[str] = None
    nearby_landmarks: Optional[List[str]] = None
    overlooking: Optional[str] = None
    historical_rate_per_sqft: Optional[float] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    formatted_address: Optional[str] = None
    coordinate_source: Optional[str] = None
    location_precision: Optional[str] = None
    location_verified: Optional[bool] = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(
        from_attributes=True,
        populate_by_name=True,
    )

    @field_serializer("price_min", "price_max", "listing_price")
    @classmethod
    def _serialize_decimal(cls, v: Optional[Decimal], _info) -> Optional[int | float]:
        if v is None:
            return None
        return int(v) if v == int(v) else float(v)
    
    @field_validator('price_min', 'price_max', 'listing_price', mode='before')
    @classmethod
    def _ensure_decimal(cls, v):
        if v is None:
            return None
        return Decimal(v)



class PropertySearchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    total: int
    limit: int
    offset: int
    items: List[PropertySearchItem]


class PropertyDetailResponse(PropertySearchItem):
    """Detail view – currently identical to the item schema, but kept for clarity."""
    pass


_HISTORICAL_SOURCES = frozenset({"kaggle_house_price_india"})
_SYNTHETIC_SOURCES = frozenset({"synthetic"})


def classify_property_provenance(
    source_name: Optional[str],
) -> tuple[bool, Optional[str]]:
    """Return (is_synthetic, price_note) from an authoritative source_name."""
    norm = source_name.strip().lower() if isinstance(source_name, str) else ""
    if norm in _SYNTHETIC_SOURCES:
        return True, "demo data"
    if norm in _HISTORICAL_SOURCES:
        return False, "historical"
    return False, None


def orm_to_property_item(
    prop: object,
    *,
    schema_cls: type[PropertySearchItem] = PropertySearchItem,
) -> PropertySearchItem:
    """Validate an ORM Property and populate derived provenance consistently."""
    item = schema_cls.model_validate(prop)
    is_synthetic, price_note = classify_property_provenance(item.source_name)
    return item.model_copy(update={"is_synthetic": is_synthetic, "price_note": price_note})

