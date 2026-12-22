# -*- coding: utf-8 -*-
"""Deterministic offline tests for Phase 7I.5.2 historical property enrichment."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.database import Base
from backend.models.property import Property
from backend.models.property_enrichment import PropertyEnrichment
from backend.services.property_enrichment import (
    EXTRACTION_VERSION,
    PROVENANCE_AMBIGUOUS,
    PROVENANCE_CONFLICTING,
    PROVENANCE_INVALID,
    PROVENANCE_MISSING,
    PROVENANCE_UNRECOGNIZED,
    PROVENANCE_VALID,
    assert_disposable_database,
    extract_property_enrichment,
    get_active_enrichments_for_properties,
    normalize_area,
    normalize_floor,
    normalize_furnishing,
    normalize_parking,
    parse_count_field,
    run_property_enrichment,
    validate_rate_per_sqft,
)


def _make_property(
    property_id: int = 1,
    *,
    source_name: str = "kaggle_house_price_india",
    listing_price: int = 4500000,
    raw_source_metadata: object = None,
) -> Property:
    return Property(
        property_id=property_id,
        project_name="Sample Residency",
        location="Whitefield, Bangalore",
        property_type="Apartment",
        configuration="2 BHK",
        listing_price=listing_price,
        price_min=listing_price,
        price_max=listing_price,
        availability_status="Available",
        source_name=source_name,
        source_record_id=f"rec-{property_id}",
        raw_source_metadata=raw_source_metadata,
    )


def _setup_sqlite_db(tmp_path: Path, name: str = "enrichment_test.db") -> tuple[str, sessionmaker]:
    db_path = tmp_path / name
    db_url = f"sqlite:///{db_path.as_posix()}"
    engine = create_engine(db_url, future=True)
    Base.metadata.create_all(engine, tables=[Property.__table__])
    SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()
    return db_url, SessionFactory


def test_extract_full_valid_metadata():
    raw = {
        "Title": "  2 BHK   Apartment for Sale in Whitefield  ",
        "Furnishing": "Semi-Furnished",
        "Bathroom": "2",
        "Balcony": "> 10",
        "Floor": "3 out of 12",
        "Carpet Area": "950 sqft",
        "Super Area": "1250 sqft",
        "Car Parking": "2 Covered,",
        "facing": "North - East",
        "overlooking": "Garden/Park, Pool",
        "Ownership": "Freehold",
        "Transaction": "Resale",
        "Status": "Ready to Move",
        "Price (in rupees)": "3600",
    }
    prop = _make_property(listing_price=4500000, raw_source_metadata=raw)
    result = extract_property_enrichment(prop)

    assert result["normalized_title"] == "2 BHK Apartment for Sale in Whitefield"
    assert result["furnishing"] == "semi_furnished"
    assert result["bathrooms"] == 2
    assert result["bathrooms_min"] is False
    assert result["balconies"] == 11
    assert result["balconies_min"] is True
    assert result["floor_number"] == 3
    assert result["total_floors"] == 12
    assert result["floor_category"] == "numbered"
    assert result["carpet_area_sqft"] == Decimal("950.00")
    assert result["super_area_sqft"] == Decimal("1250.00")
    assert result["parking_count"] == 2
    assert result["parking_type"] == "covered"
    assert result["facing"] == "north_east"
    assert result["overlooking"] == "Garden/Park, Pool"
    assert result["ownership"] == "freehold"
    assert result["transaction_type"] == "resale"
    assert result["historical_possession_status"] == "ready_to_move"
    assert result["historical_rate_per_sqft"] == Decimal("3600.00")
    assert result["validation_warnings"] == []
    for k in (
        "normalized_title",
        "furnishing",
        "bathrooms",
        "balconies",
        "floor",
        "carpet_area",
        "super_area",
        "parking",
        "facing",
        "overlooking",
        "ownership",
        "transaction_type",
        "historical_possession_status",
        "historical_rate_per_sqft",
        "city",
        "locality",
        "historical_price_conflict",
    ):
        assert result["field_provenance"][k] == PROVENANCE_VALID


def test_empty_and_malformed_json_metadata():
    prop_empty = _make_property(raw_source_metadata=None)
    prop_empty.location = None
    prop_empty.project_name = None
    prop_empty.listing_price = None
    res_empty = extract_property_enrichment(prop_empty)
    assert res_empty["validation_warnings"] == []
    assert all(v == PROVENANCE_MISSING for v in res_empty["field_provenance"].values())

    prop_bad = _make_property(raw_source_metadata="{not valid json")
    prop_bad.location = None
    prop_bad.project_name = None
    prop_bad.listing_price = None
    res_bad = extract_property_enrichment(prop_bad)
    assert "malformed_raw_source_metadata" in res_bad["validation_warnings"]
    assert all(v == PROVENANCE_MISSING for v in res_bad["field_provenance"].values())


def test_placeholders_are_never_stored_literally():
    raw = {
        "Title": "N/A",
        "Furnishing": "None",
        "Bathroom": "null",
        "Balcony": "-",
        "Floor": "--",
        "Carpet Area": "",
        "Super Area": "Not Available",
        "Car Parking": "None",
        "facing": "None",
        "overlooking": "N/A",
        "Ownership": "None",
        "Transaction": "None",
        "Status": "None",
        "Price (in rupees)": "None",
    }
    res = extract_property_enrichment(_make_property(raw_source_metadata=raw))
    assert res["normalized_title"] is None
    assert res["furnishing"] is None
    assert res["bathrooms"] is None
    assert res["balconies"] is None
    assert res["floor_raw"] is None
    assert res["carpet_area_sqft"] is None
    assert res["super_area_sqft"] is None
    assert res["parking_type"] is None
    assert res["facing"] is None
    assert res["overlooking"] is None
    assert res["ownership"] is None
    assert res["transaction_type"] is None
    assert res["historical_possession_status"] is None
    assert res["historical_rate_per_sqft"] is None
    for k in (
        "normalized_title",
        "furnishing",
        "bathrooms",
        "balconies",
        "floor",
        "carpet_area",
        "super_area",
        "parking",
        "facing",
        "overlooking",
        "ownership",
        "transaction_type",
        "historical_possession_status",
        "historical_rate_per_sqft",
    ):
        assert res["field_provenance"][k] == PROVENANCE_MISSING


def test_furnishing_distinctions():
    assert normalize_furnishing("Fully Furnished")[0] == "fully_furnished"
    assert normalize_furnishing("Furnished")[0] == "furnished"
    assert normalize_furnishing("Semi-Furnished")[0] == "semi_furnished"
    assert normalize_furnishing("Unfurnished")[0] == "unfurnished"
    assert normalize_furnishing("Bare Shell")[0] == "bare_shell"
    assert normalize_furnishing("Unknown")[0] == "unknown"
    val, prov, warns = normalize_furnishing("Designer")
    assert val is None
    assert prov == PROVENANCE_UNRECOGNIZED
    assert warns


def test_count_field_rejects_booleans_negatives_and_supports_open_ended():
    assert parse_count_field(True, "bathrooms")[:3] == (None, False, PROVENANCE_INVALID)
    assert parse_count_field(False, "bathrooms")[:3] == (None, False, PROVENANCE_INVALID)
    assert parse_count_field("true", "bathrooms")[:3] == (None, False, PROVENANCE_INVALID)
    assert parse_count_field(-1, "bathrooms")[:3] == (None, False, PROVENANCE_INVALID)
    assert parse_count_field("1.5", "bathrooms")[:3] == (None, False, PROVENANCE_INVALID)
    assert parse_count_field("> 10", "balconies")[:3] == (11, True, PROVENANCE_VALID)
    assert parse_count_field("10+", "balconies")[:3] == (10, True, PROVENANCE_VALID)
    assert parse_count_field("4+", "balconies")[:3] == (4, True, PROVENANCE_VALID)
    assert parse_count_field("3", "bathrooms")[:3] == (3, False, PROVENANCE_VALID)


def test_floor_normalization_and_conflict():
    assert normalize_floor("Ground out of 5")[:5] == (0, 5, "ground", "Ground out of 5", PROVENANCE_VALID)
    assert normalize_floor("Lower Basement out of 10")[:5] == (
        -2,
        10,
        "lower_basement",
        "Lower Basement out of 10",
        PROVENANCE_VALID,
    )
    assert normalize_floor("Upper Basement out of 8")[:5] == (
        -1,
        8,
        "upper_basement",
        "Upper Basement out of 8",
        PROVENANCE_VALID,
    )
    num, total, cat, _, prov, warns = normalize_floor("15 out of 10")
    assert (num, total, cat, prov) == (15, 10, "numbered", PROVENANCE_CONFLICTING)
    assert "floor_exceeds_total_floors" in warns

    assert normalize_floor("-2 out of 5")[4] == PROVENANCE_INVALID


def test_area_conversions_and_carpet_exceeds_super_conflict():
    sqft, _, unit, prov, _ = normalize_area("100 sqm", "carpet_area")
    assert unit == "sqm"
    assert prov == PROVENANCE_VALID
    assert sqft == Decimal("1076.39")

    assert normalize_area("100 sqyd", "super_area")[0] == Decimal("900.00")
    assert normalize_area("1 acre", "super_area")[0] == Decimal("43560.00")
    assert normalize_area("2 cents", "super_area")[0] == Decimal("871.20")
    assert normalize_area("1200", "carpet_area")[3] == PROVENANCE_AMBIGUOUS
    assert normalize_area("-50 sqft", "carpet_area")[3] == PROVENANCE_INVALID

    conflict_prop = _make_property(
        raw_source_metadata={"Carpet Area": "1500 sqft", "Super Area": "1200 sqft"}
    )
    res = extract_property_enrichment(conflict_prop)
    assert res["field_provenance"]["carpet_area"] == PROVENANCE_CONFLICTING
    assert res["field_provenance"]["super_area"] == PROVENANCE_CONFLICTING
    assert "carpet_area_exceeds_super_area" in res["validation_warnings"]


def test_parking_distinctions():
    assert normalize_parking("2 Covered,")[:3] == (2, "covered", PROVENANCE_VALID)
    assert normalize_parking("1 Open")[:3] == (1, "open", PROVENANCE_VALID)
    assert normalize_parking("1 Covered, 1 Open")[:3] == (2, "combined", PROVENANCE_VALID)
    assert normalize_parking("2")[:3] == (2, "unspecified", PROVENANCE_VALID)
    assert normalize_parking("No Parking")[:3] == (0, "none", PROVENANCE_VALID)


def test_rate_per_sqft_validation_rejects_total_price_and_mismatch():
    rate, prov, warns = validate_rate_per_sqft("6618", 4500000, None, Decimal("680.00"))
    assert (rate, prov, warns) == (Decimal("6618.00"), PROVENANCE_VALID, [])

    bad_rate, bad_prov, bad_warns = validate_rate_per_sqft("4500000", 4500000, None, Decimal("1000.00"))
    assert bad_rate is None
    assert bad_prov == PROVENANCE_CONFLICTING
    assert "rate_matches_total_price_not_per_sqft" in bad_warns

    mm_rate, mm_prov, mm_warns = validate_rate_per_sqft("100", 4500000, None, Decimal("1000.00"))
    assert mm_rate is None
    assert mm_prov == PROVENANCE_CONFLICTING
    assert "rate_area_price_mismatch" in mm_warns

    amb_rate, amb_prov, amb_warns = validate_rate_per_sqft("3519", 3800000, Decimal("884.00"), None)
    assert amb_rate == Decimal("3519.00")
    assert amb_prov == PROVENANCE_AMBIGUOUS
    assert "rate_area_basis_unverified" in amb_warns

    no_area_rate, no_area_prov, no_area_warns = validate_rate_per_sqft("3519", 3800000, None, None)
    assert no_area_rate == Decimal("3519.00")
    assert no_area_prov == PROVENANCE_AMBIGUOUS
    assert "rate_insufficient_area_evidence" in no_area_warns


def test_dry_run_default_and_protected_db_rejection(tmp_path: Path):
    with pytest.raises(ValueError, match="protected/source database"):
        assert_disposable_database("sqlite:///H:/RealtyVoice-AI/data/phase7g_manual_acceptance.db")
    with pytest.raises(ValueError, match="protected/source database"):
        assert_disposable_database("sqlite:///H:/RealtyVoice-AI/data/phase7h_visual_review.db")
    with pytest.raises(ValueError, match="protected/source database"):
        assert_disposable_database("sqlite:///H:/RealtyVoice-AI/data/manual_test.db")
    with pytest.raises(ValueError, match="arbitrary database"):
        assert_disposable_database("sqlite:///H:/RealtyVoice-AI/data/unknown_prod_copy.db")
    assert_disposable_database("sqlite:///H:/RealtyVoice-AI/data/unknown_prod_copy.db", allow_arbitrary_db=True)

    db_url, SessionFactory = _setup_sqlite_db(tmp_path)
    with SessionFactory() as s:
        s.add(_make_property(1, raw_source_metadata={"Furnishing": "Furnished"}))
        s.commit()

    dry_report = run_property_enrichment(db_url, execute=False)
    assert dry_report.dry_run is True
    assert dry_report.total_scanned == 1
    assert dry_report.inserted == 1

    engine = create_engine(db_url, future=True)
    assert "property_enrichments" not in inspect(engine).get_table_names()
    engine.dispose()


def test_idempotency_rebuild_versioning_and_synthetic_isolation(tmp_path: Path):
    db_url, SessionFactory = _setup_sqlite_db(tmp_path)
    with SessionFactory() as s:
        s.add(_make_property(1, raw_source_metadata={"Furnishing": "Furnished", "Bathroom": "2"}))
        s.add(_make_property(2, source_name="synthetic", raw_source_metadata={"Furnishing": "Unfurnished"}))
        s.commit()

    r1 = run_property_enrichment(db_url, execute=True, batch_size=10)
    assert (r1.total_scanned, r1.inserted, r1.updated, r1.skipped) == (1, 1, 0, 0)

    r2 = run_property_enrichment(db_url, execute=True, batch_size=10)
    assert (r2.total_scanned, r2.inserted, r2.updated, r2.skipped) == (1, 0, 0, 1)

    r_rebuild = run_property_enrichment(db_url, execute=True, rebuild=True)
    assert (r_rebuild.total_scanned, r_rebuild.inserted, r_rebuild.updated, r_rebuild.skipped) == (1, 0, 1, 0)

    r_v2 = run_property_enrichment(db_url, execute=True, extraction_version="7i52.v1")
    assert (r_v2.total_scanned, r_v2.inserted, r_v2.updated, r_v2.skipped) == (1, 1, 0, 0)

    # Verify original properties rows are untouched and synthetic was excluded
    engine = create_engine(db_url, future=True)
    with Session(engine) as s:
        props = s.scalars(select(Property).order_by(Property.property_id)).all()
        assert len(props) == 2
        assert props[0].raw_source_metadata == {"Furnishing": "Furnished", "Bathroom": "2"}
        enrichments = s.scalars(select(PropertyEnrichment)).all()
        assert len(enrichments) == 2
        assert {e.extraction_version for e in enrichments} == {EXTRACTION_VERSION, "7i52.v1"}
        active_v2 = get_active_enrichments_for_properties(s, [1])
        assert len(active_v2) == 1
        assert active_v2[1].extraction_version == EXTRACTION_VERSION
    engine.dispose()


def test_v1_to_v2_transition_preserves_v1_and_applies_v2_rules(tmp_path: Path):
    db_url, SessionFactory = _setup_sqlite_db(tmp_path, "v1_to_v2.db")
    with SessionFactory() as s:
        s.add(
            _make_property(
                10,
                listing_price=3800000,
                raw_source_metadata={
                    "Balcony": "> 10",
                    "Carpet Area": "884 sqft",
                    "Price (in rupees)": "3519",
                },
            )
        )
        s.commit()

    # Seed an existing 7i52.v1 record with old-style values
    run_property_enrichment(db_url, execute=True, extraction_version="7i52.v1")
    engine = create_engine(db_url, future=True)
    with Session(engine) as s:
        # Default active retrieval (7i52.v2) must NOT treat v1 as active v2
        assert get_active_enrichments_for_properties(s, [10]) == {}
        v1_only = get_active_enrichments_for_properties(s, [10], extraction_version="7i52.v1")
        assert len(v1_only) == 1

    # Run default (7i53.v1) against identical source fingerprint
    r_v2 = run_property_enrichment(db_url, execute=True)
    assert r_v2.extraction_version == EXTRACTION_VERSION
    assert (r_v2.total_scanned, r_v2.inserted, r_v2.updated, r_v2.skipped) == (1, 1, 0, 0)

    # Repeated v2 execution is idempotent
    r_v2_repeat = run_property_enrichment(db_url, execute=True)
    assert (r_v2_repeat.total_scanned, r_v2_repeat.inserted, r_v2_repeat.updated, r_v2_repeat.skipped) == (1, 0, 0, 1)

    with Session(engine) as s:
        all_rows = s.scalars(
            select(PropertyEnrichment)
            .where(PropertyEnrichment.property_id == 10)
            .order_by(PropertyEnrichment.extraction_version)
        ).all()
        assert len(all_rows) == 2
        assert [row.extraction_version for row in all_rows] == ["7i52.v1", EXTRACTION_VERSION]

        active_v2 = get_active_enrichments_for_properties(s, [10])
        assert list(active_v2.keys()) == [10]
        v2_row = active_v2[10]
        assert v2_row.extraction_version == EXTRACTION_VERSION
        assert v2_row.balconies == 11
        assert v2_row.balconies_min is True
        assert v2_row.field_provenance["historical_rate_per_sqft"] == PROVENANCE_AMBIGUOUS
        assert "rate_area_basis_unverified" in v2_row.validation_warnings

        explicit_v1 = get_active_enrichments_for_properties(s, [10], extraction_version="7i52.v1")
        assert len(explicit_v1) == 1
        assert explicit_v1[10].extraction_version == "7i52.v1"
    engine.dispose()


def test_symlink_alias_to_protected_db_and_fk_integrity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    alias_path = tmp_path / "disposable_alias.db"
    protected_target = tmp_path / "manual_test.db"
    monkeypatch.setattr("backend.services.property_enrichment.os.path.realpath", lambda _p: str(protected_target))
    with pytest.raises(ValueError, match="protected/source database"):
        assert_disposable_database(f"sqlite:///{alias_path.as_posix()}")

    monkeypatch.undo()
    db_url, _ = _setup_sqlite_db(tmp_path, "fk_test.db")
    run_property_enrichment(db_url, execute=True)
    engine = create_engine(db_url, future=True)
    with engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA foreign_keys=ON")
        with pytest.raises(IntegrityError):
            conn.exec_driver_sql(
                "INSERT INTO property_enrichments (property_id, extraction_version, source_fingerprint, field_provenance, validation_warnings, enriched_at) "
                "VALUES (999999, '7i52.v1', 'abc', '{}', '[]', '2026-01-01 00:00:00')"
            )
    engine.dispose()


def test_batch_rollback_and_safe_resume(tmp_path: Path):
    db_url, SessionFactory = _setup_sqlite_db(tmp_path)
    with SessionFactory() as s:
        for pid in (1, 2, 3, 4):
            s.add(_make_property(pid, raw_source_metadata={"Furnishing": "Furnished"}))
        s.commit()

    def _fail_second_batch(batch_index: int, _payloads: list[dict]) -> None:
        if batch_index == 1:
            raise RuntimeError("simulated batch failure")

    with pytest.raises(RuntimeError, match="simulated batch failure"):
        run_property_enrichment(db_url, execute=True, batch_size=2, before_batch_commit=_fail_second_batch)

    engine = create_engine(db_url, future=True)
    with Session(engine) as s:
        saved_ids = list(s.scalars(select(PropertyEnrichment.property_id).order_by(PropertyEnrichment.property_id)))
        assert saved_ids == [1, 2]
    engine.dispose()

    resumed = run_property_enrichment(db_url, execute=True, batch_size=2)
    assert (resumed.total_scanned, resumed.inserted, resumed.updated, resumed.skipped) == (4, 2, 0, 2)


def test_phase7i53_geo_project_price_and_search_precision(tmp_path: Path):
    from backend.services.property_enrichment import _parse_indian_price_inr
    from backend.services.property_search import PropertySearchService

    # Indian price normalization
    assert _parse_indian_price_inr("38.6 Lac") == Decimal("3860000.00")
    assert _parse_indian_price_inr("1.25 Cr") == Decimal("12500000.00")
    assert _parse_indian_price_inr("₹ 75 Lakh") == Decimal("7500000.00")

    # 15857: Dommasandra, Saiven Siesta II, Whitefield only in proximity list
    p15857 = Property(
        property_id=15857,
        project_name=None,
        location="bangalore",
        property_type="flat",
        configuration="2 BHK",
        listing_price=3800000,
        description=(
            "This beautiful 2 BHK Flat is available for sale in Dommasandra, Bangalore. "
            "Take the experience of contemporary living to a new high, with exquisitely designed apartments at Saiven Siesta Ii. "
            "Prominent landmarks in and around this locality are the property is very close to varthur, whitefield, sarjapur road."
        ),
        source_name="kaggle_house_price_india",
        raw_source_metadata={"Title": "2 BHK Ready to Occupy Flat for sale in Saiven Siesta II Dommasandra", "Amount(in rupees)": "38 Lac "},
    )
    e15857 = extract_property_enrichment(p15857)
    assert e15857["city"] == "Bangalore"
    assert e15857["locality"] == "Dommasandra"
    assert e15857["project_name_normalized"] == "Saiven Siesta II"
    assert "whitefield" in [x.lower() for x in (e15857["nearby_landmarks"] or [])]
    assert e15857["price_conflict_status"] == "NONE"

    # 18189: Whitefield, Vinayaka Layout, Ravoos Rainbow, INR Call for Price
    p18189 = Property(
        property_id=18189,
        project_name=None,
        location="bangalore",
        property_type="flat",
        configuration="2 BHK",
        listing_price=3860000,
        description=(
            "This exquisite 2 BHK Flat is offered for sale in Vinayaka Layout Whitefield, Bangalore. "
            "Strategically situated in the Ravoos Rainbow site, it is placed at a prime location. "
            "This ready to move flat in Vinayaka Layout Whitefield comes at an affordable price of INR Call for Price."
        ),
        source_name="kaggle_house_price_india",
        raw_source_metadata={"Title": "2 BHK Ready to Occupy Flat for sale in Ravoos Rainbow Vinayaka Layout-Whitefield, Whitefield", "Amount(in rupees)": "38.6 Lac "},
    )
    e18189 = extract_property_enrichment(p18189)
    assert e18189["city"] == "Bangalore"
    assert e18189["locality"] == "Whitefield"
    assert e18189["sub_locality"] == "Vinayaka Layout"
    assert e18189["project_name_normalized"] == "Ravoos Rainbow"
    assert e18189["price_conflict_status"] == "CALL_FOR_PRICE_CONFLICT"
    assert "price_conflict_call_for_price" in e18189["validation_warnings"]

    # 4522: Orchid Whitefield in Ahmedabad (cross-city exclusion)
    p4522 = Property(
        property_id=4522,
        project_name=None,
        location="ahmedabad",
        property_type="flat",
        configuration="2 BHK",
        listing_price=5800000,
        description="This exquisite 2 BHK Flat is offered for sale in Orchid Whitefield, Ahmedabad.",
        source_name="kaggle_house_price_india",
        raw_source_metadata={"Title": "2 BHK Ready to Occupy Flat for sale Orchid Whitefield Ahmedabad", "Amount(in rupees)": "58 Lac "},
    )
    e4522 = extract_property_enrichment(p4522)
    assert e4522["city"] == "Ahmedabad"

    # Title-only locality, PIN code validation, and generic project rejection
    p_gran = Property(
        property_id=999,
        project_name=None,
        location="bangalore",
        property_type="flat",
        configuration="2 BHK",
        listing_price=6500000,
        description="2 BHK Ready to Occupy Flat for sale in Sector 4, Phase II, Block B, HSR Layout, Bangalore - 560102. Choice property by Prestige.",
        source_name="kaggle_house_price_india",
        raw_source_metadata={"Title": "2 BHK Ready to Occupy Flat for sale Epip Zone, Whitefield", "Amount(in rupees)": "75 Lac", "Society": "Alpine Fiesta"},
    )
    e_gran = extract_property_enrichment(p_gran)
    assert e_gran["sector"] == "Sector 4"
    assert e_gran["phase"] == "Phase II"
    assert e_gran["block"] == "Block B"
    assert e_gran["layout"] == "HSR Layout"
    assert e_gran["pin_code"] == "560102"
    assert e_gran["project_name_normalized"] == "Alpine Fiesta"
    assert e_gran["price_conflict_status"] == "METADATA_AMOUNT_CONFLICT"

    # Unenriched DB compatibility + PropertySearchService locality precision (excludes 15857 & 4522, includes 18189)
    db_url, SessionFactory = _setup_sqlite_db(tmp_path, "search_precision.db")
    with SessionFactory() as s:
        s.add_all([p15857, p18189, p4522])
        s.commit()

    svc = PropertySearchService(session_factory=SessionFactory)
    total, rows = svc.search(
        location="Whitefield, Bangalore",
        property_type="Apartment",
        configuration="2 BHK",
        max_price=Decimal("10000000"),
        alias_property_types=True,
    )
    assert total == 1
    assert [r.property_id for r in rows] == [18189]
    assert PropertySearchService._has_confirmed_locality(
        "Located near Whitefield Global School and within 5 km of Whitefield.",
        "Whitefield",
    ) is False
    assert PropertySearchService._has_confirmed_locality(
        "Easy access to Whitefield and connected to Whitefield.",
        "Whitefield",
    ) is False


def test_phase7i531_16589_16559_18048_and_skip_extraction_optimization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 16589: explicit "Flat in whitefield, Bangalore is up for sale" + "In whitefield, this ready to move flat"
    p16589 = Property(
        property_id=16589,
        project_name=None,
        location="bangalore",
        property_type="flat",
        configuration="2 BHK",
        listing_price=4880000,
        description=(
            "This lovely 2 BHK Flat in whitefield, Bangalore is up for sale. "
            "In whitefield, this ready to move flat is available at an attractive price of INR 48.8 Lac. "
            "The flat is in close proximity to prominent landmarks like opposite icon school."
        ),
        source_name="kaggle_house_price_india",
        raw_source_metadata={"Title": "2 BHK Ready to Occupy Flat for sale Whitefield"},
    )
    e16589 = extract_property_enrichment(p16589)
    assert e16589["locality"] is not None
    assert e16589["locality"].lower() == "whitefield"

    # 16559: "within the Alpine Fiesta complex"
    p16559 = Property(
        property_id=16559,
        project_name=None,
        location="bangalore",
        property_type="flat",
        configuration="2 BHK",
        listing_price=5200000,
        description=(
            "This attractive 2 BHK apartment can be found for sale in whitefield, Bangalore. "
            "This flat is placed in a marvellous location within the Alpine Fiesta complex."
        ),
        source_name="kaggle_house_price_india",
        raw_source_metadata={"Title": "2 BHK Ready to Occupy Flat for sale in Alpine Fiesta Whitefield"},
    )
    e16559 = extract_property_enrichment(p16559)
    assert e16559["locality"].lower() == "whitefield"
    assert e16559["project_name_normalized"] == "Alpine Fiesta"

    # 18048: "Bangalore in the prime location of whitefield" -> clean locality "whitefield" + "Ds Max Sangam"
    p18048 = Property(
        property_id=18048,
        project_name=None,
        location="bangalore",
        property_type="flat",
        configuration="2 BHK",
        listing_price=5500000,
        description=(
            "2 BHK flat available for sale in Bangalore in the prime location of whitefield. "
            "Ideally situated in the Ds Max Sangam township it enjoys a prime location."
        ),
        source_name="kaggle_house_price_india",
        raw_source_metadata={"Title": "2 BHK Ready to Occupy Flat for sale in DS MAX Sangam Whitefield"},
    )
    e18048 = extract_property_enrichment(p18048)
    assert e18048["locality"].lower() == "whitefield"
    assert e18048["project_name_normalized"] == "Ds Max Sangam"

    # Verify incremental second pass skips extract_property_enrichment entirely
    db_url, SessionFactory = _setup_sqlite_db(tmp_path, "skip_opt.db")
    with SessionFactory() as s:
        s.add_all([p16589, p16559, p18048])
        s.commit()

    r1 = run_property_enrichment(db_url, execute=True, batch_size=10)
    assert (r1.inserted, r1.updated, r1.skipped) == (3, 0, 0)

    def _fail_if_called(*_args, **_kwargs):
        raise AssertionError("extract_property_enrichment must not run for unchanged fingerprints")

    monkeypatch.setattr("backend.services.property_enrichment.extract_property_enrichment", _fail_if_called)
    r2 = run_property_enrichment(db_url, execute=True, batch_size=10)
    assert (r2.inserted, r2.updated, r2.skipped) == (0, 0, 3)
    assert r2.field_valid_counts["locality"] == 3


def test_phase7i532_renown_township_and_genuine_project_conflicts(tmp_path: Path):
    # 1. Renown / renowned / prestigious township of <Project> with matching Society -> VALID, no conflict
    for idx, phrase, soc in (
        (21, "situated within the renown township of Pride Residency.", "Pride Residency"),
        (60, "situated within the renowned township of Lodha Palava City.", "Lodha Palava City"),
        (63, "situated within the prestigious township of Hiranandani Skylark Enclave.", "Hiranandani Skylark Enclave"),
        (64, "located within the township of Skyline Heights.", None),
    ):
        prop = _make_property(
            idx,
            raw_source_metadata={"Society": soc} if soc else {},
        )
        prop.project_name = None
        prop.description = f"2 BHK flat for sale. This flat is {phrase}"
        res = extract_property_enrichment(prop)
        expected = soc or "Skyline Heights"
        assert res["project_name_normalized"] == expected
        assert res["field_provenance"]["project_name"] == PROVENANCE_VALID
        assert "project_name_conflict" not in res["validation_warnings"]

    # 2. Generic promotional phrase alone -> MISSING, not stored
    p_promo = _make_property(65, raw_source_metadata={})
    p_promo.project_name = None
    p_promo.description = "2 BHK flat situated within the prestigious township."
    res_promo = extract_property_enrichment(p_promo)
    assert res_promo["project_name_normalized"] is None
    assert res_promo["field_provenance"]["project_name"] == PROVENANCE_MISSING

    # 3. Genuine Society vs description conflict -> CONFLICTING preserved, Society wins
    p_conf = _make_property(66, raw_source_metadata={"Society": "Alpha Towers"})
    p_conf.project_name = None
    p_conf.description = "2 BHK flat situated within the renown township of Beta Gardens."
    res_conf = extract_property_enrichment(p_conf)
    assert res_conf["project_name_normalized"] == "Alpha Towers"
    assert res_conf["field_provenance"]["project_name"] == PROVENANCE_CONFLICTING
    assert "project_name_conflict" in res_conf["validation_warnings"]

    # 4. Version transition v2 -> v3 and idempotency
    db_url, SessionFactory = _setup_sqlite_db(tmp_path, "v2_to_v3.db")
    p21 = _make_property(21, raw_source_metadata={"Society": "Pride Residency"})
    p21.project_name = None
    p21.description = "This flat is situated within the renown township of Pride Residency."
    with SessionFactory() as s:
        s.add(p21)
        s.commit()

    run_property_enrichment(db_url, execute=True, extraction_version="7i53.v2")
    r_v3 = run_property_enrichment(db_url, execute=True)
    assert r_v3.extraction_version == "7i53.v3"
    assert (r_v3.inserted, r_v3.updated, r_v3.skipped) == (1, 0, 0)
    r_v3_repeat = run_property_enrichment(db_url, execute=True)
    assert (r_v3_repeat.inserted, r_v3_repeat.updated, r_v3_repeat.skipped) == (0, 0, 1)
