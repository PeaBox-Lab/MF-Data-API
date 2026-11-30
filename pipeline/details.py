"""Ingest expense ratio and derived risk metrics from Charlie API.

The public endpoints used here are ``/v1/mf/ter/{code}`` (latest TER) and
``/v1/mf/metrics/{code}`` (period-wise risk metrics).  Only compact, sourced
values are stored so static fund cards can show real figures instead of
placeholders.  Missing or failed endpoints leave the card labelled accordingly.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from .holdings import default_fetch, priority_codes

TER_URL = "https://api.charliealpha.in/v1/mf/ter/{code}"
METRICS_URL = "https://api.charliealpha.in/v1/mf/metrics/{code}"
SOURCE_NAME = "Charlie API (TER and derived risk metrics)"
REQUEST_DELAY = 0.21  # stay below the public 50 requests / 10 seconds limit

PERIODS = ("1Y", "3Y", "5Y")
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


def parse_details(ter_raw: bytes | None, metrics_raw: bytes | None, *, scheme_code: int) -> dict | None:
    """Normalize one TER response and one metrics response into a compact record."""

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

    if ter is None and not periods:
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
        "terUrl": TER_URL.format(code=scheme_code),
        "metricsUrl": METRICS_URL.format(code=scheme_code),
        "source": SOURCE_NAME,
    }


def load_details(conn: sqlite3.Connection, scheme_code: int) -> dict | None:
    """Load a stored TER/risk snapshot for one scheme."""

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


def sync_details(
    db_path: Path | str,
    *,
    fetch: Fetch = default_fetch,
    codes: list[int] | None = None,
    delay: float = REQUEST_DELAY,
    log_fn: Callable[[str], None] | None = None,
) -> dict:
    """Fetch and store TER/risk data for priority schemes.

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
        request_number = 0
        total_requests = len(codes) * 2

        for index, code in enumerate(codes):
            raw: dict[str, bytes | None] = {"ter": None, "metrics": None}
            for label, url in (("ter", TER_URL.format(code=code)), ("metrics", METRICS_URL.format(code=code))):
                try:
                    raw[label] = fetch(url)
                except Exception as exc:  # one endpoint must not block the other
                    errors += 1
                    emit(f"  {label} failed for {code}: {exc}")
                request_number += 1
                if delay and request_number < total_requests:
                    time.sleep(delay)

            parsed = parse_details(raw["ter"], raw["metrics"], scheme_code=code)
            if not parsed:
                missing += 1
                continue

            values = (
                code,
                parsed["ter"],
                parsed["terDate"],
                json.dumps(parsed, ensure_ascii=False, separators=(",", ":")),
                parsed["source"],
                parsed["metricsUrl"],
                updated_at,
            )
            with conn:
                conn.execute(UPSERT, values)
            stored += 1
            ter_count += 1 if parsed["ter"] is not None else 0
            risk_count += 1 if parsed["periods"] else 0
            if index % 200 == 0:
                emit(f"  stored details for {stored:,} schemes...")

        emit(
            f"Stored TER/risk details for {stored:,} schemes "
            f"({ter_count:,} with TER, {risk_count:,} with risk metrics, "
            f"{missing:,} without data, {errors:,} request errors)"
        )
        return {
            "requested": len(codes),
            "stored": stored,
            "withTer": ter_count,
            "withRisk": risk_count,
            "missing": missing,
            "errors": errors,
            "updated_at": updated_at,
        }
    finally:
        conn.close()
