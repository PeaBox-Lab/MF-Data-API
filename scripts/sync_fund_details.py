"""Refresh TER and risk metrics for priority fund cards.

Usage:
    python scripts/sync_fund_details.py [--db-path path/to/mfdata.db] [--limit 5]

The source is Charlie API's public TER and metrics endpoints. Failures are
logged and skipped so this step never blocks the static site build.
"""

from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.config import load_settings  # noqa: E402
from pipeline.details import sync_details  # noqa: E402
from pipeline.holdings import priority_codes  # noqa: E402


def _limited_codes(db_path: Path, limit: int) -> list[int]:
    conn = sqlite3.connect(str(db_path))
    try:
        return priority_codes(conn)[:limit]
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None, help="SQLite database (default: settings)")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only sync the first N priority schemes (useful for a quick check)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=None,
        help="Delay between requests in seconds (default: Charlie API safe rate)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    db_path = Path(args.db_path) if args.db_path else load_settings().db_path
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")

    kwargs = {"log_fn": lambda message: logging.getLogger("details").info(message)}
    if args.limit is not None:
        kwargs["codes"] = _limited_codes(db_path, args.limit)
    if args.delay is not None:
        kwargs["delay"] = args.delay
    summary = sync_details(db_path, **kwargs)
    print(
        f"Details sync complete: {summary['stored']:,} schemes stored "
        f"({summary['withTer']:,} with TER, {summary['withRisk']:,} with risk metrics, "
        f"{summary['missing']:,} without data, {summary['errors']:,} errors)."
    )


if __name__ == "__main__":
    main()
