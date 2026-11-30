from __future__ import annotations

import json

from pipeline.funds import (
    COMMODITIES,
    DEBT,
    EQUITY,
    GROUPS,
    HYBRID,
    build_fund_card,
    classify_fund,
    group_summary,
    iter_fund_cards,
)


def test_classify_fund_covers_every_section():
    assert classify_fund("SBI Gold ETF", "Other Scheme - Gold ETF", "Open Ended Schemes") == COMMODITIES
    assert (
        classify_fund(
            "SBI Liquid Fund",
            "Income/Debt Oriented Schemes - Liquid Fund",
            "Open Ended Schemes",
        )
        == DEBT
    )
    assert (
        classify_fund(
            "HDFC Balanced Advantage Fund",
            "Hybrid Scheme - Dynamic Asset Allocation or Balanced Advantage",
            "Open Ended Schemes",
        )
        == HYBRID
    )
    assert (
        classify_fund(
            "Axis Small Cap Fund",
            "Equity Scheme - Small Cap Fund",
            "Open Ended Schemes",
        )
        == EQUITY
    )


def test_ambiguous_categories_still_get_a_group():
    cases = [
        ("Growth Fund", "Growth", "Close Ended Schemes", EQUITY),
        ("Index Fund", "Other Scheme - Index Funds", "Open Ended Schemes", EQUITY),
        ("Retirement Fund", "Solution Oriented Scheme - Retirement Fund", "Open Ended Schemes", HYBRID),
        ("Debt ETF", "Exchange Traded Funds (ETFs) - Debt ETF", "Open Ended Schemes", DEBT),
        ("FoF Overseas", "Other Scheme - FoF Overseas", "Open Ended Schemes", EQUITY),
    ]
    for name, category, ftype, expected in cases:
        assert classify_fund(name, category, ftype) == expected
    assert set(GROUPS) == {EQUITY, DEBT, HYBRID, COMMODITIES}


def test_fund_card_uses_sourced_aum_and_flags_unavailable_fields():
    card = build_fund_card(
        {
            "scheme_code": 125497,
            "scheme_name": "SBI Small Cap Fund - Growth",
            "fund_house": "SBI Mutual Fund",
            "scheme_type": "Open Ended Schemes",
            "scheme_category": "Equity Scheme - Small Cap Fund",
            "isin_growth": "INF200K01T51",
            "isin_div_reinvestment": None,
            "latest_nav": 210.0213,
            "latest_date": "2026-11-20",
            "aum_lacs": 150000.0,
            "quarter": "July - September 2026",
            "source": "AMFI scheme-wise AAUM RSS",
            # Placeholder KPI fields must not leak into the card.
            "expense_ratio": 0.5,
            "trailing_1yr_return": 12.0,
            "nav_change_1d": 0.5,
            "nav_change_1w": 1.25,
            "nav_change_1m": None,
        }
    )

    assert card["group"] == EQUITY
    assert card["priority"] is True
    assert card["avgAumLacs"] == 150000.0
    assert card["avgAumCrore"] == 1500.0
    assert card["aumQuarter"] == "July - September 2026"
    assert card["latestNav"] == "210.02130"
    assert card["latestNavDate"] == "20-11-2026"
    assert card["navChange1m"] is None
    assert card["expenseRatio"] is None
    assert card["expenseRatioStatus"] == "Pending source"
    assert card["holdingsStatus"] == "Pending source"
    assert card["topHoldings"] == []
    assert card["holdingsTotal"] is None
    assert card["riskStatus"] == "Not available"
    assert card["pageUrl"] == "funds/125497.html"


def test_fund_card_exposes_sourced_top_holdings():
    card = build_fund_card(
        {
            "scheme_code": 100001,
            "scheme_name": "Test Large Cap Fund",
            "fund_house": "Test MF",
            "scheme_type": "Open Ended Schemes",
            "scheme_category": "Equity Scheme - Large Cap Fund",
            "holdings_as_of": "2026-10-31",
            "holdings_total": 85,
            "holdings_count": 2,
            "holdings_json": json.dumps(
                [
                    {"name": "HDFC Bank Ltd.", "weightPercent": 6.33},
                    {"name": "ICICI Bank Ltd.", "weightPercent": 4.21},
                ]
            ),
            "allocation_json": json.dumps({"physical": {"equity_pct": 98.0}}),
            "holdings_source": "Charlie API (AMC portfolio disclosures)",
            "holdings_source_url": "https://api.charliealpha.in/v1/mf/holdings/100001",
        }
    )

    assert card["holdingsStatus"] == "Available"
    assert card["holdingsAsOf"] == "2026-10-31"
    assert card["holdingsTotal"] == 85
    assert card["holdingsCount"] == 2
    assert card["topHoldings"][0]["weightPercent"] == 6.33
    assert card["assetAllocation"]["physical"]["equity_pct"] == 98.0
    assert card["holdingsSourceUrl"] is None
    assert card["holdingsSource"] == "Public AMC portfolio disclosures"


def test_fund_card_exposes_sourced_ter_and_risk_metrics():
    card = build_fund_card(
        {
            "scheme_code": 118834,
            "scheme_name": "Test Large Cap Fund - Direct Growth",
            "fund_house": "Test MF",
            "scheme_type": "Open Ended Schemes",
            "scheme_category": "Equity Scheme - Large Cap Fund",
            # Placeholder KPI values must never become the public TER.
            "expense_ratio": 9.9,
            "ter": 0.84,
            "ter_date": "2026-11-28",
            "details_json": json.dumps(
                {
                    "ter": 0.84,
                    "terDate": "2026-11-28",
                    "dataAsOf": "2026-11-27",
                    "benchmark": "NIFTY LARGEMIDCAP 250",
                    "periods": {
                        "3Y": {"sharpeRatio": 0.41, "trailingCagr": 12.91},
                        "10Y": {"sharpeRatio": 0.59, "trailingCagr": 17.16},
                    },
                    "peer": {
                        "category": "Equity Scheme - Large & Mid Cap Fund",
                        "peerCount": 152,
                        "periods": {"3Y": {"trailingCagr": 12.5, "sampleCount": 118}},
                        "sourceUrl": "https://api.charliealpha.in/v1/mf/metrics/118834",
                    },
                    "sinceInception": {
                        "cagr": 20.13,
                        "startDate": "2013-01-02",
                        "endDate": "2026-11-27",
                        "startNav": 14.105,
                        "endNav": 183.525,
                        "years": 13.9,
                        "sourceUrl": "https://api.charliealpha.in/v1/mf/hnav/118834",
                    },
                    "terUrl": "https://api.charliealpha.in/v1/mf/ter/118834",
                    "metricsUrl": "https://api.charliealpha.in/v1/mf/metrics/118834",
                    "source": "Charlie API (TER, returns, risk metrics and NAV history)",
                }
            ),
            "details_source": "Charlie API (TER, returns, risk metrics and NAV history)",
            "details_source_url": "https://api.charliealpha.in/v1/mf/metrics/118834",
        }
    )

    assert card["expenseRatio"] == 0.84
    assert card["expenseRatioStatus"] == "Available"
    assert card["expenseRatioAsOf"] == "2026-11-28"
    assert card["expenseRatioSourceUrl"] is None
    assert card["returnsStatus"] == "Available"
    assert card["sinceInceptionCagr"] == 20.13
    assert card["sinceInceptionStartDate"] == "2013-01-02"
    assert card["sinceInceptionEndDate"] == "2026-11-27"
    assert card["sinceInceptionSourceUrl"] is None
    assert card["peerStatus"] == "Available"
    assert card["peerGroup"]["peerCount"] == 152
    assert card["peerGroup"]["periods"]["3Y"]["trailingCagr"] == 12.5
    assert card["peerGroup"]["sourceUrl"] is None
    assert card["riskStatus"] == "Available"
    assert card["riskAsOf"] == "2026-11-27"
    assert card["riskBenchmark"] == "NIFTY LARGEMIDCAP 250"
    assert card["riskMetrics"]["3Y"]["sharpeRatio"] == 0.41
    assert card["riskMetrics"]["10Y"]["trailingCagr"] == 17.16
    assert card["riskSourceUrl"] is None
    assert card["expenseRatioSource"] == "Public fund analytics feed"


def test_close_ended_high_aum_is_not_priority():
    card = build_fund_card(
        {
            "scheme_code": 1,
            "scheme_name": "Test Debt Fund",
            "fund_house": "Test MF",
            "scheme_type": "Close Ended Schemes",
            "scheme_category": "Income",
            "aum_lacs": 200000.0,
        }
    )
    assert card["priority"] is False


def test_group_summary_counts_only_real_aum(tmp_path):
    from pipeline.aum import ensure_schema
    from pipeline.store import Store

    db = tmp_path / "funds.db"
    store = Store(db)
    store.init_schema()
    with store.connect() as conn:
        conn.executemany(
            "INSERT INTO schemes (scheme_code, scheme_name, fund_house, scheme_type, "
            "scheme_category) VALUES (?, ?, ?, ?, ?)",
            [
                (1, "Test Equity", "Test MF", "Open Ended Schemes", "Equity Scheme - Large Cap Fund"),
                (2, "Test Debt", "Test MF", "Close Ended Schemes", "Income"),
            ],
        )
        ensure_schema(conn)
        conn.execute(
            "INSERT INTO scheme_aum (scheme_code, aum_lacs, quarter, source, updated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (1, 150000.0, "July - September 2026", "AMFI", "2026-11-29T00:00:00+00:00"),
        )
        conn.commit()

    with store.connect(readonly=True) as conn:
        cards = iter_fund_cards(conn)

    assert len(cards) == 2
    assert cards[1]["avgAumCrore"] is None
    summary = {row["group"]: row for row in group_summary(cards)}
    assert summary[EQUITY]["withAum"] == 1
    assert summary[EQUITY]["withHoldings"] == 0
    assert summary[EQUITY]["withReturns"] == 0
    assert summary[EQUITY]["withPeerComparison"] == 0
    assert summary[EQUITY]["totalAumCrore"] == 1500.0
    assert summary[DEBT]["withAum"] == 0
