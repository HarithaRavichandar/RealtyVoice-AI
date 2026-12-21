# -*- coding: utf-8 -*-
"""Phase 7C isolated backend integration tests for details, comparison, pagination, and coverage."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List

from backend.models import Property
from backend.tests.test_multi_turn_conversations import chat, say, tool  # noqa: F811
from backend.tests.test_phase6h2_agent_e2e import _enable_all_five
from backend.tests.test_phase6h3c_live_pagination import _multi_listing_handler


def test_phase7c_demo_details_comparison_and_pagination_use_deterministic_routes(chat):  # noqa: F811
    with chat.session_factory() as db:
        pids = []
        for i in range(1, 24):
            p = Property(
                project_name=f"Phase7C Heights {i}",
                location="Bengaluru",
                property_type="Apartment",
                configuration="2 BHK",
                price_min=Decimal(str(5500000 + i * 100000)),
                price_max=Decimal(str(5500000 + i * 100000)),
                listing_price=Decimal(str(5500000 + i * 100000)),
                availability_status="available",
                source_name="synthetic",
                description="Demo unit.",
            )
            db.add(p)
            db.flush()
            pids.append(p.property_id)
        db.commit()

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find 2 BHK in Bangalore.",
        tool("search_properties", {"location": "Bangalore", "configuration": "2 BHK"}),
        say("Found demo properties."),
    )
    assert r1["search_outcome"]["status"] == "ok"
    assert r1["search_outcome"]["more_available"] is True
    assert r1["provider_coverage"] is None

    # Exact frontend-generated details request -> deterministic (0 Groq calls)
    r_det = chat.turn(
        sid,
        f"Show me the recorded details of property ID {pids[0]}. Do not search for new properties or change my preferences.",
    )
    assert str(pids[0]) in r_det["reply"]
    assert r_det["search_outcome"]["status"] == "no_search"

    # Exact frontend-generated comparison request -> deterministic (0 Groq calls)
    r_cmp = chat.turn(sid, f"Compare property ID {pids[0]} and property ID {pids[1]}.")
    assert str(pids[0]) in r_cmp["reply"] and str(pids[1]) in r_cmp["reply"]
    assert r_cmp["search_outcome"]["status"] == "no_search"

    # Exact frontend-generated pagination request -> deterministic demo page 2 (0 Groq calls)
    r_more = chat.turn(sid, "Show me more options.")
    assert r_more["search_outcome"]["status"] == "ok"
    ids1 = {p["property_id"] for p in r1["matched_properties"]}
    ids2 = {p["property_id"] for p in r_more["matched_properties"]}
    assert ids1.isdisjoint(ids2)


def test_phase7c_live_details_comparison_cache_pagination_and_coverage(monkeypatch, chat):  # noqa: F811
    seen: List[Dict[str, Any]] = []
    _enable_all_five(monkeypatch, _multi_listing_handler(seen, per_provider_count=3), credits_limit=15)

    sid = chat.new_session()
    r1 = chat.turn(
        sid,
        "Find 2 BHK in Whitefield, Bangalore.",
        tool("search_live_properties", {"location": "Whitefield, Bangalore", "configuration": "2 BHK"}),
        say("Live results."),
    )
    assert len(r1["live_listings"]) == 5
    assert r1["live_listings"][0]["canonical_source"] is not None
    assert r1["provider_coverage"] is not None
    assert len(r1["provider_coverage"]["eligible"]) == 5
    calls_after_p1 = len(seen)

    # Exact frontend-generated live details -> deterministic (0 Groq, 0 provider calls, 0 credits)
    det = chat.turn(sid, "Show me the details of property number 2.")
    assert r1["live_listings"][1]["listing_id"] in det["reply"]
    assert len(seen) == calls_after_p1

    # Exact frontend-generated live comparison -> deterministic (0 Groq, 0 provider calls, 0 credits)
    cmp_r = chat.turn(sid, "Compare properties 1 and 2.")
    assert r1["live_listings"][0]["listing_id"] in cmp_r["reply"]
    assert r1["live_listings"][1]["listing_id"] in cmp_r["reply"]
    assert len(seen) == calls_after_p1

    # Exact frontend-generated pagination -> cache-first continuation (0 provider calls, 0 credits)
    r2 = chat.turn(sid, "Show me more options.")
    assert len(r2["live_listings"]) == 5
    assert r2["search_outcome"]["status"] == "ok"
    assert r2["search_outcome"]["from_cache"] is True
    assert len(seen) == calls_after_p1

    # Read-only state endpoint restores coverage + cache-first batch
    state = chat.client.get(f"/api/conversations/{sid}/state").json()
    assert len(state["live_listings"]) == 5
    assert state["live_listings"][0]["listing_id"] == r2["live_listings"][0]["listing_id"]
    assert state["provider_coverage"] is not None
    assert state["search_outcome"]["from_cache"] is True
