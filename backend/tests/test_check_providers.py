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

    def boom(*a, **k):
        raise AssertionError("the dry run must not touch the network")

    monkeypatch.setattr(httpx.AsyncClient, "get", boom)
    monkeypatch.setattr(httpx.AsyncClient, "send", boom)


def test_dry_run_prints_requests_and_makes_no_call(capsys, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "APISH_API_KEY", "sk-secret-123")
    monkeypatch.setattr(config, "SCRAPPA_API_KEY", "sk-scrappa-456")
    assert check_providers.main(["--provider", "all", "--nobroker-kind", "SELL"]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "no call made" in out
    assert "magicbricks/v1/search" in out and "squareyards/v1/search" in out
    assert "sk-secret-123" not in out and "sk-scrappa-456" not in out


def test_nobroker_without_a_buy_value_explains_itself(capsys, monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "NOBROKER_SALE_KIND", "")
    check_providers.main(["--provider", "nobroker"])
    assert "NOBROKER_SALE_KIND" in capsys.readouterr().out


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
