# -*- coding: utf-8 -*-
"""Deterministic offline tests for Phase 7I.5.4 duplicate detection and property grouping."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session, sessionmaker

from backend.database import Base
from backend.models.property import Property
from backend.models.property_group import PropertyGroup, PropertyGroupMember
from backend.services.property_enrichment import run_property_enrichment
from backend.services.property_grouping import (
    CLASS_AMBIGUOUS,
    CLASS_CONFIRMED_SOURCE,
    CLASS_DISTINCT,
    CLASS_OBSERVABLE_EQUIVALENCE,
    CLASS_PROBABLE_DUPLICATE,
    CLASS_SAME_PROJECT_VARIANT,
    DETECTION_VERSION,
    LAYER_PROJECT_CLUSTER,
    LAYER_RECORD_EQUIVALENCE,
    PropertyIdentityRecord,
    build_grouping_plan,
    compare_identity_records,
    get_active_groups_for_properties,
    identity_from_normalized_listing,
    run_duplicate_detection,
)


def _setup_db(tmp_path: Path, name: str = "dedup_test.db") -> tuple[str, sessionmaker]:
    db_path = tmp_path / name
    db_url = f"sqlite:///{db_path.as_posix()}"
    engine = create_engine(db_url, future=True)
    Base.metadata.create_all(engine, tables=[Property.__table__])
    SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()
    return db_url, SessionFactory


def test_stable_source_identity_and_cross_provider_isolation():
    a = PropertyIdentityRecord(internal_id=1, source_name="99acres", source_record_id="12345", city="bangalore")
    b = PropertyIdentityRecord(internal_id=2, source_name="99acres", source_record_id="12345", city="bangalore")
    c = PropertyIdentityRecord(internal_id=3, source_name="magicbricks", source_record_id="12345", city="bangalore")

    assert compare_identity_records(a, b).classification == CLASS_CONFIRMED_SOURCE
    assert compare_identity_records(a, c).classification != CLASS_CONFIRMED_SOURCE


def test_equivalent_attributes_vs_variants_and_same_desc_diff_floor_area():
    base = PropertyIdentityRecord(
        internal_id=1,
        city="bangalore",
        locality="whitefield",
        project_name="alpine fiesta",
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("5200000"),
        description_hash="hash1",
        super_area_sqft=Decimal("1000"),
        floor_number=3,
        total_floors=10,
        floor_category="numbered",
        furnishing="unfurnished",
        bathrooms=2,
        completeness_score=10,
    )
    equiv = PropertyIdentityRecord(**{**base.__dict__, "internal_id": 2, "completeness_score": 8})
    diff_floor = PropertyIdentityRecord(**{**base.__dict__, "internal_id": 3, "floor_number": 7})
    diff_area = PropertyIdentityRecord(**{**base.__dict__, "internal_id": 4, "super_area_sqft": Decimal("1250")})

    res_eq = compare_identity_records(base, equiv)
    assert res_eq.classification == CLASS_OBSERVABLE_EQUIVALENCE
    assert res_eq.compatible_for_equivalence is True

    res_floor = compare_identity_records(base, diff_floor)
    assert res_floor.classification == CLASS_SAME_PROJECT_VARIANT
    assert res_floor.compatible_for_equivalence is False
    assert "floor" in res_floor.contradictory_evidence

    res_area = compare_identity_records(base, diff_area)
    assert res_area.classification == CLASS_SAME_PROJECT_VARIANT
    assert res_area.compatible_for_equivalence is False
    assert "super_area_sqft" in res_area.contradictory_evidence


def test_missing_attributes_conflicting_project_and_cross_geo_rejection():
    a = PropertyIdentityRecord(
        internal_id=1,
        city="bangalore",
        locality="whitefield",
        project_name=None,
        project_conflicting=True,
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("5000000"),
        super_area_sqft=Decimal("1000"),
    )
    b = PropertyIdentityRecord(
        internal_id=2,
        city="bangalore",
        locality="whitefield",
        project_name=None,
        project_conflicting=True,
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("5000000"),
        super_area_sqft=Decimal("1000"),
    )
    # Conflicting project identity prevents strong probable_duplicate classification
    assert compare_identity_records(a, b).classification == CLASS_AMBIGUOUS

    diff_city = PropertyIdentityRecord(**{**a.__dict__, "internal_id": 3, "city": "ahmedabad", "project_conflicting": False})
    diff_loc = PropertyIdentityRecord(**{**a.__dict__, "internal_id": 4, "locality": "dommasandra", "project_conflicting": False})
    assert compare_identity_records(a, diff_city).classification == CLASS_DISTINCT
    assert compare_identity_records(a, diff_loc).classification == CLASS_DISTINCT


def test_carpet_vs_super_area_not_directly_compared():
    a = PropertyIdentityRecord(
        internal_id=1,
        city="bangalore",
        locality="whitefield",
        project_name="saiven",
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("5000000"),
        carpet_area_sqft=Decimal("884"),
    )
    b = PropertyIdentityRecord(
        internal_id=2,
        city="bangalore",
        locality="whitefield",
        project_name="saiven",
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("5000000"),
        super_area_sqft=Decimal("1080"),
    )
    res = compare_identity_records(a, b)
    # Must NOT treat carpet (884) vs super (1080) as either matching area or contradictory area
    assert "carpet_area_sqft" not in res.contradictory_evidence
    assert "super_area_sqft" not in res.contradictory_evidence
    assert res.classification == CLASS_AMBIGUOUS


def test_non_transitive_grouping_and_deterministic_representative():
    a = PropertyIdentityRecord(
        internal_id=10,
        city="bangalore",
        locality="whitefield",
        project_name="projx",
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("6000000"),
        description_hash="same",
        floor_number=2,
        total_floors=10,
        floor_category="numbered",
        completeness_score=9,
    )
    # B lacks floor info so A~B and B~C, while A and C have conflicting floors (2 vs 8)
    b = PropertyIdentityRecord(
        internal_id=20,
        city="bangalore",
        locality="whitefield",
        project_name="projx",
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("6000000"),
        description_hash="same",
        floor_number=None,
        completeness_score=6,
    )
    c = PropertyIdentityRecord(
        internal_id=30,
        city="bangalore",
        locality="whitefield",
        project_name="projx",
        property_type="apartment",
        configuration="2 bhk",
        listing_price=Decimal("6000000"),
        description_hash="same",
        floor_number=8,
        total_floors=10,
        floor_category="numbered",
        completeness_score=8,
    )
    planned1, _ = build_grouping_plan([a, b, c])
    planned2, _ = build_grouping_plan([c, b, a])

    eq1 = [g for g in planned1 if g.group_layer == LAYER_RECORD_EQUIVALENCE]
    eq2 = [g for g in planned2 if g.group_layer == LAYER_RECORD_EQUIVALENCE]
    assert len(eq1) == 1
    assert eq1[0].member_ids == [10, 20]
    assert eq1[0].representative_property_id == 10
    assert eq1[0].member_ids == eq2[0].member_ids
    assert eq1[0].representative_property_id == eq2[0].representative_property_id


def test_pipeline_idempotency_stale_cleanup_dry_run_and_unenriched_compat(tmp_path: Path):
    with pytest.raises(ValueError, match="protected/source database"):
        run_duplicate_detection("sqlite:///H:/RealtyVoice-AI/data/phase7g_manual_acceptance.db", execute=True)

    db_url, SessionFactory = _setup_db(tmp_path)
    with SessionFactory() as s:
        s.add_all([
            Property(
                property_id=1,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Floor": "2 out of 10", "Super Area": "1000 sqft"},
            ),
            Property(
                property_id=2,
                location="bangalore",
                property_type="apartment",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Floor": "2 out of 10", "Super Area": "1000 sqft"},
            ),
            Property(
                property_id=3,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="synthetic",
                raw_source_metadata={"Title": "Synthetic"},
            ),
        ])
        s.commit()

    # Unenriched & ungrouped DB compatibility
    engine = create_engine(db_url, future=True)
    with Session(engine) as s:
        assert get_active_groups_for_properties(s, [1, 2]) == {}

    # Dry-run creates no tables
    dry = run_duplicate_detection(db_url, execute=False)
    assert dry.dry_run is True
    assert "property_groups" not in inspect(engine).get_table_names()

    # Enrich first, then run duplicate detection twice (idempotent)
    run_property_enrichment(db_url, execute=True)
    r1 = run_duplicate_detection(db_url, execute=True)
    assert r1.total_eligible_records == 2
    assert r1.candidate_groups == 1
    assert r1.groups_inserted >= 1

    r2 = run_duplicate_detection(db_url, execute=True)
    assert r2.groups_inserted == 0
    assert r2.groups_updated == 0
    assert r2.groups_skipped == r1.groups_inserted

    with Session(engine) as s:
        active = get_active_groups_for_properties(s, [1, 2], group_layer=LAYER_RECORD_EQUIVALENCE)
        assert len(active[1]) == 1
        assert active[1][0]["member_count"] == 2
        assert get_active_groups_for_properties(s, [1], detection_version="old.v0") == {}

    # Mutate property 2 to different floor -> re-enrich -> re-run dedup cleans stale equivalence group
    with SessionFactory() as s:
        p2 = s.get(Property, 2)
        p2.raw_source_metadata = {"Title": "2 BHK Whitefield", "Floor": "8 out of 10", "Super Area": "1000 sqft"}
        s.commit()

    run_property_enrichment(db_url, execute=True)
    r3 = run_duplicate_detection(db_url, execute=True)
    assert r3.candidate_groups == 0
    assert r3.stale_groups_removed >= 1

    with Session(engine) as s:
        assert get_active_groups_for_properties(s, [1, 2], group_layer=LAYER_RECORD_EQUIVALENCE) == {}
    engine.dispose()


def test_live_normalized_property_adapter():
    mock_listing = SimpleNamespace(
        ref=SimpleNamespace(source="housing_com", external_id="H-9001", kind="property"),
        bedrooms=2,
        carpet_sqft=950.0,
        super_builtup_sqft=1200.0,
        builtup_sqft=None,
        price=7500000.0,
        title="2 BHK Apartment in Whitefield",
        city="Bengaluru",
        locality="Whitefield",
        property_type="Apartment",
        url="https://housing.com/H-9001",
    )
    rec = identity_from_normalized_listing(mock_listing, internal_id=500)
    assert rec.source_name == "housing_com"
    assert rec.source_record_id == "H-9001"
    assert rec.configuration == "2 bhk"
    assert rec.property_type == "apartment"
    assert rec.carpet_area_sqft == Decimal("950.0")


def test_phase7i541_manifest_skip_limit_safety_and_dedup_review_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    db_url, SessionFactory = _setup_db(tmp_path, "phase7i54_dedup_review.db")
    with SessionFactory() as s:
        s.add_all([
            Property(
                property_id=1,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Floor": "2 out of 10", "Super Area": "1000 sqft"},
            ),
            Property(
                property_id=2,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Floor": "2 out of 10", "Super Area": "1000 sqft"},
            ),
        ])
        s.commit()

    # dedup_review filename allowed without allow_arbitrary_db=True
    run_property_enrichment(db_url, execute=True)
    r1 = run_duplicate_detection(db_url, execute=True)
    assert r1.candidate_groups == 1
    assert r1.groups_inserted >= 1

    # Pass 2 with unchanged inputs must skip build_grouping_plan entirely
    def _fail_if_called(*_args, **_kwargs):
        raise AssertionError("build_grouping_plan must not run when manifest fingerprint matches")

    with monkeypatch.context() as mp:
        mp.setattr("backend.services.property_grouping.build_grouping_plan", _fail_if_called)
        r2 = run_duplicate_detection(db_url, execute=True)
        assert r2.groups_inserted == 0
        assert r2.groups_updated == 0
        assert r2.groups_skipped == r1.groups_inserted

    # Limited analysis (limit=1) must NOT delete existing full-inventory groups
    r_lim = run_duplicate_detection(db_url, execute=True, limit=1)
    assert r_lim.stale_groups_removed == 0

    engine = create_engine(db_url, future=True)
    with Session(engine) as s:
        assert len(get_active_groups_for_properties(s, [1, 2], group_layer=LAYER_RECORD_EQUIVALENCE)[1]) == 1

    # Explicit rebuild=True recomputes even with matching manifest
    r_reb = run_duplicate_detection(db_url, execute=True, rebuild=True)
    assert r_reb.groups_inserted == r1.groups_inserted

    # Adding a new property invalidates manifest and triggers recomputation
    with SessionFactory() as s:
        s.add(
            Property(
                property_id=3,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Floor": "2 out of 10", "Super Area": "1000 sqft", "Furnishing": "Furnished", "Bathroom": "2", "Ownership": "Freehold"},
            )
        )
        s.commit()
    run_property_enrichment(db_url, execute=True)
    r_add = run_duplicate_detection(db_url, execute=True)
    assert r_add.candidate_groups == 1
    assert r_add.stale_groups_removed >= 1
    with Session(engine) as s:
        active_eq = get_active_groups_for_properties(s, [3], group_layer=LAYER_RECORD_EQUIVALENCE)[3][0]
        assert active_eq["member_count"] == 3
        assert active_eq["representative_property_id"] == 3
    engine.dispose()
