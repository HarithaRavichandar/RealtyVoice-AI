# -*- coding: utf-8 -*-
"""One-call smoke test for the extra portal adapters.

Safe by default: without ``--yes`` it only prints what WOULD be sent and what it
would cost. With ``--yes`` it makes exactly ONE search per chosen portal (no
retries, no pagination) and prints a summary so we can check the adapter
against the real service: counts, credits, and which fields came back empty.

Never prints API keys. Reads keys the same way the app does (backend.config).

    python check_providers.py                       # dry run, all three
    python check_providers.py --provider magicbricks --yes
    python check_providers.py --provider nobroker --yes
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.parse import urlparse, urlunparse

PROVIDERS = ("magicbricks", "nobroker", "squareyards")
FIELDS = (
    "title", "url", "price", "price_text", "bedrooms", "bathrooms",
    "area_text", "carpet_sqft", "locality", "city", "furnishing",
    "possession_text", "floor", "latitude", "longitude",
)
INSPECTED_RECORD_FIELDS = (
    "bathrooms",
    "carpet_area",
    "carpet_area_unit",
    "covered_area",
    "covered_area_unit",
    "plot_area",
    "plot_area_unit",
    "floor",
    "total_floors",
    "locality",
    "city",
    "id",
    "url",
)
KNOWN_RECORD_FIELDS = frozenset(INSPECTED_RECORD_FIELDS) | frozenset({
    "title", "purpose", "type", "type_code", "type_group", "price", "price_text",
    "currency", "price_per_sqft", "bedrooms", "balconies", "furnishing",
    "transaction", "possession", "age", "facing", "tenants_preferred",
    "locality_id", "city_id", "address", "latitude", "longitude", "project",
    "rera", "description", "summary", "advertiser",
})
LOCATION_DIAGNOSTIC_FIELDS = (
    "locality", "locality_id", "city", "city_id", "address", "latitude", "longitude",
)
ALLOWED_FILTER_KEYS = (
    "type", "locality", "bedrooms", "budget_min", "budget_max",
    "furnishing", "status", "verified", "rera", "sort",
)


def _safe_http_url(value: Any) -> Optional[str]:
    """Return a sanitized HTTP/HTTPS URL without credentials, query, or fragment."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or any(ch.isspace() or ord(ch) < 32 for ch in text):
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    hostname = parsed.hostname
    if not hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None and not (1 <= port <= 65535):
        return None
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{host_part}:{port}" if port is not None else host_part
    return urlunparse((scheme, netloc, parsed.path or "", "", "", ""))


def _field_state(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, str):
        return "empty" if not value.strip() else "populated"
    if isinstance(value, (list, dict, tuple, set)):
        return "empty" if len(value) == 0 else "populated"
    return "populated"


def _field_summary(record: Mapping[str, Any], key: str) -> Dict[str, Any]:
    present = key in record
    value = record.get(key)
    return {
        "present": present,
        "type": type(value).__name__,
        "state": _field_state(value),
    }


def _safe_applied_filters(raw: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, Mapping):
        return None
    out: Dict[str, Any] = {}
    for key in ALLOWED_FILTER_KEYS:
        if key not in raw:
            continue
        val = raw[key]
        if val is None or isinstance(val, (bool, int, float, str)):
            out[key] = val
        elif isinstance(val, list) and all(
            v is None or isinstance(v, (bool, int, float, str)) for v in val
        ):
            out[key] = list(val)
    return out


def _int_or_none(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


_SAFE_PURPOSE_RE = re.compile(r"^[A-Za-z0-9 _-]{1,32}$")


def _purpose_diagnostic_token(record: Mapping[str, Any]) -> str:
    """Return a safe, normalized purpose/kind token without exposing PII or arbitrary text."""
    saw_null = False
    for key in ("purpose", "kind"):
        if key not in record:
            continue
        val = record.get(key)
        if val is None:
            saw_null = True
            continue
        if isinstance(val, str):
            text = val.strip()
            if not text:
                return "<empty>"
            if _SAFE_PURPOSE_RE.fullmatch(text):
                return text.upper()
            return "<unexpected_string>"
        return f"<non_str:{type(val).__name__}>"
    return "<null>" if saw_null else "<missing>"


def build_diagnostic_entry(event: Mapping[str, Any]) -> Dict[str, Any]:
    """Build a sanitized, allowlisted diagnostic summary from one provider call."""
    from backend.services.inventory.normalize import _id_text, _text
    from backend.services.inventory.portal_adapters import EXCLUDED_LOCALITY_NOT_MATCHED

    body = event.get("body") if isinstance(event.get("body"), Mapping) else {}
    captured_at = datetime.now(timezone.utc).isoformat()
    records_out: List[Dict[str, Any]] = []
    exclusions_out: List[Dict[str, Any]] = []
    purpose_counts: Dict[str, int] = {}

    for item in event.get("records") or []:
        index = item.get("index")
        status = item.get("status")
        reason = item.get("reason")
        rec = item.get("record")
        if not isinstance(rec, Mapping):
            purpose_counts["<non_object>"] = purpose_counts.get("<non_object>", 0) + 1
            records_out.append({
                "index": index,
                "status": status,
                "exclusion_reason": reason,
                "id": None,
                "url": None,
                "locality": None,
                "fields": {},
                "unknown_fields": {},
            })
            continue

        token = _purpose_diagnostic_token(rec)
        purpose_counts[token] = purpose_counts.get(token, 0) + 1

        rec_id = _id_text(rec.get("id"))
        rec_url = _safe_http_url(rec.get("url"))
        rec_locality = _text(rec.get("locality"))
        fields = {key: _field_summary(rec, key) for key in INSPECTED_RECORD_FIELDS}
        unknown_fields = {
            str(k): type(v).__name__
            for k, v in rec.items()
            if k not in KNOWN_RECORD_FIELDS
        }
        records_out.append({
            "index": index,
            "status": status,
            "exclusion_reason": reason,
            "id": rec_id,
            "url": rec_url,
            "locality": rec_locality,
            "fields": fields,
            "unknown_fields": unknown_fields,
        })

        if reason == EXCLUDED_LOCALITY_NOT_MATCHED:
            exclusions_out.append({
                "index": index,
                "id": rec_id,
                "locality": rec_locality,
                "city": _text(rec.get("city")),
                "url": rec_url,
                "location_fields": {
                    key: _field_summary(rec, key)
                    for key in LOCATION_DIAGNOSTIC_FIELDS
                },
            })

    return {
        "provider": event.get("provider"),
        "endpoint": event.get("endpoint"),
        "captured_at": captured_at,
        "top_level_keys": sorted(str(k) for k in body.keys()),
        "applied_filters": _safe_applied_filters(body.get("applied_filters")),
        "total": _int_or_none(body.get("total")),
        "page": _int_or_none(body.get("page")),
        "next_page": _int_or_none(body.get("next_page")),
        "cached": body.get("cached") if isinstance(body.get("cached"), bool) else None,
        "credits_used": _int_or_none(body.get("credits_used")),
        "purpose_counts": dict(sorted(purpose_counts.items())),
        "records": records_out,
        "locality_exclusions": exclusions_out,
    }


def write_diagnostics_atomic(dest: Path, payload: Mapping[str, Any]) -> None:
    """Write diagnostics JSON atomically without overwriting an existing file."""
    if dest.exists():
        raise FileExistsError(f"diagnostic destination already exists: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(dest.parent),
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            json.dump(payload, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.link(tmp_path, dest)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def build_provider(
    name: str,
    diagnostic_hook: Optional[Callable[[Dict[str, Any]], None]] = None,
):
    from backend import config
    from backend.services.inventory.portal_adapters import (
        MagicbricksProvider,
        NoBrokerProvider,
        SquareYardsProvider,
    )

    timeout = config.APISH_TIMEOUT_SECONDS
    if name == "magicbricks":
        return MagicbricksProvider(
            config.APISH_API_KEY,
            base_url=config.MAGICBRICKS_BASE_URL,
            timeout=timeout,
            diagnostic_hook=diagnostic_hook,
        )
    if name == "nobroker":
        return NoBrokerProvider(
            config.APISH_API_KEY,
            base_url=config.NOBROKER_BASE_URL,
            timeout=timeout,
            diagnostic_hook=diagnostic_hook,
        )
    return SquareYardsProvider(
        config.SCRAPPA_API_KEY,
        base_url=config.SQUAREYARDS_BASE_URL,
        timeout=timeout,
        diagnostic_hook=diagnostic_hook,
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


async def run_one(
    name: str,
    criteria,
    go: bool,
    diagnostic_hook: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> None:
    provider = build_provider(name, diagnostic_hook=diagnostic_hook)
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
    from backend.services.inventory.service import InventorySearchService

    filtered = InventorySearchService._postprocess(result, criteria, True)
    print(f"raw provider listings: {len(result.listings)}  excluded: {dict(result.excluded)}")
    print(f"after local filtering: {len(filtered.listings)}  excluded: {dict(filtered.excluded)}")
    print(f"upstream_total: {result.upstream_total}  next_page: {result.upstream_next_page}  "
          f"credits_used: {result.credits_used}  cached: {result.cached}")
    if result.notes:
        print(f"notes: {list(result.notes)}")
    for item in filtered.listings[:3]:
        print("  -", {f: getattr(item, f, None) for f in ("title", "price_text", "price",
              "bedrooms", "area_text", "locality", "possession_text")})
    if filtered.listings:
        gaps = field_gaps(list(filtered.listings))
        empty = {k: v for k, v in gaps.items() if v}
        print(f"fields empty (count of {len(filtered.listings)}): {empty or 'none'}")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--provider", choices=PROVIDERS + ("all",), default="all")
    ap.add_argument("--location", default="Whitefield, Bangalore")
    ap.add_argument("--configuration", default="2 BHK")
    ap.add_argument("--yes", action="store_true", help="actually spend one call per portal")
    ap.add_argument(
        "--dump-diagnostics",
        default=None,
        metavar="PATH",
        help="opt-in sanitized diagnostic JSON output path (requires --yes; never overwrites)",
    )
    args = ap.parse_args(argv)

    diag_dest: Optional[Path] = Path(args.dump_diagnostics) if args.dump_diagnostics else None
    if diag_dest is not None and not args.yes:
        print(
            "error: --dump-diagnostics requires --yes (no call made)",
            file=sys.stderr,
        )
        return 2
    if diag_dest is not None and diag_dest.exists():
        print(
            f"error: diagnostic file already exists and will not be overwritten: {diag_dest}",
            file=sys.stderr,
        )
        return 2

    from backend.services.inventory import SearchCriteria

    criteria = SearchCriteria(location=args.location, configuration=args.configuration)
    names = PROVIDERS if args.provider == "all" else (args.provider,)
    print(f"search: {args.location!r}, {args.configuration!r}  "
          f"{'LIVE CALLS' if args.yes else 'DRY RUN'}")

    captured: List[Dict[str, Any]] = []
    hook = (
        (lambda event: captured.append(build_diagnostic_entry(event)))
        if diag_dest is not None
        else None
    )

    async def go() -> None:
        for name in names:
            await run_one(name, criteria, args.yes, diagnostic_hook=hook)

    asyncio.run(go())
    if diag_dest is not None and captured:
        try:
            write_diagnostics_atomic(
                diag_dest,
                {
                    "captured_at": datetime.now(timezone.utc).isoformat(),
                    "providers": captured,
                },
            )
        except Exception as exc:
            print(f"error: failed to write diagnostics: {exc}", file=sys.stderr)
            return 2
        print(f"diagnostics written to: {diag_dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
