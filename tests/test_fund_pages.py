from __future__ import annotations

import json

from pipeline.aum import ensure_schema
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
        ensure_schema(conn)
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
    assert "Pending source" in page
    assert "Not available" in page
    assert "Mutual Funds Data by PeaBox Labs" in page
    assert 'href="https://peabox.in"' in page
    assert 'id="nav-fund-search"' in page
    assert 'href="../holdings.html">Fund cards</a>' in page

    other = (out / "100002.html").read_text(encoding="utf-8")
    assert "Priority fund" not in other
    assert "Not available" in other

    payload = json.loads((api / "holdings" / "funds.json").read_text(encoding="utf-8"))
    assert len(payload["funds"]) == 2
    assert payload["funds"][0]["avgAumCrore"] == 1500.0
    assert payload["funds"][1]["avgAumCrore"] is None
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
