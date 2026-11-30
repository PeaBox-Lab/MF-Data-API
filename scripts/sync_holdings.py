"""Refresh top portfolio holdings for priority fund cards.

Usage:
    python scripts/sync_holdings.py [--db-path path/to/mfdata.db] [--top 20]

The source is Charlie API's public index of AMC portfolio disclosures. Failures
are logged and skipped so this step never blocks the static site build.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.config import load_settings  # noqa: E402
from pipeline.holdings import sync_holdings  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None, help="SQLite database (default: settings)")
    parser.add_argument("--top", type=int, default=20, help="Holdings per scheme (default: 20)")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only sync the first N priority schemes (useful for a quick check)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    db_path = Path(args.db_path) if args.db_path else load_settings().db_path
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")

    summary = sync_holdings(
        db_path,
        top_n=args.top,
        log_fn=lambda message: logging.getLogger("holdings").info(message),
        codes=None if args.limit is None else _limited_codes(db_path, args.limit),
    )
    print(
        f"Holdings sync complete: {summary['stored']:,} schemes stored, "
        f"{summary['missing']:,} without data, {summary['errors']:,} errors."
    )


def _limited_codes(db_path: Path, limit: int) -> list[int]:
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    try:
        from pipeline.holdings import priority_codes

        return priority_codes(conn)[:limit]
    finally:
        conn.close()


if __name__ == "__main__":
    main()
