# -*- coding: utf-8 -*-
"""CLI for offline deterministic duplicate detection and property grouping."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.services.property_enrichment import EXTRACTION_VERSION, resolve_database_url  # noqa: E402
from backend.services.property_grouping import (  # noqa: E402
    DETECTION_VERSION,
    run_duplicate_detection,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run offline deterministic duplicate detection and property grouping (dry-run by default)."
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
        help="Persist grouping results to the target database (default is dry-run).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=1000,
        help="Batch size for membership persistence (default: 1000).",
    )
    parser.add_argument(
        "--detection-version",
        default=DETECTION_VERSION,
        help=f"Detection algorithm version tag (default: {DETECTION_VERSION}).",
    )
    parser.add_argument(
        "--enrichment-version",
        default=EXTRACTION_VERSION,
        help=f"Required active enrichment version (default: {EXTRACTION_VERSION}).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Optional maximum number of property rows to analyze.",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        default=False,
        help="Rebuild all groups for the target detection and enrichment versions.",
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

    report = run_duplicate_detection(
        database_url,
        execute=args.execute,
        batch_size=args.batch_size,
        limit=args.limit,
        rebuild=args.rebuild,
        detection_version=args.detection_version,
        enrichment_version=args.enrichment_version,
        include_synthetic=args.include_synthetic,
        allow_arbitrary_db=args.allow_arbitrary_db,
    )
    print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
