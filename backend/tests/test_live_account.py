# -*- coding: utf-8 -*-
"""Account balance check against mocked responses (no real API.SH calls)."""

import httpx
import pytest

from backend.services.inventory.account import (
    account_url,
    fetch_account_balance,
    parse_account,
    reconcile,
)
from backend.services.inventory.errors import (
    InventoryAPIError,
    InventoryAuthError,
    InventoryConfigError,
    InventoryNetworkError,
    InventoryResponseError,
    InventoryTimeoutError,
)

SECRET = "ash_live_TOPSECRETKEY"
BASE = "https://api.api.sh/99acres/v1"
BODY = {
    "success": True,
    "account": {"id": "x", "status": "active", "unlimited": False},
    "credits": {"total": 990, "free": 990, "plan": 0, "payg": 0,
                "free_resets_at": "2026-12-27T12:02:07.652Z"},
    "plan": None,
    "spend": {"today": 3, "this_month": 10, "daily_limit": None,
              "monthly_limit": None, "period": "UTC"},
    "key": {"id": "k", "name": "realtyvoice", "prefix": "ash_live_HHX7"},
}


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_account_url_uses_host_root():
    assert account_url(BASE) == "https://api.api.sh/v1/account"
    with pytest.raises(InventoryConfigError):
        account_url("not a url")


def test_parse_real_shaped_response():
    b = parse_account(BODY)
    assert (b.credits_total, b.credits_free, b.spent_today, b.spent_this_month) == (990, 990, 3, 10)
    assert b.daily_limit is None and b.key_prefix == "ash_live_HHX7"


def test_parse_missing_fields_are_none_not_guessed():
    b = parse_account({"success": True})
    assert b.credits_total is None and b.spent_today is None
    with pytest.raises(InventoryResponseError):
        parse_account({"success": False})
    with pytest.raises(InventoryResponseError):
        parse_account([])


@pytest.mark.asyncio
async def test_fetch_sends_key_header_to_account_url():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-api-key")
        return httpx.Response(200, json=BODY)

    b = await fetch_account_balance(SECRET, BASE, client=_client(handler))
    assert seen == {"url": "https://api.api.sh/v1/account", "key": SECRET}
    assert b.credits_total == 990


@pytest.mark.asyncio
async def test_fetch_errors_never_leak_the_key():
    with pytest.raises(InventoryConfigError):
        await fetch_account_balance("", BASE, client=_client(lambda r: httpx.Response(200)))
    with pytest.raises(InventoryAuthError):
        await fetch_account_balance(SECRET, BASE, client=_client(lambda r: httpx.Response(401)))
    with pytest.raises(InventoryAPIError):
        await fetch_account_balance(SECRET, BASE, client=_client(lambda r: httpx.Response(500)))
    with pytest.raises(InventoryResponseError):
        await fetch_account_balance(SECRET, BASE, client=_client(lambda r: httpx.Response(200, text="no")))

    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def down(request):
        raise httpx.ConnectError(SECRET, request=request)

    with pytest.raises(InventoryTimeoutError):
        await fetch_account_balance(SECRET, BASE, client=_client(timeout))
    with pytest.raises(InventoryNetworkError) as info:
        await fetch_account_balance(SECRET, BASE, client=_client(down))
    assert SECRET not in str(info.value)


def test_reconcile():
    b = parse_account(BODY)
    assert reconcile(3, b).matches is True
    r = reconcile(1, b)
    assert r.matches is False and r.difference == 2
    assert reconcile(1, parse_account({"success": True})).matches is None
