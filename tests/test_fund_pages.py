from __future__ import annotations

import json

from pipeline.aum import ensure_schema as ensure_aum_schema
from pipeline.details import ensure_schema as ensure_details_schema
from pipeline.holdings import ensure_schema as ensure_holdings_schema
from pipeline.store import Store
from scripts.generate_fund_pages import generate


def _seed_db(tmp_path):
    db = tmp_path / "pages.db"
    store = Store(db)
    store.init_schema()
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO schemes (scheme_code, scheme_name, fund_house, scheme_type, "
            "scheme_category, isin_growth, latest_date, latest_nav) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    100001,
                    "Test Large Cap Fund - Growth",
                    "Test Mutual Fund",
                    "Open Ended Schemes",
                    "Equity Scheme - Large Cap Fund",
                    "INF000000001",
                    "2026-11-28",
                    125.5,
                ),
                (
                    100002,
                    "Test Liquid Fund",
                    "Test Mutual Fund",
                    "Close Ended Schemes",
                    "Income",
                    None,
                    None,
                    None,
                ),
            ],
        )
        ensure_aum_schema(conn)
        ensure_holdings_schema(conn)
        ensure_details_schema(conn)
        conn.execute(
            "INSERT INTO scheme_aum (scheme_code, aum_lacs, quarter, source, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                100001,
                150000.0,
                "July - September 2026",
                "AMFI scheme-wise AAUM RSS",
                "2026-11-29T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO scheme_holdings (scheme_code, as_of, total_holdings, holding_count, "
            "holdings_json, allocation_json, source, source_url, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                100001,
                "2026-10-31",
                85,
                2,
                json.dumps(
                    [
                        {
                            "name": "HDFC Bank Ltd.",
                            "isin": "INE040A01034",
                            "industry": "Banks",
                            "type": "equity",
                            "weightPercent": 6.33,
                        },
                        {
                            "name": "ICICI Bank Ltd.",
                            "isin": "INE090A01021",
                            "industry": "Banks",
                            "type": "equity",
                            "weightPercent": 4.21,
                        },
                    ]
                ),
                json.dumps({"physical": {"equity_pct": 98.0, "cash_pct": 2.0}}),
                "Charlie API (AMC portfolio disclosures)",
                "https://api.charliealpha.in/v1/mf/holdings/100001",
                "2026-11-30T00:00:00+00:00",
            ),
        )
        conn.execute(
            "INSERT INTO scheme_details (scheme_code, ter, ter_date, details_json, source, "
            "source_url, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                100001,
                0.84,
                "2026-11-28",
                json.dumps(
                    {
                        "ter": 0.84,
                        "terDate": "2026-11-28",
                        "dataAsOf": "2026-11-27",
                        "benchmark": "NIFTY 50",
                        "periods": {
                            "3Y": {
                                "trailingCagr": 12.91,
                                "volatility": 16.17,
                                "beta": 1.0,
                                "alpha": -0.05,
                                "sharpeRatio": 0.41,
                                "sortinoRatio": 0.58,
                                "maxDrawdown": -19.54,
                            },
                            "10Y": {"trailingCagr": 17.16, "sharpeRatio": 0.59},
                        },
                        "peer": {
                            "category": "Equity Scheme - Large Cap Fund",
                            "peerCount": 152,
                            "periods": {
                                "3Y": {"trailingCagr": 12.5, "sampleCount": 118},
                                "10Y": {"trailingCagr": 13.1, "sampleCount": 90},
                            },
                            "sourceUrl": "https://api.charliealpha.in/v1/mf/metrics/100001",
                        },
                        "sinceInception": {
                            "cagr": 20.13,
                            "startDate": "2013-01-02",
                            "endDate": "2026-11-27",
                            "startNav": 14.105,
                            "endNav": 183.525,
                            "years": 13.9,
                            "sourceUrl": "https://api.charliealpha.in/v1/mf/hnav/100001",
                        },
                        "terUrl": "https://api.charliealpha.in/v1/mf/ter/100001",
                        "metricsUrl": "https://api.charliealpha.in/v1/mf/metrics/100001",
                        "source": "Charlie API (TER, returns, risk metrics and NAV history)",
                    }
                ),
                "Charlie API (TER, returns, risk metrics and NAV history)",
                "https://api.charliealpha.in/v1/mf/metrics/100001",
                "2026-11-30T00:00:00+00:00",
            ),
        )
        conn.commit()
    return db


def test_generate_fund_pages_and_json(tmp_path):
    db = _seed_db(tmp_path)
    out = tmp_path / "public" / "funds"
    api = tmp_path / "public" / "api" / "v1"

    result = generate(
        db,
        out_dir=out,
        api_dir=api,
        base_url="https://mfdata.peabox.in",
        log_fn=lambda _: None,
    )

    assert result["funds"] == 2
    assert sorted(path.name for path in out.glob("*.html")) == ["100001.html", "100002.html"]

    page = (out / "100001.html").read_text(encoding="utf-8")
    assert '<link rel="canonical" href="https://mfdata.peabox.in/funds/100001.html">' in page
    assert "Priority fund" in page
    assert "₹1,500.00 cr" in page
    assert "INF000000001" in page
    assert "Top 2 of 85" in page
    assert "HDFC Bank Ltd." in page
    assert "6.33%" in page
    assert "As of 2026-10-31" in page
    assert "Equity 98.00%" in page
    assert "Public AMC portfolio disclosures" in page
    assert "charlie" not in page.casefold()
    assert "Costs &amp; risk" in page
    assert "Expense ratio (TER)" in page
    assert "0.84%" in page
    assert "3Y Sharpe 0.41" in page
    assert "CAGR 12.91%" in page
    assert "As of 2026-11-27" in page
    assert "Returns &amp; peer comparison" in page
    assert "Since inception" in page
    assert "20.13%" in page
    assert "Peer median CAGR" in page
    assert "12.50%" in page
    assert "+0.41 pp" in page
    assert "10Y" in page
    assert "Mutual Funds Data by PeaBox Labs" in page
    assert 'href="https://peabox.in"' in page
    assert "best-efforts" in page
    assert "research purposes only" in page
    assert 'id="nav-fund-search"' in page
    assert 'href="../holdings.html">Fund cards</a>' in page

    other = (out / "100002.html").read_text(encoding="utf-8")
    assert "Priority fund" not in other
    assert "Pending source" in other
    assert "Not available" in other

    payload = json.loads((api / "holdings" / "funds.json").read_text(encoding="utf-8"))
    assert len(payload["funds"]) == 2
    assert payload["funds"][0]["avgAumCrore"] == 1500.0
    assert payload["funds"][0]["holdingsStatus"] == "Available"
    assert payload["funds"][0]["holdingsAsOf"] == "2026-10-31"
    assert payload["funds"][0]["topHoldings"][0]["weightPercent"] == 6.33
    assert payload["funds"][0]["expenseRatio"] == 0.84
    assert payload["funds"][0]["expenseRatioStatus"] == "Available"
    assert payload["funds"][0]["riskStatus"] == "Available"
    assert payload["funds"][0]["riskMetrics"]["3Y"]["sharpeRatio"] == 0.41
    assert payload["funds"][0]["returnsStatus"] == "Available"
    assert payload["funds"][0]["sinceInceptionCagr"] == 20.13
    assert payload["funds"][0]["peerStatus"] == "Available"
    assert payload["funds"][0]["peerGroup"]["periods"]["3Y"]["trailingCagr"] == 12.5
    assert payload["funds"][1]["avgAumCrore"] is None
    assert payload["funds"][1]["holdingsStatus"] == "Pending source"
    assert payload["funds"][1]["expenseRatioStatus"] == "Pending source"
    assert payload["funds"][1]["returnsStatus"] == "Not available"
    assert payload["funds"][1]["peerStatus"] == "Not available"
    assert payload["funds"][1]["riskStatus"] == "Not available"
    equity_summary = next(row for row in payload["summary"] if row["group"] == "Equity")
    assert equity_summary["withHoldings"] == 1
    assert equity_summary["withExpenseRatio"] == 1
    assert equity_summary["withReturns"] == 1
    assert equity_summary["withPeerComparison"] == 1
    assert equity_summary["withRiskMetrics"] == 1
    assert {row["group"] for row in payload["summary"]} == {
        "Equity",
        "Debt",
        "Hybrid",
        "Commodities",
    }
    assert (api / "holdings" / "summary.json").exists()

    index = json.loads((api / "holdings" / "search.json").read_text(encoding="utf-8"))
    assert len(index["funds"]) == 2
    assert index["funds"][0] == {
        "code": 100001,
        "name": "Test Large Cap Fund - Growth",
        "house": "Test Mutual Fund",
        "group": "Equity",
        "pageUrl": "funds/100001.html",
        "priority": True,
    }
