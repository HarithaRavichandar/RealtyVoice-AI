# -*- coding: utf-8 -*-
"""CLI for offline, deterministic, versioned historical property enrichment."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.services.property_enrichment import (  # noqa: E402
    EXTRACTION_VERSION,
    resolve_database_url,
    run_property_enrichment,
)


def _parse_property_ids(raw: Optional[str]) -> Optional[list[int]]:
    if not raw:
        return None
    return [int(part.strip()) for part in raw.split(",") if part.strip()]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run offline historical property metadata enrichment (dry-run by default)."
    )
    parser.add_argument(
        "--database",
        required=True,
        help="Path to disposable SQLite DB or SQLAlchemy database URL.",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        default=False,
        help="Persist enrichments to the target database (default is dry-run).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1000,
        help="Batch size per transaction (default: 1000).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional maximum number of property rows to process.",
    )
    parser.add_argument(
        "--property-ids",
        default=None,
        help="Optional comma-separated list of property_id values to process.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        default=False,
        help="Recompute and update existing enrichments even when fingerprint matches.",
    )
    parser.add_argument(
        "--version",
        default=EXTRACTION_VERSION,
        help=f"Extraction version tag (default: {EXTRACTION_VERSION}).",
    )
    parser.add_argument(
        "--include-synthetic",
        action="store_true",
        default=False,
        help="Include synthetic demo records (excluded by default).",
    )
    parser.add_argument(
        "--allow-arbitrary-db",
        action="store_true",
        default=False,
        help="Allow writing to a non-protected database outside disposable naming/temp paths.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    database_url = resolve_database_url(args.database)
    property_ids = _parse_property_ids(args.property_ids)

    report = run_property_enrichment(
        database_url,
        execute=args.execute,
        batch_size=args.batch_size,
        limit=args.limit,
        property_ids=property_ids,
        rebuild=args.rebuild,
        extraction_version=args.version,
        include_synthetic=args.include_synthetic,
        allow_arbitrary_db=args.allow_arbitrary_db,
    )
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
