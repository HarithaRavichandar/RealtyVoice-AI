# -*- coding: utf-8 -*-
"""Integrated tests for Batch 1 — Unified Property Discovery."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.database import Base
from backend.models.property import Property
from backend.orchestrator.services.discovery_filters import (
    extract_advanced_filter_updates,
    resolve_source_navigation_request,
)
from backend.orchestrator.services.tool_executor import _live_item, execute_tool
from backend.services.inventory.models import Inventory, NormalizedProperty, RecordKind, SourceRef
from backend.services.inventory.portal_adapters import (
    normalize_housing_record,
    normalize_magicbricks_record,
)
from backend.services.inventory.telemetry import ExecutionTelemetryRecorder
from backend.services.property_enrichment import run_property_enrichment
from backend.services.property_grouping import run_duplicate_detection
from backend.services.property_search import PropertySearchService


def _setup_db(tmp_path: Path, name: str = "batch1_test.db") -> tuple[str, sessionmaker]:
    db_path = tmp_path / name
    db_url = f"sqlite:///{db_path.as_posix()}"
    engine = create_engine(db_url, future=True)
    Base.metadata.create_all(engine, tables=[Property.__table__])
    SessionFactory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    engine.dispose()
    return db_url, SessionFactory


def test_advanced_enrichment_filtering_and_missing_exclusion(tmp_path: Path):
    db_url, SessionFactory = _setup_db(tmp_path)
    with SessionFactory() as s:
        s.add_all([
            Property(
                property_id=1,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=7500000,
                description="2 BHK flat in Whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={
                    "Title": "2 BHK Whitefield",
                    "Furnishing": "Furnished",
                    "Bathroom": "2",
                    "Carpet Area": "1100 sqft",
                    "Floor": "2 out of 8",
                    "Car Parking": "1 Covered",
                },
            ),
            Property(
                property_id=2,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=7200000,
                description="2 BHK flat in Whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={
                    "Title": "2 BHK Whitefield",
                    "Furnishing": "Semi-Furnished",
                    "Bathroom": "2",
                    "Carpet Area": "950 sqft",
                    "Floor": "6 out of 8",
                },
            ),
            Property(
                property_id=3,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=6800000,
                description="2 BHK flat in Whitefield, Bangalore.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield"},
            ),
        ])
        s.commit()

    # Unenriched DB compatibility: strict enrichment filter returns 0, basic search returns 3
    svc = PropertySearchService(session_factory=SessionFactory)
    tot_basic, _ = svc.search(location="Whitefield, Bangalore", configuration="2 BHK", alias_property_types=True)
    assert tot_basic == 3
    tot_strict_unenr, _ = svc.search(location="Whitefield, Bangalore", furnishing="furnished")
    assert tot_strict_unenr == 0

    run_property_enrichment(db_url, execute=True)

    # Strict furnishing + bathrooms + carpet area + lower floor excludes missing (3) and semi-furnished (2)
    tot, rows = svc.search(
        location="Whitefield, Bangalore",
        property_type="Apartment",
        configuration="2 BHK",
        alias_property_types=True,
        furnishing="furnished",
        min_bathrooms=2,
        min_carpet_area_sqft=Decimal("1000"),
        floor_preference="lower",
        parking_required=True,
    )
    assert tot == 1
    assert [r.property_id for r in rows] == [1]

    # Broadening to furnished_or_semi includes both 1 and 2, still excludes missing 3
    tot_broad, rows_broad = svc.search(
        location="Whitefield, Bangalore",
        furnishing="furnished_or_semi",
        min_bathrooms=2,
    )
    assert tot_broad == 2
    assert {r.property_id for r in rows_broad} == {1, 2}


def test_tool_executor_grouping_and_enrichment_hydration(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("backend.config.PROPERTY_SEARCH_MODE", "demo")
    db_url, SessionFactory = _setup_db(tmp_path, "batch1_dedup_review.db")
    with SessionFactory() as s:
        s.add_all([
            Property(
                property_id=10,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in Whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Furnishing": "Furnished", "Bathroom": "2", "Super Area": "1000 sqft"},
            ),
            Property(
                property_id=11,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5200000,
                description="2 BHK flat in Whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Furnishing": "Furnished", "Bathroom": "2", "Super Area": "1000 sqft"},
            ),
        ])
        s.commit()

    run_property_enrichment(db_url, execute=True)
    run_duplicate_detection(db_url, execute=True)

    with SessionFactory() as s:
        res_ungrouped = execute_tool(
            s,
            "search_properties",
            {"location": "Whitefield, Bangalore", "configuration": "2 BHK"},
            conversation_id=None,
            allow_internal_pagination=True,
        )
        assert res_ungrouped["pagination"]["original_listing_count"] == 2
        assert res_ungrouped["pagination"]["grouped_result_count"] == 2
        assert res_ungrouped["items"][0]["furnishing"] == "furnished"
        assert res_ungrouped["items"][0]["duplicate_group"]["member_count"] == 2

        res_grouped = execute_tool(
            s,
            "search_properties",
            {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "group_duplicates": True},
            conversation_id=None,
            allow_internal_pagination=True,
        )
        assert res_grouped["total"] == 1
        assert res_grouped["pagination"]["grouped_result_count"] == 1
        assert res_grouped["items"][0]["duplicate_group"]["member_count"] == 2


def test_nl_filter_updates_and_source_navigation_and_media():
    u1, c1 = extract_advanced_filter_updates("Show only fully furnished apartments with at least two bathrooms")
    assert u1["furnishing"] == "fully_furnished"
    assert u1["min_bathrooms"] == 2
    assert c1 == set()

    u2, _ = extract_advanced_filter_updates("Semi-furnished is also fine and I prefer lower floors")
    assert u2["furnishing"] == "furnished_or_semi"
    assert u2["floor_preference"] == "lower"

    u3, c3 = extract_advanced_filter_updates("Remove the furnishing restriction and increase the budget to ₹90 lakh")
    assert "furnishing" in c3
    assert u3["budget_max"] == "9000000"

    u4, _ = extract_advanced_filter_updates("Change the location to Electronic City but keep the remaining requirements")
    assert u4["location"] == "Electronic City"

    # Media & URL validation
    mb = normalize_magicbricks_record({
        "id": "MB-101",
        "title": "2 BHK in Whitefield",
        "url": "https://www.magicbricks.com/propertyDetails/2-BHK-Whitefield-MB101",
        "thumbnail_url": "https://img.magicbricks.com/thumb.jpg",
        "images": ["https://img.magicbricks.com/1.jpg", "javascript:alert(1)"],
        "price": 7500000,
    })
    assert mb.url == "https://www.magicbricks.com/propertyDetails/2-BHK-Whitefield-MB101"
    assert mb.thumbnail_url == "https://img.magicbricks.com/thumb.jpg"
    assert mb.gallery_urls == ("https://img.magicbricks.com/thumb.jpg", "https://img.magicbricks.com/1.jpg")

    # Generic homepage URL rejected
    hc_bad_url = normalize_housing_record({
        "id": "HC-1",
        "title": "Flat",
        "url": "https://housing.com/",
        "price": {"amount": 5000000},
    })
    assert hc_bad_url.url is None

    # Source navigation resolution
    nav = resolve_source_navigation_request(
        "Open the second property",
        [
            {"inventory": "demo", "title": "Hist 1", "url": "https://www.kaggle.com/datasets/foo"},
            {"inventory": "live", "title": "Live 2", "source": "Magicbricks", "listing_id": "MB-101", "url": mb.url},
        ],
    )
    assert nav is not None and nav["url"] == mb.url

    nav_hist = resolve_source_navigation_request(
        "Open the first property",
        [{"inventory": "demo", "title": "Hist 1", "url": "https://www.kaggle.com/datasets/foo"}],
    )
    assert nav_hist is not None and nav_hist["url"] is None

    # Telemetry
    rec = ExecutionTelemetryRecorder()
    rec.record("filtering", "ok", duration_ms=4.2, verified_requests=0, metadata={"returned": 1})
    assert rec.to_list()[0]["stage"] == "filtering"


def test_live_post_filtering_pre_pagination_grouping_and_agent_wiring(tmp_path: Path, monkeypatch):
    import asyncio
    from backend.models.conversation import Conversation
    from backend.models.message import Message as MessageModel
    from backend.orchestrator.services.agent_service import run_agent_loop
    from backend.services.inventory.models import SearchCriteria
    from backend.services.inventory.service import _apply_checks

    # 1. Live post-filtering enforces furnishing, min_bathrooms, min_carpet_area_sqft conservatively
    crit = SearchCriteria(
        location="Whitefield, Bangalore",
        furnishing="furnished",
        min_bathrooms=2,
        min_carpet_area_sqft=1000.0,
    )
    ok_listing = NormalizedProperty(
        ref=SourceRef("magicbricks", RecordKind.PROPERTY, "MB-1"),
        inventory=Inventory.LIVE,
        source_label="Magicbricks",
        furnishing="Furnished",
        bathrooms=2,
        carpet_sqft=1100.0,
    )
    missing_furn = NormalizedProperty(
        ref=SourceRef("magicbricks", RecordKind.PROPERTY, "MB-2"),
        inventory=Inventory.LIVE,
        source_label="Magicbricks",
        furnishing=None,
        bathrooms=2,
        carpet_sqft=1100.0,
    )
    kept, reason_ok = _apply_checks(ok_listing, crit)
    dropped, reason_missing = _apply_checks(missing_furn, crit)
    assert kept is not None and reason_ok is None
    assert dropped is None and reason_missing == "furnishing_unknown"

    # 2. Pre-pagination grouping returns full grouped total and telemetry
    db_url, SessionFactory = _setup_db(tmp_path, "pre_pag_dedup_review.db")
    with SessionFactory() as s:
        s.add_all([
            Property(
                property_id=1,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5000000,
                description="2 BHK flat in Whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Furnishing": "Furnished", "Bathroom": "2", "Carpet Area": "1100 sqft"},
            ),
            Property(
                property_id=2,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=5000000,
                description="2 BHK flat in Whitefield, Bangalore at Alpine Fiesta complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Furnishing": "Furnished", "Bathroom": "2", "Carpet Area": "1100 sqft"},
            ),
            Property(
                property_id=3,
                location="bangalore",
                property_type="flat",
                configuration="2 BHK",
                listing_price=6000000,
                description="2 BHK flat in Whitefield, Bangalore at Prestige Shantiniketan complex.",
                source_name="kaggle_house_price_india",
                raw_source_metadata={"Title": "2 BHK Whitefield", "Furnishing": "Furnished", "Bathroom": "2", "Carpet Area": "1150 sqft"},
            ),
        ])
        s.commit()

    run_property_enrichment(db_url, execute=True)
    run_duplicate_detection(db_url, execute=True)

    monkeypatch.setattr("backend.config.PROPERTY_SEARCH_MODE", "demo")
    with SessionFactory() as s:
        res = execute_tool(
            s,
            "search_properties",
            {"location": "Whitefield, Bangalore", "configuration": "2 BHK", "group_duplicates": True, "limit": 2},
            allow_internal_pagination=True,
        )
        # 1+2 collapsed pre-pagination, so total=2 and page 1 gets both grouped items (rep of {1,2} and 3)
        assert res["total"] == 2
        assert len(res["items"]) == 2
        assert len(res["_telemetry"]) >= 2

        # 3. Agent loop invokes extract_advanced_filter_updates and resolve_source_navigation_request
        Base.metadata.create_all(s.get_bind())
        conv = Conversation(external_session_id="sess-batch1-nav", channel="browser_text", temp_requirements={})
        s.add(conv)
        s.flush()
        _nav_items = [{"inventory": "live", "title": "Live 1", "source": "Magicbricks", "listing_id": "MB-1", "url": "https://www.magicbricks.com/propertyDetails/MB-1"}]
        s.add(
            MessageModel(
                conversation_id=conv.conversation_id,
                turn_id=1,
                role="tool",
                tool_name="search_live_properties",
                tool_result={"items": _nav_items},
                content='{"items": [{"inventory": "live", "title": "Live 1", "source": "Magicbricks", "listing_id": "MB-1", "url": "https://www.magicbricks.com/propertyDetails/MB-1"}]}',
            )
        )
        s.flush()

        class _NoCallProvider:
            async def generate_response(self, **_kw):
                raise AssertionError("LLM must not be called for deterministic source navigation")

        nav_res = asyncio.run(
            run_agent_loop(
                s,
                "sess-batch1-nav",
                "Show only fully furnished apartments and open the first property",
                provider=_NoCallProvider(),
            )
        )
        assert "https://www.magicbricks.com/propertyDetails/MB-1" in nav_res.reply
        assert conv.temp_requirements["advanced_filters"]["furnishing"] == "fully_furnished"
