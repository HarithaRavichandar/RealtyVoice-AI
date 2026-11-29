# -*- coding: utf-8 -*-
"""Read-only operator endpoints: provider usage and the compliance register.

Disabled (404) unless ADMIN_API_TOKEN is set. The token is sent in the
``x-admin-token`` header and compared in constant time. Responses contain
counts, statuses and notes only: never keys, request bodies or listing text.
"""

from __future__ import annotations

import hmac
import os

from fastapi import APIRouter, Header, HTTPException

from .services.inventory.provider_registry import register_summary
from .services.inventory.usage import USAGE

router = APIRouter(prefix="/admin", tags=["admin"])


def _check(token: str | None) -> None:
    expected = os.getenv("ADMIN_API_TOKEN", "").strip()
    if not expected:
        raise HTTPException(status_code=404, detail="Not found")
    if not token or not hmac.compare_digest(token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Unauthorized")


@router.get("/provider-usage")
def provider_usage(x_admin_token: str | None = Header(default=None)):
    _check(x_admin_token)
    return {"usage": USAGE.snapshot(), "register": register_summary()}
