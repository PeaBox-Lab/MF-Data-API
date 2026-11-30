from __future__ import annotations

import json
import sqlite3

from pipeline.details import ensure_schema, load_details, parse_details, sync_details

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
        "category": "Equity Scheme - Large & Mid Cap Fund",
        "data_as_of": "2026-11-27",
        "benchmark": "NIFTY 50",
        "all_time_max_drawdown": -36.87,
        "metrics": {
            "1Y": {"trailing_cagr": 2.87, "sharpe_ratio": -0.37},
            "3Y": {
                "trailing_cagr": 12.91,
                "amfi_volatility": 16.17,
                "beta": 1.0,
                "alpha": -0.05,
                "sharpe_ratio": 0.41,
                "sortino_ratio": 0.58,
                "trailing_max_drawdown": -19.54,
            },
            "5Y": {"trailing_cagr": 11.98},
            "10Y": {"trailing_cagr": 17.16, "sharpe_ratio": 0.59},
        },
        "category_medians": {
            "peer_count": 152,
            "metrics": {
                "1Y": {"trailing_cagr": 2.325},
                "3Y": {"trailing_cagr": 12.5, "sharpe_ratio": 0.42},
                "5Y": {"trailing_cagr": 11.98},
                "10Y": {"trailing_cagr": 13.1},
            },
            "sample_counts": {
                "metrics": {
                    "1Y": {"trailing_cagr": 142},
                    "3Y": {"trailing_cagr": 118},
                    "5Y": {"trailing_cagr": 118},
                    "10Y": {"trailing_cagr": 90},
                }
            },
        },
    }
).encode()

HNAV_RAW = json.dumps(
    {
        "scheme_code": "1",
        "scheme_name": "Test Fund",
        "dates": ["2016-11-28", "2016-11-29", "2026-11-26", "2026-11-27"],
        "nav": [10.0, 0.0, 19.9, 20.0],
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
    parsed = parse_details(TER_RAW, METRICS_RAW, HNAV_RAW, scheme_code=1)

    assert parsed is not None
    assert parsed["ter"] == 0.84
    assert parsed["terDate"] == "2026-11-28"
    assert parsed["dataAsOf"] == "2026-11-27"
    assert parsed["benchmark"] == "NIFTY 50"
    assert parsed["periods"]["3Y"]["sharpeRatio"] == 0.41
    assert parsed["periods"]["3Y"]["volatility"] == 16.17
    assert parsed["periods"]["3Y"]["maxDrawdown"] == -19.54
    assert parsed["periods"]["10Y"]["trailingCagr"] == 17.16
    assert parsed["peer"]["peerCount"] == 152
    assert parsed["peer"]["category"] == "Equity Scheme - Large & Mid Cap Fund"
    assert parsed["peer"]["periods"]["3Y"]["trailingCagr"] == 12.5
    assert parsed["peer"]["periods"]["3Y"]["sampleCount"] == 118
    assert parsed["peer"]["periods"]["10Y"]["trailingCagr"] == 13.1
    assert parsed["sinceInception"]["startDate"] == "2016-11-28"
    assert parsed["sinceInception"]["endDate"] == "2026-11-27"
    assert parsed["sinceInception"]["startNav"] == 10.0
    assert parsed["sinceInception"]["endNav"] == 20.0
    assert 7.0 < parsed["sinceInception"]["cagr"] < 7.5
    assert parsed["terUrl"].endswith("/ter/1")
    assert parsed["metricsUrl"].endswith("/metrics/1")
    assert parsed["sinceInception"]["sourceUrl"].endswith("/hnav/1")


def test_parse_details_ignores_missing_or_invalid_payloads():
    assert parse_details(b"{}", b"{}", b"{}", scheme_code=1) is None
    parsed = parse_details(TER_RAW, b"not-json", b"not-json", scheme_code=1)
    assert parsed is not None
    assert parsed["ter"] == 0.84
    assert parsed["periods"] == {}
    assert parsed["peer"] is None
    assert parsed["sinceInception"] is None
    # LNAV's `ter` can be 0.0 for schemes that do have a TER history; only the
    # dedicated endpoint's latest_ter value is trusted.
    assert parse_details(b'{"ter": 0.0, "ter_date": "2026-11-28"}', b"{}", scheme_code=1) is None


def test_sync_details_stores_returns_and_peer_medians(tmp_path):
    db = tmp_path / "details.db"
    _seed_db(db)

    def fetch(url: str) -> bytes:
        if url.endswith("/ter/1"):
            return TER_RAW
        if url.endswith("/metrics/1"):
            return METRICS_RAW
        if url.endswith("/hnav/1"):
            return HNAV_RAW
        return b"{}"

    summary = sync_details(db, fetch=fetch, delay=0)
    assert summary["requested"] == 1
    assert summary["stored"] == 1
    assert summary["withTer"] == 1
    assert summary["withRisk"] == 1
    assert summary["withReturns"] == 1
    assert summary["withPeer"] == 1
    assert summary["errors"] == 0

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stored = load_details(conn, 1)
    assert stored is not None
    assert stored["ter"] == 0.84
    assert stored["terDate"] == "2026-11-28"
    assert stored["details"]["periods"]["3Y"]["sharpeRatio"] == 0.41
    assert stored["details"]["peer"]["periods"]["10Y"]["trailingCagr"] == 13.1
    assert stored["details"]["sinceInception"]["startNav"] == 10.0
    assert load_details(conn, 2) is None
    conn.close()


def test_sync_details_keeps_partial_ter_without_returns(tmp_path):
    db = tmp_path / "partial.db"
    _seed_db(db)

    def fetch(url: str) -> bytes:
        return TER_RAW if url.endswith("/ter/1") else b"{}"

    summary = sync_details(db, fetch=fetch, delay=0)
    assert summary["stored"] == 1
    assert summary["withTer"] == 1
    assert summary["withRisk"] == 0
    assert summary["withReturns"] == 0


def test_resume_helper_detects_old_snapshots(tmp_path):
    from scripts.sync_fund_details import _incomplete_codes

    db = tmp_path / "resume.db"
    _seed_db(db)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE schemes SET scheme_type = 'Open Ended Schemes' WHERE scheme_code = 2")
    ensure_schema(conn)
    conn.executemany(
        "INSERT INTO scheme_details (scheme_code, ter, ter_date, details_json, source, "
        "source_url, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (
                1,
                0.84,
                "2026-11-28",
                json.dumps(
                    {
                        "periods": {"3Y": {}},
                        "peer": {},
                        "sinceInception": {},
                    }
                ),
                "Charlie API",
                "https://api.charliealpha.in/v1/mf/metrics/1",
                "2026-11-30T00:00:00+00:00",
            ),
            (
                2,
                0.5,
                "2026-11-28",
                json.dumps({"periods": {"3Y": {}}}),
                "Charlie API",
                "https://api.charliealpha.in/v1/mf/metrics/2",
                "2026-11-30T00:00:00+00:00",
            ),
        ],
    )
    conn.commit()
    conn.close()

    assert _incomplete_codes(db) == [2]
