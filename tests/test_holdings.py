from __future__ import annotations

import json
import sqlite3

from pipeline.holdings import parse_holdings, priority_codes, sync_holdings

RAW = json.dumps(
    {
        "amfi_code": "100001",
        "scheme_name": "Test Large Cap Fund - Growth",
        "as_of": "2026-10-31",
        "total_holdings": 4,
        "asset_allocation": {
            "physical": {"equity_pct": 98.0, "cash_pct": 2.0},
            "derivatives": {"count": 0},
        },
        "holdings": [
            {
                "name": "HDFC Bank Ltd.",
                "isin": "INE040A01034",
                "industry": "Banks",
                "holding_type": "equity",
                "holding_pct": 6.33,
            },
            {"name": "Cash", "holding_type": "cash", "holding_pct": 2.0},
            {
                "name": "ICICI Bank Ltd.",
                "isin": "INE090A01021",
                "industry": "Banks",
                "holding_type": "equity",
                "holding_pct": 4.21,
            },
            {"name": "Zero Weight", "holding_type": "equity", "holding_pct": 0},
        ],
    }
).encode("utf-8")


def test_parse_holdings_excludes_cash_and_sorts_by_weight():
    parsed = parse_holdings(RAW, top_n=20)
    assert parsed is not None
    assert parsed["as_of"] == "2026-10-31"
    assert parsed["total_holdings"] == 4
    assert [row["name"] for row in parsed["holdings"]] == [
        "HDFC Bank Ltd.",
        "ICICI Bank Ltd.",
    ]
    assert parsed["holdings"][0]["weightPercent"] == 6.33
    assert parsed["asset_allocation"]["physical"]["equity_pct"] == 98.0
    assert parse_holdings(RAW, top_n=1)["holdings"][0]["name"] == "HDFC Bank Ltd."
    assert parse_holdings(b"not json") is None
    assert parse_holdings(json.dumps({"holdings": []}).encode()) is None


def test_sync_holdings_stores_top_holdings_for_priority_schemes(tmp_path):
    db = tmp_path / "holdings.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE schemes (scheme_code INTEGER PRIMARY KEY, scheme_type TEXT);
        CREATE TABLE scheme_aum (scheme_code INTEGER, aum_lacs REAL);
        INSERT INTO schemes VALUES (1, 'Open Ended Schemes');
        INSERT INTO schemes VALUES (2, 'Close Ended Schemes');
        INSERT INTO schemes VALUES (3, 'Open Ended Schemes');
        INSERT INTO scheme_aum VALUES (1, 150000.0);
        INSERT INTO scheme_aum VALUES (2, 200000.0);
        INSERT INTO scheme_aum VALUES (3, 50000.0);
        """
    )
    conn.commit()
    conn.close()

    conn = sqlite3.connect(db)
    assert priority_codes(conn) == [1]
    conn.close()

    summary = sync_holdings(db, fetch=lambda _url: RAW, delay=0)
    assert summary["requested"] == 1
    assert summary["stored"] == 1
    assert summary["missing"] == 0
    assert summary["errors"] == 0

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stored = conn.execute(
        "SELECT as_of, total_holdings, holding_count FROM scheme_holdings WHERE scheme_code = 1"
    ).fetchone()
    assert stored["as_of"] == "2026-10-31"
    assert stored["total_holdings"] == 4
    assert stored["holding_count"] == 2
    conn.close()
