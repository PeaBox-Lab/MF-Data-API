from __future__ import annotations

from pipeline.aum import (
    AMC_PAGE,
    discover_amcs,
    match_items,
    parse_aum_feed,
    sync_aum,
)
from pipeline.store import Store

PAGE = b'window.__NEXT_DATA__=[{\\"mf_id\\":\\"7\\",\\"mf_name\\":\\"Test Mutual Fund\\"}]'
FEED = b"""<?xml version='1.0' encoding='ISO-8859-1'?>
<rss version="2.0"><channel>
<item><title>Test Large Cap Fund - Direct Plan - Growth</title>
<description><![CDATA[<table>
<tr><td>AAUM for the quarter </td><td>July - September 2026</td></tr>
<tr><td>Average AUM(Rs. in Lacs) </td><td>150,000.50</td></tr>
</table>]]></description></item>
</channel></rss>"""


def test_discover_amcs_and_parse_feed():
    assert discover_amcs(PAGE) == {"7": "Test Mutual Fund"}
    items = parse_aum_feed(FEED, "Test Mutual Fund")
    assert len(items) == 1
    item = items[0]
    assert item.scheme_name == "Test Large Cap Fund - Direct Plan - Growth"
    assert item.fund_house == "Test Mutual Fund"
    assert item.aum_lacs == 150000.5
    assert item.quarter == "July - September 2026"


def test_html_error_feed_is_tolerated():
    assert parse_aum_feed(b"<html><body>No data</body></html>", "Broken AMC") == []


def test_sync_aum_matches_scheme_and_stores_row(tmp_path):
    db = tmp_path / "aum.db"
    store = Store(db)
    store.init_schema()
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO schemes (scheme_code, scheme_name, fund_house, scheme_type, "
            "scheme_category) VALUES (?, ?, ?, ?, ?)",
            (
                100001,
                "Test Large Cap Fund - Direct Plan - Growth",
                "Test Mutual Fund",
                "Open Ended Schemes",
                "Equity Scheme - Large Cap Fund",
            ),
        )
        conn.commit()

    def fake_fetch(url: str) -> bytes:
        if url == AMC_PAGE:
            return PAGE
        if "mf=7" in url:
            return FEED
        raise AssertionError(f"Unexpected URL: {url}")

    summary = sync_aum(db, fetch=fake_fetch, log_fn=lambda _: None)
    assert summary["amcs"] == 1
    assert summary["matched"] == 1
    assert summary["quarters"] == ["July - September 2026"]

    with store.connect(readonly=True) as conn:
        rows = conn.execute(
            "SELECT scheme_code, aum_lacs, quarter, source FROM scheme_aum"
        ).fetchall()
        items = parse_aum_feed(FEED, "Test Mutual Fund")
        matched = match_items(conn, items)
    assert len(rows) == 1
    assert rows[0]["scheme_code"] == 100001
    assert rows[0]["aum_lacs"] == 150000.5
    assert matched[100001]["quarter"] == "July - September 2026"


def test_sync_aum_survives_index_outage(tmp_path):
    db = tmp_path / "offline.db"
    store = Store(db)
    store.init_schema()

    def broken_fetch(url: str) -> bytes:
        raise OSError("offline")

    summary = sync_aum(db, fetch=broken_fetch, log_fn=lambda _: None)
    assert summary["matched"] == 0
    with store.connect(readonly=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scheme_aum").fetchone()[0] == 0
