# -*- coding: utf-8 -*-
"""Free API.SH account balance check (``GET /v1/account``).

The endpoint costs no credits. It is used only to compare our own ledger with
the provider's real balance; it is never called during a conversation turn.
Field names follow a real response (account/credits/spend). Anything missing
or of an unexpected type is reported as ``None``, not guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import urlsplit

import httpx

from .errors import (
    InventoryAPIError,
    InventoryAuthError,
    InventoryConfigError,
    InventoryNetworkError,
    InventoryResponseError,
    InventoryTimeoutError,
)

ACCOUNT_TIMEOUT_SECONDS = 30.0


@dataclass(frozen=True)
class AccountBalance:
    credits_total: Optional[int]
    credits_free: Optional[int]
    credits_plan: Optional[int]
    credits_payg: Optional[int]
    spent_today: Optional[int]
    spent_this_month: Optional[int]
    daily_limit: Optional[int]
    monthly_limit: Optional[int]
    free_resets_at: Optional[str]
    key_prefix: Optional[str]  # public prefix only, never the key


def account_url(base_url: str) -> str:
    """``https://host/99acres/v1`` -> ``https://host/v1/account``."""
    parts = urlsplit(base_url)
    if not parts.scheme or not parts.netloc:
        raise InventoryConfigError("APISH_BASE_URL is not a valid URL")
    return f"{parts.scheme}://{parts.netloc}/v1/account"


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _str(value: Any) -> Optional[str]:
    return value if isinstance(value, str) else None


def parse_account(body: Any) -> AccountBalance:
    if not isinstance(body, dict) or body.get("success") is not True:
        raise InventoryResponseError("the account response was not a success object")
    credits = body.get("credits") if isinstance(body.get("credits"), dict) else {}
    spend = body.get("spend") if isinstance(body.get("spend"), dict) else {}
    key = body.get("key") if isinstance(body.get("key"), dict) else {}
    return AccountBalance(
        credits_total=_int(credits.get("total")),
        credits_free=_int(credits.get("free")),
        credits_plan=_int(credits.get("plan")),
        credits_payg=_int(credits.get("payg")),
        spent_today=_int(spend.get("today")),
        spent_this_month=_int(spend.get("this_month")),
        daily_limit=_int(spend.get("daily_limit")),
        monthly_limit=_int(spend.get("monthly_limit")),
        free_resets_at=_str(credits.get("free_resets_at")),
        key_prefix=_str(key.get("prefix")),
    )


async def fetch_account_balance(
    api_key: str,
    base_url: str,
    *,
    client: Optional[httpx.AsyncClient] = None,
    timeout: float = ACCOUNT_TIMEOUT_SECONDS,
) -> AccountBalance:
    key = (api_key or "").strip()
    if not key:
        raise InventoryConfigError("APISH_API_KEY is not configured")
    url = account_url(base_url)
    owns = client is None
    http = client or httpx.AsyncClient(timeout=timeout)
    try:
        response = await http.get(url, headers={"x-api-key": key}, timeout=timeout)
    except httpx.TimeoutException:
        raise InventoryTimeoutError("the account check timed out") from None
    except httpx.HTTPError as exc:
        raise InventoryNetworkError(
            f"could not reach the account endpoint ({type(exc).__name__})"
        ) from None
    finally:
        if owns:
            await http.aclose()
    if response.status_code in (401, 403):
        raise InventoryAuthError("the account endpoint rejected the credentials")
    if response.status_code >= 400:
        raise InventoryAPIError(response.status_code, "")
    try:
        body = response.json()
    except ValueError:
        raise InventoryResponseError("the account response was not valid JSON") from None
    return parse_account(body)


@dataclass(frozen=True)
class Reconciliation:
    ledger_credits: int
    provider_spent_today: Optional[int]
    difference: Optional[int]  # provider minus ledger; positive = provider charged more
    matches: Optional[bool]


def reconcile(ledger_credits: int, balance: AccountBalance) -> Reconciliation:
    """Compare credits our ledger recorded for the same UTC day with the provider's.

    The caller must pass only ledger entries from the current UTC day; the
    provider figure also includes calls made outside the app (scripts, tests).
    """
    spent = balance.spent_today
    if spent is None:
        return Reconciliation(ledger_credits, None, None, None)
    return Reconciliation(ledger_credits, spent, spent - ledger_credits, spent == ledger_credits)
