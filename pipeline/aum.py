"""Ingest scheme-wise Average AUM (AAUM) from public AMFI RSS feeds.

AMFI publishes one RSS feed per AMC containing the latest quarter's average AUM
for every scheme.  This module discovers the AMC feed IDs from AMFI's
"classified average AUM" page, parses the feeds, and matches the scheme names
against the NAV database.  No funded or licensed data source is required.
"""

from __future__ import annotations

import html
import logging
import re
import sqlite3
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

log = logging.getLogger(__name__)

AMC_PAGE = "https://www.amfiindia.com/aum-data/classified-average-aum"
AUM_FEED = "https://portal.amfiindia.com/RssNAV.aspx?swise=y&mf={mf_id}"
USER_AGENT = "MFDataAPI/1.0 (+https://mfdata.peabox.in)"

# The page embeds its AMC table in escaped Next.js JSON.
AMC_RE = re.compile(r'\\"mf_id\\":\\"(\d+)\\",\\"mf_name\\":\\"([^"\\]+)\\"')
TAG_RE = re.compile(r"<[^>]+>")
VALUE_RE = re.compile(
    r"AAUM\s+for\s+the\s+quarter\s+(.+?)\s+"
    r"Average\s+AUM\s*\(Rs\.\s*in\s+Lacs\)\s+([\d,]+\.?\d*)",
    re.IGNORECASE | re.DOTALL,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS scheme_aum (
    scheme_code INTEGER PRIMARY KEY,
    aum_lacs    REAL NOT NULL,
    quarter     TEXT NOT NULL,
    source      TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scheme_aum_quarter ON scheme_aum(quarter);
"""

UPSERT = """
INSERT INTO scheme_aum (scheme_code, aum_lacs, quarter, source, updated_at)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(scheme_code) DO UPDATE SET
    aum_lacs = excluded.aum_lacs,
    quarter = excluded.quarter,
    source = excluded.source,
    updated_at = excluded.updated_at
"""

DROP_WORDS = {
    "plan",
    "option",
    "direct",
    "regular",
    "growth",
    "idcw",
    "payout",
    "reinvestment",
    "dividend",
}


class AumItem(NamedTuple):
    """One scheme's AAUM row from an AMFI RSS feed."""

    scheme_name: str
    fund_house: str
    aum_lacs: float
    quarter: str


Fetch = Callable[[str], bytes]


def default_fetch(url: str) -> bytes:
    """Fetch a public AMFI page or feed with a browser-like user agent."""

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=45) as response:
        return response.read()


def normalize_name(value: str) -> str:
    """Lowercase, strip punctuation and collapse whitespace in a scheme name."""

    return " ".join(re.sub(r"[^a-z0-9]+", " ", value.casefold()).split())


def relaxed_name(value: str) -> str:
    """Name key with plan/option words removed for fuzzy matching."""

    return " ".join(token for token in normalize_name(value).split() if token not in DROP_WORDS)


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def store_aum(
    conn: sqlite3.Connection,
    scheme_code: int,
    row: dict,
    *,
    updated_at: str | None = None,
) -> str:
    """Store one matched AAUM row without fetching anything."""

    ensure_schema(conn)
    stamp = updated_at or datetime.now(UTC).replace(microsecond=0).isoformat()
    values = (
        int(scheme_code),
        float(row["aum_lacs"]),
        str(row["quarter"]),
        str(row.get("source") or "AMFI scheme-wise AAUM RSS"),
        stamp,
    )
    with conn:
        conn.execute(UPSERT, values)
    return stamp


def discover_amcs(page: bytes) -> dict[str, str]:
    """Return ``{mf_id: fund house name}`` from the AMFI AUM index page."""

    text = page.decode("utf-8", "replace")
    found: dict[str, str] = {}
    for mf_id, mf_name in AMC_RE.findall(text):
        found.setdefault(mf_id, html.unescape(mf_name).strip())
    return found


def _clean_text(value: str) -> str:
    return " ".join(TAG_RE.sub(" ", html.unescape(value or "")).split())


def _item_from_pair(title: str, description: str, fund_house: str) -> AumItem | None:
    text = _clean_text(description)
    match = VALUE_RE.search(text)
    if not match:
        return None
    quarter = " ".join(match.group(1).split())
    aum = float(match.group(2).replace(",", ""))
    title = _clean_text(title)
    if not title:
        return None
    return AumItem(title, fund_house, aum, quarter)


def parse_aum_feed(raw: bytes, fund_house: str) -> list[AumItem]:
    """Parse an AMFI AAUM RSS document into scheme-level rows.

    A few AMC feeds return an HTML error document instead of RSS; those are
    handled with a permissive regex fallback so a bad feed only skips itself.
    """

    items: list[AumItem] = []
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        text = raw.decode("iso-8859-1", "replace")
        for block in re.findall(r"<item>(.*?)</item>", text, re.IGNORECASE | re.DOTALL):
            title_match = re.search(r"<title>(.*?)</title>", block, re.IGNORECASE | re.DOTALL)
            desc_match = re.search(
                r"<description>(.*?)</description>", block, re.IGNORECASE | re.DOTALL
            )
            if not title_match or not desc_match:
                continue
            item = _item_from_pair(title_match.group(1), desc_match.group(1), fund_house)
            if item:
                items.append(item)
        return items

    for element in root.findall(".//item"):
        item = _item_from_pair(
            element.findtext("title") or "",
            element.findtext("description") or "",
            fund_house,
        )
        if item:
            items.append(item)
    return items


def _scheme_indexes(conn: sqlite3.Connection) -> tuple[dict, dict, dict]:
    rows = conn.execute("SELECT scheme_code, scheme_name, fund_house FROM schemes").fetchall()
    exact: dict[tuple[str, str], list[int]] = {}
    by_name: dict[str, list[tuple[int, str]]] = {}
    by_relaxed: dict[str, list[tuple[int, str]]] = {}
    for row in rows:
        code = int(row["scheme_code"])
        name = row["scheme_name"] or ""
        house = row["fund_house"] or ""
        exact.setdefault((normalize_name(house), normalize_name(name)), []).append(code)
        by_name.setdefault(normalize_name(name), []).append((code, house))
        by_relaxed.setdefault(relaxed_name(name), []).append((code, house))
    return exact, by_name, by_relaxed


def match_items(conn: sqlite3.Connection, items: list[AumItem]) -> dict[int, dict]:
    """Map AAUM rows to local scheme codes, preferring exact house+name matches."""

    exact, by_name, by_relaxed = _scheme_indexes(conn)
    matched: dict[int, dict] = {}
    stats = {"exact": 0, "name": 0, "relaxed": 0, "unmatched": 0, "duplicate": 0}

    for item in items:
        house_key = normalize_name(item.fund_house)
        name_key = normalize_name(item.scheme_name)
        code: int | None = None

        candidates = exact.get((house_key, name_key), [])
        if len(candidates) == 1:
            code = candidates[0]
            stats["exact"] += 1
        else:
            pool = by_name.get(name_key, [])
            same_house = [value for value in pool if normalize_name(value[1]) == house_key]
            if len(same_house) == 1:
                code = same_house[0][0]
                stats["exact"] += 1
            elif len(pool) == 1:
                code = pool[0][0]
                stats["name"] += 1
            else:
                relaxed_pool = by_relaxed.get(relaxed_name(item.scheme_name), [])
                same_house = [
                    value for value in relaxed_pool if normalize_name(value[1]) == house_key
                ]
                if len(same_house) == 1:
                    code = same_house[0][0]
                    stats["relaxed"] += 1
                elif len(relaxed_pool) == 1:
                    code = relaxed_pool[0][0]
                    stats["relaxed"] += 1
                else:
                    stats["unmatched"] += 1

        if code is None:
            continue
        if code in matched:
            stats["duplicate"] += 1
            continue
        matched[code] = {
            "scheme_code": code,
            "aum_lacs": item.aum_lacs,
            "quarter": item.quarter,
            "source": "AMFI scheme-wise AAUM RSS",
        }

    log.debug("AAUM matching: %s", stats)
    return matched


def sync_aum(
    db_path: Path | str,
    *,
    fetch: Fetch = default_fetch,
    log_fn: Callable[[str], None] | None = None,
) -> dict:
    """Fetch, match and store AMFI AAUM rows. Network failures are non-fatal."""

    emit = log_fn or (lambda message: None)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        ensure_schema(conn)
        try:
            amcs = discover_amcs(fetch(AMC_PAGE))
        except Exception as exc:
            # A temporary AMFI outage must not block NAV export or site build.
            emit(f"AAUM index unavailable: {exc}")
            return {
                "amcs": 0,
                "feed_items": 0,
                "matched": 0,
                "quarters": [],
                "feed_errors": 0,
                "updated_at": None,
            }
        emit(f"Discovered {len(amcs)} AMC AAUM feeds")

        items: list[AumItem] = []
        feed_errors = 0
        for mf_id, mf_name in amcs.items():
            try:
                raw = fetch(AUM_FEED.format(mf_id=mf_id))
            except Exception as exc:  # one broken AMC must not block the rest
                feed_errors += 1
                emit(f"  AAUM feed failed for {mf_name}: {exc}")
                continue
            items.extend(parse_aum_feed(raw, mf_name))

        matched = match_items(conn, items)
        updated_at = datetime.now(UTC).replace(microsecond=0).isoformat()
        rows = [
            (
                row["scheme_code"],
                row["aum_lacs"],
                row["quarter"],
                row["source"],
                updated_at,
            )
            for row in matched.values()
        ]
        if rows:
            with conn:
                conn.executemany(UPSERT, rows)

        quarters = {row["quarter"] for row in matched.values()}
        emit(
            f"Stored {len(rows):,} AAUM rows from {len(items):,} feed entries "
            f"({len(quarters)} quarter(s), {feed_errors} feed error(s))"
        )
        return {
            "amcs": len(amcs),
            "feed_items": len(items),
            "matched": len(rows),
            "quarters": sorted(quarters),
            "feed_errors": feed_errors,
            "updated_at": updated_at,
        }
    finally:
        conn.close()
