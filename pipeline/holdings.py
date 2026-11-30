"""Ingest top portfolio holdings from Charlie API's public disclosure index.

Charlie API exposes the AMC monthly/fortnightly portfolio disclosures that SEBI
requires every mutual fund to publish.  This module keeps only a compact top-N
snapshot per scheme so static fund cards can show real holdings and allocation
percentages without shipping every disclosure row.
"""

from __future__ import annotations

import json
import sqlite3
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

HOLDINGS_URL = "https://api.charliealpha.in/v1/mf/holdings/{code}"
SOURCE_NAME = "Charlie API (AMC portfolio disclosures)"
USER_AGENT = "MFDataAPI/1.0 (+https://mfdata.peabox.in)"
TOP_N = 20
REQUEST_DELAY = 0.21  # stay below the public 50 requests / 10 seconds limit

SCHEMA = """
CREATE TABLE IF NOT EXISTS scheme_holdings (
    scheme_code     INTEGER PRIMARY KEY,
    as_of           TEXT NOT NULL,
    total_holdings  INTEGER NOT NULL,
    holding_count   INTEGER NOT NULL,
    holdings_json   TEXT NOT NULL,
    allocation_json TEXT NOT NULL DEFAULT '{}',
    source          TEXT NOT NULL,
    source_url      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheme_holdings_as_of ON scheme_holdings(as_of);
"""

UPSERT = """
INSERT INTO scheme_holdings (
    scheme_code, as_of, total_holdings, holding_count, holdings_json,
    allocation_json, source, source_url, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(scheme_code) DO UPDATE SET
    as_of = excluded.as_of,
    total_holdings = excluded.total_holdings,
    holding_count = excluded.holding_count,
    holdings_json = excluded.holdings_json,
    allocation_json = excluded.allocation_json,
    source = excluded.source,
    source_url = excluded.source_url,
    updated_at = excluded.updated_at
"""

Fetch = Callable[[str], bytes]


def default_fetch(url: str) -> bytes:
    """Fetch a public Charlie API endpoint with a browser-like user agent."""

    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return response.read()


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def parse_holdings(raw: bytes, *, top_n: int = TOP_N) -> dict | None:
    """Normalize one API response into a compact top-holdings snapshot.

    Cash rows and non-positive weights are excluded from the top list; asset
    allocation from the source is retained separately.  Returns ``None`` when
    the response has no usable holdings.
    """

    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("holdings"), list):
        return None

    as_of = str(payload.get("as_of") or "").strip()
    if not as_of:
        return None

    rows = []
    for item in payload["holdings"]:
        if not isinstance(item, dict):
            continue
        try:
            weight = float(item.get("holding_pct"))
        except (TypeError, ValueError):
            continue
        if weight <= 0:
            continue
        if str(item.get("holding_type") or "").casefold() == "cash":
            continue
        row = {
            "name": str(item.get("name") or "").strip(),
            "isin": str(item.get("isin") or "").strip() or None,
            "type": str(item.get("holding_type") or "").strip() or None,
            "industry": str(item.get("industry") or "").strip() or None,
            "weightPercent": round(weight, 2),
        }
        if row["name"]:
            rows.append(row)

    rows.sort(key=lambda row: row["weightPercent"], reverse=True)
    rows = rows[:top_n]
    if not rows:
        return None

    try:
        total = int(payload.get("total_holdings") or len(payload["holdings"]))
    except (TypeError, ValueError):
        total = len(payload["holdings"])

    allocation = payload.get("asset_allocation")
    if not isinstance(allocation, dict):
        allocation = {}

    code = str(payload.get("amfi_code") or "").strip()
    return {
        "code": code,
        "as_of": as_of,
        "total_holdings": total,
        "holdings": rows,
        "asset_allocation": allocation,
        "source": SOURCE_NAME,
        "source_url": HOLDINGS_URL.format(code=code) if code else "https://api.charliealpha.in/",
    }


def priority_codes(conn: sqlite3.Connection, aum_lacs: float = 100_000) -> list[int]:
    """Scheme codes with AAUM above the public fund-card priority threshold."""

    rows = conn.execute(
        """
        SELECT DISTINCT s.scheme_code
        FROM schemes s
        JOIN scheme_aum a ON a.scheme_code = s.scheme_code
        WHERE a.aum_lacs > ? AND LOWER(s.scheme_type) LIKE '%open ended%'
        ORDER BY s.scheme_code
        """,
        (aum_lacs,),
    ).fetchall()
    return [int(row[0]) for row in rows]


def load_holdings(conn: sqlite3.Connection, scheme_code: int) -> dict | None:
    """Load a stored top-holdings snapshot for one scheme."""

    row = conn.execute(
        """
        SELECT as_of, total_holdings, holding_count, holdings_json,
               allocation_json, source, source_url, updated_at
        FROM scheme_holdings WHERE scheme_code = ?
        """,
        (scheme_code,),
    ).fetchone()
    if row is None:
        return None
    try:
        holdings = json.loads(row["holdings_json"])
        allocation = json.loads(row["allocation_json"] or "{}")
    except json.JSONDecodeError:
        return None
    return {
        "as_of": row["as_of"],
        "total_holdings": int(row["total_holdings"]),
        "holding_count": int(row["holding_count"]),
        "holdings": holdings,
        "asset_allocation": allocation,
        "source": row["source"],
        "source_url": row["source_url"],
        "updated_at": row["updated_at"],
    }


def store_holdings(
    conn: sqlite3.Connection,
    scheme_code: int,
    parsed: dict,
    *,
    updated_at: str | None = None,
) -> str:
    """Store one normalized top-holdings snapshot without fetching anything."""

    ensure_schema(conn)
    stamp = updated_at or datetime.now(UTC).replace(microsecond=0).isoformat()
    values = (
        int(scheme_code),
        parsed["as_of"],
        parsed["total_holdings"],
        len(parsed["holdings"]),
        json.dumps(parsed["holdings"], ensure_ascii=False, separators=(",", ":")),
        json.dumps(parsed["asset_allocation"], ensure_ascii=False, separators=(",", ":")),
        parsed["source"],
        parsed["source_url"],
        stamp,
    )
    with conn:
        conn.execute(UPSERT, values)
    return stamp


def sync_holdings(
    db_path: Path | str,
    *,
    fetch: Fetch = default_fetch,
    codes: list[int] | None = None,
    top_n: int = TOP_N,
    delay: float = REQUEST_DELAY,
    log_fn: Callable[[str], None] | None = None,
) -> dict:
    """Fetch and store top holdings for priority schemes.

    Network and parse failures are non-fatal: a partial index is still useful
    and must never block the NAV export or site build.
    """

    emit = log_fn or (lambda message: None)
    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        if codes is None:
            codes = priority_codes(conn)
        else:
            codes = sorted({int(code) for code in codes})

        updated_at = datetime.now(UTC).replace(microsecond=0).isoformat()
        stored = 0
        missing = 0
        errors = 0
        as_of_counts: dict[str, int] = {}

        for index, code in enumerate(codes):
            try:
                parsed = parse_holdings(fetch(HOLDINGS_URL.format(code=code)), top_n=top_n)
            except Exception as exc:  # one unavailable fund must not block the rest
                errors += 1
                emit(f"  holdings failed for {code}: {exc}")
                continue
            if not parsed:
                missing += 1
                continue

            store_holdings(conn, code, parsed, updated_at=updated_at)
            stored += 1
            as_of_counts[parsed["as_of"]] = as_of_counts.get(parsed["as_of"], 0) + 1
            if index % 200 == 0:
                emit(f"  stored holdings for {stored:,} schemes...")
            if delay and index < len(codes) - 1:
                time.sleep(delay)

        emit(
            f"Stored top-{top_n} holdings for {stored:,} schemes "
            f"({missing:,} without data, {errors:,} request errors)"
        )
        return {
            "requested": len(codes),
            "stored": stored,
            "missing": missing,
            "errors": errors,
            "as_of": sorted(as_of_counts, reverse=True),
            "updated_at": updated_at,
        }
    finally:
        conn.close()
