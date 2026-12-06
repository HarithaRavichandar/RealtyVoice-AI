# -*- coding: utf-8 -*-
"""The smoke-test script must be safe by default: a dry run makes no calls."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import check_providers  # noqa: E402


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import httpx

    orig_get = httpx.AsyncClient.get
    orig_send = httpx.AsyncClient.send

    async def safe_get(self, *a, **k):
        if isinstance(getattr(self, "_transport", None), httpx.MockTransport):
            return await orig_get(self, *a, **k)
        raise AssertionError("the dry run must not touch the network")

    async def safe_send(self, *a, **k):
        if isinstance(getattr(self, "_transport", None), httpx.MockTransport):
            return await orig_send(self, *a, **k)
        raise AssertionError("the dry run must not touch the network")

    monkeypatch.setattr(httpx.AsyncClient, "get", safe_get)
    monkeypatch.setattr(httpx.AsyncClient, "send", safe_send)


def test_dry_run_prints_requests_and_makes_no_call(capsys, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "APISH_API_KEY", "sk-secret-123")
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "sk-scrappa-456")
    assert check_providers.main(["--provider", "all"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "no call made" in out
    assert "magicbricks/v1/search" in out and "nobroker/v1/search" in out and "squareyards/v1/search" in out
    assert "sk-secret-123" not in out and "sk-scrappa-456" not in out


def test_nobroker_dry_run_builds_buy_request_without_extra_config(capsys):
    assert check_providers.main(["--provider", "nobroker"]) == 0
    out = capsys.readouterr().out
    assert "nobroker/v1/search" in out
    assert "'kind': 'buy'" in out and "'location': 'Whitefield'" in out


def test_missing_key_skips_the_portal(capsys, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "")
    check_providers.main(["--provider", "squareyards", "--yes"])
    assert "no API key configured" in capsys.readouterr().out


def test_field_gaps_counts_empty_fields():
    class L:
        title, url, price = "a", None, 5

    gaps = check_providers.field_gaps([L(), L()])
    assert gaps["url"] == 2 and gaps["title"] == 0 and gaps["price"] == 0


# ---------------------------------------------------------------------------
# Opt-in diagnostic capture (offline mocked transport only)
# ---------------------------------------------------------------------------

def _mock_mb_payload():
    return {
        "city": "Bangalore",
        "purpose": "sale",
        "page": 1,
        "total": 1633,
        "count": 2,
        "next_page": 2,
        "cached": False,
        "credits_used": 1,
        "applied_filters": {
            "type": None,
            "locality": "Whitefield",
            "bedrooms": "2",
            "budget_min": None,
            "budget_max": None,
            "sort": "relevance",
        },
        "results": [
            {
                "id": "MB101",
                "url": "https://www.magicbricks.com/propertyDetails/x&id=MB101",
                "title": "2 BHK Flat in Whitefield",
                "purpose": "Sale",
                "type": "Apartment",
                "price": 9500000,
                "price_text": "95 Lac",
                "currency": "INR",
                "bedrooms": 2,
                "bathrooms": None,
                "carpet_area": None,
                "carpet_area_unit": None,
                "covered_area": 1240,
                "covered_area_unit": "Sq-ft",
                "plot_area": 0,
                "plot_area_unit": "",
                "floor": None,
                "total_floors": None,
                "locality": "Whitefield",
                "city": "Bangalore",
                "advertiser": {
                    "type": "Agent",
                    "name": "SECRET_AGENT_NAME",
                    "contact_name": "SECRET_CONTACT",
                    "phone": "+91-9999900000",
                    "email": "agent@example.test",
                },
                "mystery_nested": {"secret_val": "DO_NOT_LEAK_VALUE"},
            },
            {
                "id": "MB102",
                "url": "javascript:alert(1)",
                "title": "2 BHK Flat in Kadugodi",
                "purpose": "Sale",
                "type": "Apartment",
                "price": 8200000,
                "bedrooms": 2,
                "bathrooms": 2,
                "carpet_area": 980,
                "carpet_area_unit": "Sq-ft",
                "covered_area": None,
                "covered_area_unit": None,
                "plot_area": None,
                "plot_area_unit": None,
                "floor": "3",
                "total_floors": 10,
                "locality": "Kadugodi",
                "city": "Bangalore",
                "address": "SECRET_STREET_ADDRESS_42, Kadugodi, Bangalore",
            },
        ],
    }


def _patch_mocked_magicbricks(monkeypatch, payload):
    import httpx
    from backend import config
    from backend.services.inventory.portal_adapters import MagicbricksProvider

    monkeypatch.setattr(config, "APISH_API_KEY", "sk-secret-diag-key")
    monkeypatch.setattr(config, "MAGICBRICKS_BASE_URL", "https://api.api.sh/magicbricks/v1")

    def fake_build_provider(name, nobroker_kind=None, diagnostic_hook=None):
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=payload))
        return MagicbricksProvider(
            config.APISH_API_KEY,
            base_url=config.MAGICBRICKS_BASE_URL,
            client=httpx.AsyncClient(transport=transport),
            diagnostic_hook=diagnostic_hook,
        )

    monkeypatch.setattr(check_providers, "build_provider", fake_build_provider)


def test_diagnostics_disabled_by_default_and_no_raw_in_result(tmp_path, monkeypatch):
    import asyncio
    import httpx
    from backend.services.inventory import SearchCriteria
    from backend.services.inventory.portal_adapters import MagicbricksProvider

    payload = _mock_mb_payload()
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
    p = MagicbricksProvider("sk-secret", client=client)
    assert p._diagnostic_hook is None
    res = asyncio.run(p.search(SearchCriteria(location="Whitefield, Bangalore")))
    assert not hasattr(res, "raw")
    assert all(not hasattr(item, "raw") for item in res.listings)

    _patch_mocked_magicbricks(monkeypatch, payload)
    assert check_providers.main(["--provider", "magicbricks", "--yes"]) == 0
    assert list(tmp_path.iterdir()) == []


def test_dump_diagnostics_without_yes_is_rejected_before_any_call(tmp_path, monkeypatch, capsys):
    from backend import config

    monkeypatch.setattr(config, "APISH_API_KEY", "sk-secret-diag-key")
    out_file = tmp_path / "diag.json"
    rc = check_providers.main([
        "--provider", "magicbricks", "--dump-diagnostics", str(out_file)
    ])
    assert rc != 0
    assert not out_file.exists()
    assert "--yes" in capsys.readouterr().err


def test_dump_diagnostics_captures_metadata_fields_exclusions_and_privacy(tmp_path, monkeypatch):
    import json
    from datetime import datetime

    payload = _mock_mb_payload()
    _patch_mocked_magicbricks(monkeypatch, payload)
    out_file = tmp_path / "mb_diag.json"
    rc = check_providers.main([
        "--provider", "magicbricks", "--yes", "--dump-diagnostics", str(out_file)
    ])
    assert rc == 0
    raw_text = out_file.read_text(encoding="utf-8")
    data = json.loads(raw_text)

    # Secrets, headers, and PII must never appear.
    for forbidden in (
        "sk-secret-diag-key", "x-api-key", "Authorization",
        "SECRET_AGENT_NAME", "SECRET_CONTACT", "+91-9999900000",
        "agent@example.test", "DO_NOT_LEAK_VALUE", "SECRET_STREET_ADDRESS_42",
    ):
        assert forbidden not in raw_text

    # Response metadata
    entry = data["providers"][0]
    assert entry["provider"] == "magicbricks"
    assert entry["endpoint"] == "https://api.api.sh/magicbricks/v1/search"
    ts = datetime.fromisoformat(entry["captured_at"])
    assert ts.tzinfo is not None
    assert "results" in entry["top_level_keys"]
    assert entry["applied_filters"]["locality"] == "Whitefield"
    assert entry["total"] == 1633 and entry["page"] == 1 and entry["next_page"] == 2
    assert entry["cached"] is False and entry["credits_used"] == 1

    # Per-record field diagnostics & separate area fields & unknown fields
    rec0, rec1 = entry["records"]
    assert rec0["status"] == "retained" and rec0["id"] == "MB101"
    assert rec0["url"] == "https://www.magicbricks.com/propertyDetails/x&id=MB101"
    assert rec0["fields"]["bathrooms"] == {"present": True, "type": "NoneType", "state": "null"}
    assert rec0["fields"]["carpet_area"] == {"present": True, "type": "NoneType", "state": "null"}
    assert rec0["fields"]["covered_area"] == {"present": True, "type": "int", "state": "populated"}
    assert rec0["fields"]["covered_area_unit"] == {"present": True, "type": "str", "state": "populated"}
    assert rec0["fields"]["plot_area"] == {"present": True, "type": "int", "state": "populated"}
    assert rec0["fields"]["plot_area_unit"] == {"present": True, "type": "str", "state": "empty"}
    assert rec0["fields"]["floor"] == {"present": True, "type": "NoneType", "state": "null"}
    assert rec0["unknown_fields"] == {"mystery_nested": "dict"}

    # Locality exclusions
    assert len(entry["locality_exclusions"]) == 1
    excl = entry["locality_exclusions"][0]
    assert excl["id"] == "MB102"
    assert excl["locality"] == "Kadugodi" and excl["city"] == "Bangalore"
    assert excl["url"] is None  # non-HTTP(S) URL rejected
    assert excl["location_fields"]["address"]["type"] == "str"


def test_dump_diagnostics_does_not_overwrite_existing_file(tmp_path, monkeypatch, capsys):
    payload = _mock_mb_payload()
    called = []

    def fail_if_called(*a, **k):
        called.append(True)
        raise AssertionError("provider must not be built if destination exists")

    monkeypatch.setattr(check_providers, "build_provider", fail_if_called)
    out_file = tmp_path / "existing.json"
    out_file.write_text('{"keep": true}\n', encoding="utf-8")

    rc = check_providers.main([
        "--provider", "magicbricks", "--yes", "--dump-diagnostics", str(out_file)
    ])
    assert rc != 0
    assert called == []
    assert out_file.read_text(encoding="utf-8") == '{"keep": true}\n'
    assert "already exists" in capsys.readouterr().err


def test_failed_atomic_write_leaves_no_partial_files(tmp_path, monkeypatch):
    import os

    dest = tmp_path / "diag.json"

    def boom_link(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "link", boom_link)
    with pytest.raises(OSError, match="disk full"):
        check_providers.write_diagnostics_atomic(dest, {"ok": True})
    assert list(tmp_path.iterdir()) == []


def test_atomic_write_rejects_concurrent_destination_creation(tmp_path, monkeypatch):
    import os

    dest = tmp_path / "race.json"
    real_link = os.link

    def racing_link(src, dst):
        # Simulate another process creating the destination after dest.exists() passed.
        Path(dst).write_text('{"winner": "other_process"}\n', encoding="utf-8")
        return real_link(src, dst)

    monkeypatch.setattr(os, "link", racing_link)
    with pytest.raises(FileExistsError):
        check_providers.write_diagnostics_atomic(dest, {"winner": "this_process"})
    assert dest.read_text(encoding="utf-8") == '{"winner": "other_process"}\n'
    # Temporary file must be cleaned up, leaving only the winning file.
    assert [p.name for p in tmp_path.iterdir()] == ["race.json"]


@pytest.mark.parametrize(
    "raw_url, expected",
    [
        (
            "https://www.magicbricks.com/propertyDetails/x?api_key=sk-123&id=99",
            "https://www.magicbricks.com/propertyDetails/x",
        ),
        (
            "https://www.magicbricks.com/p/1?email=lead@example.com&phone=99999",
            "https://www.magicbricks.com/p/1",
        ),
        (
            "https://www.magicbricks.com/p/1#contact-section",
            "https://www.magicbricks.com/p/1",
        ),
        (
            "http://user:secretpass@www.magicbricks.com:8080/p/1?token=abc#frag",
            "http://www.magicbricks.com:8080/p/1",
        ),
        ("javascript:alert(1)", None),
        ("ftp://example.com/a", None),
        ("file:///etc/passwd", None),
        ("https://host:badport/a", None),
        ("https://host:99999/a", None),
        ("https:///nohost", None),
        ("https://example.com/bad\npath", None),
        ("", None),
        (None, None),
    ],
)
def test_safe_http_url_strips_sensitive_components_and_rejects_invalid(raw_url, expected):
    assert check_providers._safe_http_url(raw_url) == expected


def test_smoke_test_applies_local_bedroom_filtering_and_separates_counts(monkeypatch, capsys):
    import httpx
    from backend import config
    from backend.services.inventory.portal_adapters import NoBrokerProvider

    payload = {
        "total": 926, "page": 1, "count": 3, "next_page": 2, "cached": False, "credits_used": 1,
        "results": [
            {
                "id": "nb-2", "url": "https://www.nobroker.in/property/buy/2",
                "title": "2 BHK Flat in Whitefield", "kind": "sell", "type": "2 BHK",
                "price": 9000000, "locality": "Whitefield", "city": "bangalore", "size_sqft": 1200,
            },
            {
                "id": "nb-3", "url": "https://www.nobroker.in/property/buy/3",
                "title": "3 BHK Flat in Whitefield", "kind": "sell", "type": "3 BHK",
                "price": 13000000, "locality": "Whitefield", "city": "bangalore", "size_sqft": 1600,
            },
            {
                "id": "nb-4", "url": "https://www.nobroker.in/property/buy/4",
                "title": "4 BHK Flat in Whitefield", "kind": "sell", "type": "4 BHK",
                "price": 21000000, "locality": "Whitefield", "city": "bangalore", "size_sqft": 2200,
            },
        ],
    }
    monkeypatch.setattr(config, "APISH_API_KEY", "sk-secret-nb")

    def fake_build(name, diagnostic_hook=None):
        transport = httpx.MockTransport(lambda r: httpx.Response(200, json=payload))
        return NoBrokerProvider(
            config.APISH_API_KEY,
            client=httpx.AsyncClient(transport=transport),
            diagnostic_hook=diagnostic_hook,
        )

    monkeypatch.setattr(check_providers, "build_provider", fake_build)
    rc = check_providers.main([
        "--provider", "nobroker", "--location", "Whitefield, Bangalore",
        "--configuration", "2 BHK", "--yes",
    ])
    assert rc == 0
    out = capsys.readouterr().out
    assert "raw provider listings: 3" in out
    assert "after local filtering: 1" in out
    assert "'bedrooms_mismatch': 2" in out
    assert "2 BHK Flat in Whitefield" in out
    assert "3 BHK Flat in Whitefield" not in out
    assert "4 BHK Flat in Whitefield" not in out


def test_purpose_diagnostics_counts_normalized_tokens_safely():
    entry = check_providers.build_diagnostic_entry({
        "provider": "nobroker",
        "endpoint": "https://api.api.sh/nobroker/v1/search",
        "body": {"total": 7, "page": 1, "next_page": None, "cached": False, "credits_used": 1},
        "records": [
            {"index": 0, "status": "retained", "reason": None, "record": {"id": "1", "kind": "sell"}},
            {"index": 1, "status": "retained", "reason": None, "record": {"id": "2", "kind": "BUY"}},
            {"index": 2, "status": "excluded", "reason": "wrong_purpose", "record": {"id": "3", "purpose": "Sale"}},
            {"index": 3, "status": "excluded", "reason": "wrong_purpose", "record": {"id": "4", "kind": None}},
            {"index": 4, "status": "excluded", "reason": "wrong_purpose", "record": {"id": "5"}},
            {"index": 5, "status": "excluded", "reason": "wrong_purpose", "record": {"id": "6", "kind": 123}},
            {"index": 6, "status": "excluded", "reason": "wrong_purpose", "record": {"id": "7", "kind": "agent@example.com +9199999"}},
        ],
    })
    assert entry["purpose_counts"] == {
        "<missing>": 1,
        "<non_str:int>": 1,
        "<null>": 1,
        "<unexpected_string>": 1,
        "BUY": 1,
        "SALE": 1,
        "SELL": 1,
    }
    assert "agent@example.com" not in str(entry)
