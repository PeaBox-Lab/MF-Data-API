from __future__ import annotations

import json
import sqlite3

from pipeline.details import load_details, parse_details, sync_details

TER_RAW = json.dumps(
    {
        "scheme_code": "1",
        "scheme_name": "Test Fund",
        "latest_ter": 0.84,
        "latest_date": "2026-11-28",
        "dates": ["2026-11-27", "2026-11-28"],
        "ter": [0.82, 0.84],
    }
).encode()

METRICS_RAW = json.dumps(
    {
        "scheme_code": "1",
        "data_as_of": "2026-11-27",
        "benchmark": "NIFTY 50",
        "all_time_max_drawdown": -36.87,
        "metrics": {
            "3Y": {
                "trailing_cagr": 12.91,
                "amfi_volatility": 16.17,
                "beta": 1.0,
                "alpha": -0.05,
                "sharpe_ratio": 0.41,
                "sortino_ratio": 0.58,
                "trailing_max_drawdown": -19.54,
            }
        },
    }
).encode()


def _seed_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE schemes (scheme_code INTEGER PRIMARY KEY, scheme_type TEXT);
        CREATE TABLE scheme_aum (scheme_code INTEGER, aum_lacs REAL);
        INSERT INTO schemes VALUES (1, 'Open Ended Schemes');
        INSERT INTO schemes VALUES (2, 'Close Ended Schemes');
        INSERT INTO scheme_aum VALUES (1, 150000.0);
        INSERT INTO scheme_aum VALUES (2, 200000.0);
        """
    )
    conn.commit()
    conn.close()


def test_parse_details_keeps_only_sourced_values():
    parsed = parse_details(TER_RAW, METRICS_RAW, scheme_code=1)

    assert parsed is not None
    assert parsed["ter"] == 0.84
    assert parsed["terDate"] == "2026-11-28"
    assert parsed["dataAsOf"] == "2026-11-27"
    assert parsed["benchmark"] == "NIFTY 50"
    assert parsed["periods"]["3Y"]["sharpeRatio"] == 0.41
    assert parsed["periods"]["3Y"]["volatility"] == 16.17
    assert parsed["periods"]["3Y"]["maxDrawdown"] == -19.54
    assert parsed["terUrl"].endswith("/ter/1")
    assert parsed["metricsUrl"].endswith("/metrics/1")


def test_parse_details_ignores_missing_or_invalid_payloads():
    assert parse_details(b"{}", b"{}", scheme_code=1) is None
    parsed = parse_details(TER_RAW, b"not-json", scheme_code=1)
    assert parsed is not None
    assert parsed["ter"] == 0.84
    assert parsed["periods"] == {}
    # LNAV's `ter` can be 0.0 for schemes that do have a TER history; only the
    # dedicated endpoint's latest_ter value is trusted.
    assert parse_details(b'{"ter": 0.0, "ter_date": "2026-11-28"}', b"{}", scheme_code=1) is None


def test_sync_details_stores_ter_and_risk_for_priority_schemes(tmp_path):
    db = tmp_path / "details.db"
    _seed_db(db)

    def fetch(url: str) -> bytes:
        if url.endswith("/ter/1"):
            return TER_RAW
        if url.endswith("/metrics/1"):
            return METRICS_RAW
        return b"{}"

    summary = sync_details(db, fetch=fetch, delay=0)
    assert summary["requested"] == 1
    assert summary["stored"] == 1
    assert summary["withTer"] == 1
    assert summary["withRisk"] == 1
    assert summary["errors"] == 0

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stored = load_details(conn, 1)
    assert stored is not None
    assert stored["ter"] == 0.84
    assert stored["terDate"] == "2026-11-28"
    assert stored["details"]["periods"]["3Y"]["sharpeRatio"] == 0.41
    assert load_details(conn, 2) is None
    conn.close()


def test_sync_details_keeps_partial_ter_without_risk(tmp_path):
    db = tmp_path / "partial.db"
    _seed_db(db)

    summary = sync_details(db, fetch=lambda url: TER_RAW if url.endswith("/ter/1") else b"{}", delay=0)
    assert summary["stored"] == 1
    assert summary["withTer"] == 1
    assert summary["withRisk"] == 0
