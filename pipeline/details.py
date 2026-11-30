"""Ingest TER, returns, and peer-group metrics from Charlie API.

The public endpoints used here are ``/v1/mf/ter/{code}`` (latest TER),
``/v1/mf/metrics/{code}`` (period-wise CAGR/risk and category medians) and
``/v1/mf/hnav/{code}`` (daily NAV history).  Only compact, sourced values are
stored so static fund cards can show real figures instead of placeholders.
Since-inception CAGR is calculated from the first and last sourced NAV values;
it is a NAV CAGR and does not include distributions.  Missing or failed
endpoints leave the card labelled accordingly.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

from .holdings import default_fetch, priority_codes

TER_URL = "https://api.charliealpha.in/v1/mf/ter/{code}"
METRICS_URL = "https://api.charliealpha.in/v1/mf/metrics/{code}"
HNAV_URL = "https://api.charliealpha.in/v1/mf/hnav/{code}"
SOURCE_NAME = "Charlie API (TER, returns, risk metrics and NAV history)"
REQUEST_DELAY = 0.21  # stay below the public 50 requests / 10 seconds limit

PERIODS = ("1Y", "3Y", "5Y", "10Y")
RISK_FIELDS = (
    ("trailingCagr", "trailing_cagr"),
    ("volatility", "amfi_volatility"),
    ("beta", "beta"),
    ("alpha", "alpha"),
    ("sharpeRatio", "sharpe_ratio"),
    ("sortinoRatio", "sortino_ratio"),
    ("maxDrawdown", "trailing_max_drawdown"),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS scheme_details (
    scheme_code   INTEGER PRIMARY KEY,
    ter           REAL,
    ter_date      TEXT,
    details_json  TEXT NOT NULL,
    source        TEXT NOT NULL,
    source_url    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
"""

UPSERT = """
INSERT INTO scheme_details (
    scheme_code, ter, ter_date, details_json, source, source_url, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(scheme_code) DO UPDATE SET
    ter = excluded.ter,
    ter_date = excluded.ter_date,
    details_json = excluded.details_json,
    source = excluded.source,
    source_url = excluded.source_url,
    updated_at = excluded.updated_at
"""

Fetch = Callable[[str], bytes]


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def _object(raw: bytes | None) -> dict | None:
    if not raw:
        return None
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, 4)


def _integer(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# Public aliases used by the local snapshot processor.
number = _number
integer = _integer


def _iso_date(value) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except (TypeError, ValueError):
        return None


def parse_since_inception(hnav_raw: bytes | None, *, scheme_code: int) -> dict | None:
    """Derive a NAV CAGR from Charlie's full daily NAV history."""

    payload = _object(hnav_raw)
    if not payload:
        return None
    dates = payload.get("dates")
    navs = payload.get("nav")
    if not isinstance(dates, list) or not isinstance(navs, list) or len(dates) != len(navs):
        return None

    start = end = None
    for raw_date, raw_nav in zip(dates, navs, strict=False):
        point_date = _iso_date(raw_date)
        nav = _number(raw_nav)
        if point_date is None or nav is None or nav <= 0:
            continue
        if start is None or point_date < start[0]:
            start = (point_date, nav)
        if end is None or point_date > end[0]:
            end = (point_date, nav)
    if start is None or end is None:
        return None

    days = (end[0] - start[0]).days
    if days <= 0:
        return None
    try:
        cagr = ((end[1] / start[1]) ** (365.25 / days) - 1) * 100
    except (OverflowError, ZeroDivisionError):
        return None
    cagr = _number(cagr)
    if cagr is None:
        return None

    return {
        "cagr": cagr,
        "startDate": start[0].isoformat(),
        "endDate": end[0].isoformat(),
        "startNav": start[1],
        "endNav": end[1],
        "years": round(days / 365.25, 2),
        "observations": len(dates),
        "sourceUrl": HNAV_URL.format(code=scheme_code),
        "method": "NAV CAGR from the first and last sourced daily NAV values",
    }


def _parse_peer_group(metrics_payload: dict | None, *, scheme_code: int) -> dict | None:
    """Keep category-median CAGR and sample counts from the metrics response."""

    if not metrics_payload:
        return None
    source_peer = metrics_payload.get("category_medians")
    if not isinstance(source_peer, dict):
        return None

    periods: dict[str, dict[str, int | float]] = {}
    source_periods = source_peer.get("metrics")
    source_samples = source_peer.get("sample_counts")
    sample_periods = source_samples.get("metrics") if isinstance(source_samples, dict) else None
    if isinstance(source_periods, dict):
        for period in PERIODS:
            values = source_periods.get(period)
            if not isinstance(values, dict):
                continue
            cagr = _number(values.get("trailing_cagr"))
            if cagr is None:
                continue
            row: dict[str, int | float] = {"trailingCagr": cagr}
            sample = None
            if isinstance(sample_periods, dict):
                period_samples = sample_periods.get(period)
                if isinstance(period_samples, dict):
                    sample = _integer(period_samples.get("trailing_cagr"))
            if sample is not None:
                row["sampleCount"] = sample
            periods[period] = row

    peer = {
        "category": str(metrics_payload.get("category") or "").strip() or None,
        "peerCount": _integer(source_peer.get("peer_count")),
        "periods": periods,
        "source": SOURCE_NAME,
        "sourceUrl": METRICS_URL.format(code=scheme_code),
    }
    return peer if peer["peerCount"] is not None or periods else None


def parse_details(
    ter_raw: bytes | None,
    metrics_raw: bytes | None,
    hnav_raw: bytes | None = None,
    *,
    scheme_code: int,
) -> dict | None:
    """Normalize TER, returns, peer-group and risk responses into one record."""

    ter_payload = _object(ter_raw)
    metrics_payload = _object(metrics_raw)

    ter = _number(ter_payload.get("latest_ter")) if ter_payload else None
    if ter is not None and ter < 0:
        ter = None
    ter_date = ""
    if ter_payload:
        ter_date = str(ter_payload.get("latest_date") or "").strip()

    periods: dict[str, dict[str, float]] = {}
    source_metrics = metrics_payload.get("metrics") if metrics_payload else None
    if isinstance(source_metrics, dict):
        for period in PERIODS:
            values = source_metrics.get(period)
            if not isinstance(values, dict):
                continue
            normalized = {}
            for key, source_key in RISK_FIELDS:
                number = _number(values.get(source_key))
                if number is not None:
                    normalized[key] = number
            if normalized:
                periods[period] = normalized

    since_inception = parse_since_inception(hnav_raw, scheme_code=scheme_code)
    peer = _parse_peer_group(metrics_payload, scheme_code=scheme_code)

    if ter is None and not periods and since_inception is None:
        return None

    data_as_of = ""
    benchmark = ""
    if metrics_payload:
        data_as_of = str(metrics_payload.get("data_as_of") or "").strip()
        benchmark = str(metrics_payload.get("benchmark") or "").strip()

    return {
        "ter": ter,
        "terDate": ter_date or None,
        "dataAsOf": data_as_of or None,
        "benchmark": benchmark or None,
        "allTimeMaxDrawdown": (
            _number(metrics_payload.get("all_time_max_drawdown")) if metrics_payload else None
        ),
        "periods": periods,
        "peer": peer,
        "sinceInception": since_inception,
        "terUrl": TER_URL.format(code=scheme_code),
        "metricsUrl": METRICS_URL.format(code=scheme_code),
        "source": SOURCE_NAME,
    }


def load_details(conn: sqlite3.Connection, scheme_code: int) -> dict | None:
    """Load a stored TER/returns/risk snapshot for one scheme."""

    row = conn.execute(
        """
        SELECT ter, ter_date, details_json, source, source_url, updated_at
        FROM scheme_details WHERE scheme_code = ?
        """,
        (scheme_code,),
    ).fetchone()
    if row is None:
        return None
    try:
        details = json.loads(row["details_json"])
    except json.JSONDecodeError:
        return None
    return {
        "ter": row["ter"],
        "terDate": row["ter_date"],
        "details": details,
        "source": row["source"],
        "sourceUrl": row["source_url"],
        "updatedAt": row["updated_at"],
    }


def store_details(
    conn: sqlite3.Connection,
    scheme_code: int,
    parsed: dict,
    *,
    updated_at: str | None = None,
) -> str:
    """Store one normalized details snapshot without fetching anything."""

    ensure_schema(conn)
    stamp = updated_at or datetime.now(UTC).replace(microsecond=0).isoformat()
    values = (
        int(scheme_code),
        parsed.get("ter"),
        parsed.get("terDate"),
        json.dumps(parsed, ensure_ascii=False, separators=(",", ":")),
        parsed.get("source") or SOURCE_NAME,
        parsed.get("metricsUrl") or METRICS_URL.format(code=scheme_code),
        stamp,
    )
    with conn:
        conn.execute(UPSERT, values)
    return stamp


def sync_details(
    db_path: Path | str,
    *,
    fetch: Fetch = default_fetch,
    codes: list[int] | None = None,
    delay: float = REQUEST_DELAY,
    log_fn: Callable[[str], None] | None = None,
) -> dict:
    """Fetch and store TER/returns/risk data for priority schemes.

    Network and parse failures are non-fatal: a partial index is still useful
    and must never block the NAV export or the static site build.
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
        ter_count = 0
        risk_count = 0
        returns_count = 0
        peer_count = 0
        request_number = 0
        total_requests = len(codes) * 3

        for index, code in enumerate(codes):
            raw: dict[str, bytes | None] = {"ter": None, "metrics": None, "hnav": None}
            endpoints = (
                ("ter", TER_URL.format(code=code)),
                ("metrics", METRICS_URL.format(code=code)),
                ("hnav", HNAV_URL.format(code=code)),
            )
            for label, url in endpoints:
                try:
                    raw[label] = fetch(url)
                except Exception as exc:  # one endpoint must not block the others
                    errors += 1
                    emit(f"  {label} failed for {code}: {exc}")
                request_number += 1
                if delay and request_number < total_requests:
                    time.sleep(delay)

            parsed = parse_details(raw["ter"], raw["metrics"], raw["hnav"], scheme_code=code)
            if not parsed:
                missing += 1
                continue

            store_details(conn, code, parsed, updated_at=updated_at)
            stored += 1
            ter_count += 1 if parsed["ter"] is not None else 0
            risk_count += 1 if parsed["periods"] else 0
            returns_count += 1 if parsed["sinceInception"] else 0
            peer_count += 1 if parsed["peer"] and parsed["peer"]["periods"] else 0
            if index % 200 == 0:
                emit(f"  stored details for {stored:,} schemes...")

        emit(
            f"Stored fund details for {stored:,} schemes "
            f"({ter_count:,} with TER, {returns_count:,} with since-inception NAV CAGR, "
            f"{peer_count:,} with peer medians, {risk_count:,} with risk metrics, "
            f"{missing:,} without data, {errors:,} request errors)"
        )
        return {
            "requested": len(codes),
            "stored": stored,
            "withTer": ter_count,
            "withRisk": risk_count,
            "withReturns": returns_count,
            "withPeer": peer_count,
            "missing": missing,
            "errors": errors,
            "updated_at": updated_at,
        }
    finally:
        conn.close()
