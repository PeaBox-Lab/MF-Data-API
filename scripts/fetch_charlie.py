"""Download full public datasets locally, filter them, and upload compact snapshots.

Run this on the laptop. Full responses stay in the Git-ignored ``data/charlie/raw``
directory; only the filtered files in ``data/charlie/processed`` and the manifest
are committed. The GitHub workflow imports those files without network calls.

Usage:
    python scripts/fetch_charlie.py --dataset metrics --commit
    python scripts/fetch_charlie.py --dataset all --commit
    python scripts/fetch_charlie.py --seed-from-db --commit
    python scripts/fetch_charlie.py --check
"""

from __future__ import annotations

import argparse
import logging
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.charlie import (  # noqa: E402
    DATA_DIR,
    DATASETS,
    fetch_dataset,
    process_dataset,
    seed_from_db,
    snapshot_status,
)
from pipeline.config import load_settings  # noqa: E402

LOG = logging.getLogger("charlie")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, text=True, capture_output=True)


def _commit_and_push(data_dir: Path, message: str) -> None:
    added = _run("git", "add", "--", str(data_dir))
    if added.returncode:
        raise SystemExit(f"git add failed: {added.stderr.strip()}")

    changed = _run("git", "diff", "--cached", "--quiet")
    if changed.returncode == 0:
        print("No local snapshot changes to commit.")
        return

    committed = _run("git", "commit", "-m", message)
    if committed.returncode:
        raise SystemExit(f"git commit failed: {committed.stderr.strip()}")
    print(committed.stdout.strip())

    fetched = _run("git", "fetch", "origin", "main")
    if fetched.returncode:
        raise SystemExit(f"git fetch failed: {fetched.stderr.strip()}")

    rebased = _run("git", "rebase", "origin/main")
    if rebased.returncode:
        _run("git", "rebase", "--abort")
        raise SystemExit(f"git rebase failed: {rebased.stderr.strip()}")

    pushed = _run("git", "push", "origin", "HEAD:main")
    if pushed.returncode:
        raise SystemExit(f"git push failed: {pushed.stderr.strip()}")
    print(pushed.stderr.strip() or pushed.stdout.strip())


def _print_status(data_dir: Path) -> None:
    print(f"{'dataset':<10} {'fetched (UTC)':<26} {'age':>5} {'records':>9} processed")
    for row in snapshot_status(data_dir):
        fetched = row["fetchedAt"] or "-"
        age = "-" if row["ageDays"] is None else f"{row['ageDays']}d"
        processed = row["processedAt"] or "-"
        print(f"{row['dataset']:<10} {fetched:<26} {age:>5} {row['records']:>9,} {processed}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        choices=(*DATASETS, "all"),
        help="Public dataset to download and process locally",
    )
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR)
    parser.add_argument("--db-path", type=Path, default=None, help="Local SQLite database")
    parser.add_argument("--limit", type=int, default=None, help="Test only: cap codes/feeds")
    parser.add_argument(
        "--delay",
        type=float,
        default=None,
        help="Delay between requests (default: Charlie safe rate)",
    )
    parser.add_argument("--commit", action="store_true", help="Commit and push tracked snapshots")
    parser.add_argument("--check", action="store_true", help="Show snapshot freshness")
    parser.add_argument("--seed-from-db", action="store_true", help="Seed snapshots from local DB")
    parser.add_argument(
        "--process-only",
        action="store_true",
        help="Reprocess raw files without downloading again",
    )
    args = parser.parse_args()

    if not any((args.dataset, args.check, args.seed_from_db)):
        parser.error("provide --dataset, --check or --seed-from-db")
    if args.process_only and not args.dataset:
        parser.error("--process-only requires --dataset")

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    data_dir = args.data_dir
    db_path = args.db_path or load_settings().db_path
    log_fn = LOG.info

    if args.check:
        _print_status(data_dir)
        return

    if args.seed_from_db:
        if not db_path.exists():
            raise SystemExit(f"Database not found: {db_path}")
        result = seed_from_db(db_path, data_dir=data_dir, log_fn=log_fn)
        print(f"Seeded local snapshots: {result}")
        if args.commit:
            _commit_and_push(data_dir, "chore(data): seed local Charlie snapshots")
        return

    datasets = DATASETS if args.dataset == "all" else (args.dataset,)
    kwargs = {"data_dir": data_dir, "db_path": db_path, "log_fn": log_fn}
    if args.delay is not None:
        kwargs["delay"] = args.delay

    for dataset in datasets:
        if not args.process_only:
            fetch = fetch_dataset
            fetch(
                dataset,
                **kwargs,
                codes=None,
                limit=args.limit,
            )
        result = process_dataset(dataset, data_dir=data_dir, db_path=db_path, log_fn=log_fn)
        print(f"Processed {dataset}: {result}")

    if args.commit:
        _commit_and_push(data_dir, f"chore(data): update Charlie {args.dataset} snapshot")


if __name__ == "__main__":
    main()
