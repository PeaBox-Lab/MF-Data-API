"""Refresh scheme-wise AMFI Average AUM (AAUM) data.

Usage:
    python scripts/sync_aum.py [--db-path path/to/mfdata.db]
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.aum import sync_aum  # noqa: E402
from pipeline.config import load_settings  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None, help="SQLite database (default: settings)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    db_path = Path(args.db_path) if args.db_path else load_settings().db_path
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")

    summary = sync_aum(db_path, log_fn=lambda message: logging.getLogger("aum").info(message))
    print(f"AAUM sync complete: {summary['matched']:,} schemes matched.")


if __name__ == "__main__":
    main()
