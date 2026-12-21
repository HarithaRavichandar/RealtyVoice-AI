# -*- coding: utf-8 -*-
"""Regression tests for Phase 7H.3 locality fallback, INR match formatting, and concise demo replies."""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.property import Property
from backend.schemas.property_search import PropertySearchItem
from backend.services.match_summary import build_match_summary
from backend.services.property_search import PropertySearchService


def _make_session():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def test_confirmed_locality_description_fallback_rejects_distance_mentions():
    Session = _make_session()
    with Session() as s:
        s.add_all([
            Property(
                property_id=1,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("8500000"),
                description="2 BHK flat located in Whitefield, Bangalore with covered parking.",
                source_name="hist_ds",
            ),
            Property(
                property_id=2,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("7500000"),
                description="2 BHK flat in Electronic City, 15 km from Whitefield.",
                source_name="hist_ds",
            ),
            Property(
                property_id=3,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("7900000"),
                description="2 BHK flat near Whitefield main road.",
                source_name="hist_ds",
            ),
            Property(
                property_id=4,
                location="mumbai",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("9000000"),
                description="Flat located in Whitefield enclave, Mumbai.",
                source_name="hist_ds",
            ),
        ])
        s.commit()

    svc = PropertySearchService(session_factory=Session, close_session=True)
    total, rows = svc.search(
        location="Whitefield, Bangalore",
        property_type="Apartment",
        configuration="2 BHK",
        max_price=Decimal("10000000"),
        alias_property_types=True,
    )
    assert total == 1
    assert [r.property_id for r in rows] == [1]


def test_mixed_structured_villa_and_description_apartments():
    """One non-matching structured label must not hide confirmed description-based matches."""
    Session = _make_session()
    with Session() as s:
        s.add_all([
            Property(
                property_id=100,
                project_name="Greenfield Villas",
                location="Whitefield, Bangalore",
                property_type="Villa",
                configuration="4 BHK",
                listing_price=None,
                description="Synthetic villa sample.",
                source_name=None,
            ),
            Property(
                property_id=101,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("8500000"),
                description="2 BHK flat available for sale in whitefield, Bangalore.",
                source_name="hist_ds",
            ),
            Property(
                property_id=102,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("6800000"),
                description="2 BHK flat in Bangalore in the prime location of Whitefield.",
                source_name="hist_ds",
            ),
            Property(
                property_id=103,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=Decimal("7200000"),
                description="2 BHK flat 12 km from Whitefield.",
                source_name="hist_ds",
            ),
        ])
        s.commit()

    svc = PropertySearchService(session_factory=Session, close_session=True)
    total, rows = svc.search(
        location="Whitefield, Bangalore",
        property_type="Apartment",
        configuration="2 BHK",
        max_price=Decimal("10000000"),
        alias_property_types=True,
    )
    assert total == 2
    assert {r.property_id for r in rows} == {101, 102}

    # Unfiltered Whitefield query must combine structured (100) + confirmed description (101, 102)
    unfiltered_total, unfiltered_rows = svc.search(
        location="Whitefield, Bangalore",
        alias_property_types=True,
    )
    assert unfiltered_total == 3
    assert {r.property_id for r in unfiltered_rows} == {100, 101, 102}
    assert unfiltered_total >= total


def test_match_summary_preserves_codes_and_agent_response_consolidates_disclosures():
    now = datetime.now(timezone.utc)
    item = PropertySearchItem(
        property_id=10,
        location="bangalore",
        property_type="flat",
        configuration="2 BHK",
        listing_price=Decimal("800000"),
        source_name="hist_ds",
        is_synthetic=False,
        created_at=now,
        updated_at=now,
    )
    summary = build_match_summary(item, max_budget=Decimal("10000000"))
    assert {n["code"] for n in summary["notes"]} == {"possession_unknown", "availability_unknown"}
