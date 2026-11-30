"""Import tracked local snapshots into the NAV database (no network calls).

Usage:
    python scripts/import_charlie.py [--dir data/charlie] [--db-path path/to/mfdata.db]
    python scripts/import_charlie.py --check
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.charlie import DATA_DIR, import_processed, snapshot_status  # noqa: E402
from pipeline.config import load_settings  # noqa: E402

LOG = logging.getLogger("charlie-import")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, default=DATA_DIR, help="Snapshot directory")
    parser.add_argument("--db-path", type=Path, default=None, help="SQLite database")
    parser.add_argument("--check", action="store_true", help="Show snapshot freshness only")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.check:
        for row in snapshot_status(args.dir):
            print(
                f"{row['dataset']:<10} {row['fetchedAt'] or '-':<26} "
                f"records={row['records']:>9,} processed={row['processedAt'] or '-'}"
            )
        return

    db_path = args.db_path or load_settings().db_path
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")
    totals = import_processed(db_path, data_dir=args.dir, log_fn=LOG.info)
    print(
        "Local snapshot import complete: "
        f"{totals['details']:,} details, {totals['holdings']:,} holdings, "
        f"{totals['aum']:,} AAUM rows."
    )


if __name__ == "__main__":
    main()
