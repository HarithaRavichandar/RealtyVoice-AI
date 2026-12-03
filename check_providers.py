# -*- coding: utf-8 -*-
"""One-call smoke test for the extra portal adapters.

Safe by default: without ``--yes`` it only prints what WOULD be sent and what it
would cost. With ``--yes`` it makes exactly ONE search per chosen portal (no
retries, no pagination) and prints a summary so we can check the adapter
against the real service: counts, credits, and which fields came back empty.

Never prints API keys. Reads keys the same way the app does (backend.config).

    python check_providers.py                       # dry run, all three
    python check_providers.py --provider magicbricks --yes
    python check_providers.py --provider nobroker --nobroker-kind <value> --yes
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any, Dict, List, Optional

PROVIDERS = ("magicbricks", "nobroker", "squareyards")
FIELDS = (
    "title", "url", "price", "price_text", "bedrooms", "bathrooms",
    "area_text", "carpet_sqft", "locality", "city", "furnishing",
    "possession_text", "floor", "latitude", "longitude",
)


def build_provider(name: str, nobroker_kind: Optional[str] = None):
    from backend import config
    from backend.services.inventory.portal_adapters import (
        MagicbricksProvider,
        NoBrokerProvider,
        SquareYardsProvider,
    )

    timeout = config.APISH_TIMEOUT_SECONDS
    if name == "magicbricks":
        return MagicbricksProvider(
            config.APISH_API_KEY, base_url=config.MAGICBRICKS_BASE_URL, timeout=timeout
        )
    if name == "nobroker":
        return NoBrokerProvider(
            config.APISH_API_KEY,
            base_url=config.NOBROKER_BASE_URL,
            sale_kind=nobroker_kind or config.NOBROKER_SALE_KIND,
            timeout=timeout,
        )
    return SquareYardsProvider(
        config.SCRAPPA_API_KEY, base_url=config.SQUAREYARDS_BASE_URL, timeout=timeout
    )


def has_key(name: str) -> bool:
    from backend import config

    return bool(config.SCRAPPA_API_KEY if name == "squareyards" else config.APISH_API_KEY)


def field_gaps(listings: List[Any]) -> Dict[str, int]:
    """How many listings have each field empty."""
    gaps: Dict[str, int] = {}
    for field in FIELDS:
        gaps[field] = sum(1 for item in listings if getattr(item, field, None) in (None, ""))
    return gaps


async def run_one(name: str, criteria, nobroker_kind: Optional[str], go: bool) -> None:
    provider = build_provider(name, nobroker_kind)
    print(f"\n=== {name} ===")
    try:
        params = provider.build_params(criteria)
    except Exception as exc:  # config / request errors are informative
        print(f"cannot build a request: {type(exc).__name__}: {exc}")
        return
    print(f"would send: GET {provider._base_url}/search  params={params}")
    if not has_key(name):
        print("no API key configured for this portal: skipping")
        return
    if not go:
        print("dry run: no call made (add --yes to spend one call)")
        return
    try:
        result = await provider.search(criteria)
    except Exception as exc:
        print(f"CALL FAILED: {type(exc).__name__}: {exc}")
        return
    finally:
        await provider.close()
    print(f"listings kept: {len(result.listings)}  excluded: {dict(result.excluded)}")
    print(f"upstream_total: {result.upstream_total}  next_page: {result.upstream_next_page}  "
          f"credits_used: {result.credits_used}  cached: {result.cached}")
    if result.notes:
        print(f"notes: {list(result.notes)}")
    for item in result.listings[:3]:
        print("  -", {f: getattr(item, f, None) for f in ("title", "price_text", "price",
              "bedrooms", "area_text", "locality", "possession_text")})
    if result.listings:
        gaps = field_gaps(list(result.listings))
        empty = {k: v for k, v in gaps.items() if v}
        print(f"fields empty (count of {len(result.listings)}): {empty or 'none'}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--provider", choices=PROVIDERS + ("all",), default="all")
    ap.add_argument("--location", default="Whitefield, Bangalore")
    ap.add_argument("--configuration", default="2 BHK")
    ap.add_argument("--nobroker-kind", default=None,
                    help="value of NoBroker's `kind` that means buy (from the playground)")
    ap.add_argument("--yes", action="store_true", help="actually spend one call per portal")
    args = ap.parse_args(argv)

    from backend.services.inventory import SearchCriteria

    criteria = SearchCriteria(location=args.location, configuration=args.configuration)
    names = PROVIDERS if args.provider == "all" else (args.provider,)
    print(f"search: {args.location!r}, {args.configuration!r}  "
          f"{'LIVE CALLS' if args.yes else 'DRY RUN'}")

    async def go() -> None:
        for name in names:
            await run_one(name, criteria, args.nobroker_kind, args.yes)

    asyncio.run(go())
    return 0


if __name__ == "__main__":
    sys.exit(main())
