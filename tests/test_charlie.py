from __future__ import annotations

import json
import sqlite3

from pipeline import aum as aum_pipeline
from pipeline import charlie
from pipeline import details as details_pipeline
from pipeline import holdings as holdings_pipeline

SLUG = "large-mid-cap"
CATEGORY = "Equity Scheme - Large & Mid Cap Fund"


def _metrics_payload(horizon: str) -> dict:
    return {
        "category": CATEGORY,
        "category_slug": SLUG,
        "horizon": horizon,
        "total_schemes": 2,
        "schemes": [
            {
                "code": "1",
                "name": "Fund A",
                "data_as_of": "2026-11-27",
                "ter": 0.0,
                "ter_date": "2026-11-28",
                "all_time_max_drawdown": -20.5,
                "metrics": {
                    "trailing_cagr": 12.0,
                    "sharpe_ratio": 0.5,
                    "amfi_volatility": 16.0,
                },
            },
            {
                "code": "2",
                "name": "Fund B",
                "data_as_of": "2026-11-27",
                "ter": 1.25,
                "ter_date": "2026-11-28",
                "metrics": {"trailing_cagr": 9.0},
            },
        ],
        "category_medians": {
            "peer_count": 152,
            "metrics": {
                horizon: {"trailing_cagr": 11.5, "sharpe_ratio": 0.42},
            },
            "sample_counts": {
                "metrics": {horizon: {"trailing_cagr": 118}},
            },
        },
    }


def _seed_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE schemes (
            scheme_code INTEGER PRIMARY KEY, scheme_name TEXT, fund_house TEXT,
            scheme_type TEXT
        );
        CREATE TABLE scheme_aum (
            scheme_code INTEGER PRIMARY KEY, aum_lacs REAL, quarter TEXT,
            source TEXT, updated_at TEXT
        );
        INSERT INTO schemes VALUES (1, 'Fund A', 'Test AMC', 'Open Ended Equity');
        INSERT INTO schemes VALUES (2, 'Fund B', 'Test AMC', 'Open Ended Equity');
        INSERT INTO scheme_aum VALUES (1, 200000.0, 'Apr-Jun 2026', 'AMFI', '2026-11-30');
        """
    )
    details_pipeline.ensure_schema(conn)
    holdings_pipeline.ensure_schema(conn)
    aum_pipeline.ensure_schema(conn)
    conn.commit()
    conn.close()


def test_fetch_metrics_uses_bulk_category_endpoints(tmp_path):
    data_dir = tmp_path / "charlie"

    def fetch(url: str) -> bytes:
        if url == charlie.CATEGORIES_URL:
            return json.dumps({"categories": {"Equity": [{"slug": SLUG}]}}).encode()
        if "metrics-by-cat" in url:
            if "horizon=5Y" in url:
                raise RuntimeError("temporary outage")
            return json.dumps(_metrics_payload(url.rsplit("horizon=", 1)[1])).encode()
        raise AssertionError(f"unexpected URL: {url}")

    summary = charlie.fetch_dataset(
        "metrics", data_dir=data_dir, fetch=fetch, delay=0, limit=1
    )

    assert summary["records"] == 5  # categories + four horizons
    assert summary["errors"] == 1
    assert charlie.raw_path("metrics", data_dir).exists()
    records = charlie.read_raw("metrics", data_dir)
    assert sum(1 for row in records if row.get("kind") == "category_metrics") == 4
    manifest = charlie.load_manifest(data_dir)
    assert manifest["datasets"]["metrics"]["requests"] == 5


def test_process_catalog_filters_full_directory(tmp_path):
    db = tmp_path / "mfdata.db"
    data_dir = tmp_path / "charlie"
    _seed_db(db)
    schemes = {
        "total_categories": 1,
        "total_schemes": 3,
        "categories": [
            {
                "category": CATEGORY,
                "category_slug": SLUG,
                "asset_class": "Equity",
                "total_schemes": 3,
                "schemes": [
                    {"code": code, "name": f"Fund {code}"} for code in ("1", "2", "3")
                ],
            }
        ],
    }
    charlie.write_raw(
        "catalog",
        [
            charlie.make_record(
                charlie.CATEGORIES_URL,
                json.dumps({"categories": {"Equity": [{"slug": SLUG}]}}).encode(),
                kind="categories",
            ),
            charlie.make_record(
                charlie.SCHEMES_URL, json.dumps(schemes).encode(), kind="schemes"
            ),
        ],
        data_dir,
    )

    result = charlie.process_dataset("catalog", data_dir=data_dir, db_path=db)

    stored = charlie.load_json(charlie.processed_path("catalog", data_dir), {})
    group = stored["schemes"]["categories"][0]
    assert result == {"schemes": 1, "categories": 1}
    assert stored["schemes"]["total_schemes"] == 1
    assert [row["code"] for row in group["schemes"]] == ["1"]
    assert group["prioritySchemes"] == 1


def test_process_metrics_keeps_only_priority_schemes(tmp_path):
    db = tmp_path / "mfdata.db"
    data_dir = tmp_path / "charlie"
    _seed_db(db)
    payload = _metrics_payload("1Y")
    payload["schemes"].append(
        {
            "code": "3",
            "name": "Out of scope fund",
            "metrics": {"trailing_cagr": 5.0},
        }
    )
    charlie.write_raw(
        "metrics",
        [
            charlie.make_record(
                f"{charlie.METRICS_BY_CAT_URL.format(slug=SLUG)}?horizon=1Y",
                json.dumps(payload).encode(),
                kind="category_metrics",
                slug=SLUG,
                horizon="1Y",
            )
        ],
        data_dir,
    )

    result = charlie.process_dataset("metrics", data_dir=data_dir, db_path=db)

    stored = charlie.load_json(charlie.processed_path("details", data_dir), {})
    assert result["schemes"] == 1
    assert set(stored["schemes"]) == {"1"}


def test_process_metrics_and_hnav_merge_into_compact_details(tmp_path):
    data_dir = tmp_path / "charlie"
    payload = json.dumps(_metrics_payload("1Y")).encode()
    payload_3y = json.dumps(_metrics_payload("3Y")).encode()
    charlie.write_raw(
        "metrics",
        [
            charlie.make_record(
                f"{charlie.METRICS_BY_CAT_URL.format(slug=SLUG)}?horizon=1Y",
                payload,
                kind="category_metrics",
                slug=SLUG,
                horizon="1Y",
            ),
            charlie.make_record(
                f"{charlie.METRICS_BY_CAT_URL.format(slug=SLUG)}?horizon=3Y",
                payload_3y,
                kind="category_metrics",
                slug=SLUG,
                horizon="3Y",
            ),
        ],
        data_dir,
    )

    counts = charlie.process_dataset("metrics", data_dir=data_dir)

    details = charlie.load_json(charlie.processed_path("details", data_dir), {})
    fund = details["schemes"]["1"]
    # The bulk feed's TER field is not trusted; only the dedicated TER job sets it.
    assert fund.get("ter") is None
    assert fund.get("terDate") is None
    assert fund["periods"]["1Y"]["trailingCagr"] == 12.0
    assert fund["periods"]["3Y"]["sharpeRatio"] == 0.5
    assert fund["peer"]["peerCount"] == 152
    assert fund["peer"]["periods"]["1Y"]["trailingCagr"] == 11.5
    assert fund["peer"]["periods"]["1Y"]["sampleCount"] == 118
    assert fund["peer"]["periods"]["3Y"]["trailingCagr"] == 11.5
    assert fund["metricsUrl"].endswith("/metrics/1")
    assert counts["withPeer"] == 2

    hnav = json.dumps(
        {
            "scheme_code": "1",
            "dates": ["2016-11-28", "2026-11-27"],
            "nav": [10.0, 20.0],
        }
    ).encode()
    charlie.write_raw(
        "hnav",
        [charlie.make_record(charlie.HNAV_URL.format(code=1), hnav, kind="hnav", scheme_code=1)],
        data_dir,
    )
    charlie.process_dataset("hnav", data_dir=data_dir)

    details = charlie.load_json(charlie.processed_path("details", data_dir), {})
    since = details["schemes"]["1"]["sinceInception"]
    assert since["startDate"] == "2016-11-28"
    assert since["endDate"] == "2026-11-27"
    assert since["sourceUrl"].endswith("/hnav/1")

    ter = json.dumps(
        {
            "scheme_code": "1",
            "latest_ter": 0.0,  # a real zero TER must be kept
            "latest_date": "2026-11-28",
            "dates": ["2026-11-27", "2026-11-28"],
            "ter": [0.0, 0.0],
        }
    ).encode()
    charlie.write_raw(
        "ter",
        [charlie.make_record(charlie.TER_URL.format(code=1), ter, kind="ter", scheme_code=1)],
        data_dir,
    )
    charlie.process_dataset("ter", data_dir=data_dir)

    details = charlie.load_json(charlie.processed_path("details", data_dir), {})
    assert details["schemes"]["1"]["ter"] == 0.0
    assert details["schemes"]["1"]["terDate"] == "2026-11-28"
    assert details["schemes"]["1"]["terUrl"].endswith("/ter/1")


def test_process_holdings_filters_full_disclosure_locally(tmp_path):
    data_dir = tmp_path / "charlie"
    holdings = [
        {
            "name": f"Stock {index}",
            "holding_pct": 30 - index,
            "holding_type": "Equity",
        }
        for index in range(25)
    ]
    holdings.extend(
        [
            {"name": "Cash", "holding_pct": 5, "holding_type": "Cash"},
            {"name": "Zero", "holding_pct": 0, "holding_type": "Equity"},
        ]
    )
    payload = json.dumps(
        {
            "amfi_code": "1",
            "as_of": "2026-10-31",
            "total_holdings": len(holdings),
            "holdings": holdings,
            "asset_allocation": {"Equity": 95.0, "Cash": 5.0},
        }
    ).encode()
    charlie.write_raw(
        "holdings",
        [
            charlie.make_record(
                charlie.HOLDINGS_URL.format(code=1),
                payload,
                kind="holdings",
                scheme_code=1,
            )
        ],
        data_dir,
    )

    result = charlie.process_dataset("holdings", data_dir=data_dir)

    stored = charlie.load_json(charlie.processed_path("holdings", data_dir), {})
    rows = stored["schemes"]["1"]["holdings"]
    assert result["schemes"] == 1
    assert len(rows) == 20
    assert rows[0]["name"] == "Stock 0"
    assert all(row["name"] not in {"Cash", "Zero"} for row in rows)
    assert stored["schemes"]["1"]["asset_allocation"]["Cash"] == 5.0


def test_import_processed_uses_no_network(tmp_path):
    db = tmp_path / "mfdata.db"
    data_dir = tmp_path / "charlie"
    _seed_db(db)

    charlie.write_json(
        charlie.processed_path("details", data_dir),
        {
            "schemes": {
                "1": {
                    "ter": 0.84,
                    "terDate": "2026-11-28",
                    "periods": {"3Y": {"trailingCagr": 12.91}},
                    "peer": None,
                    "metricsUrl": charlie.details_pipeline.METRICS_URL.format(code=1),
                    "source": details_pipeline.SOURCE_NAME,
                }
            }
        },
    )
    charlie.write_json(
        charlie.processed_path("holdings", data_dir),
        {
            "schemes": {
                "1": {
                    "as_of": "2026-10-31",
                    "total_holdings": 20,
                    "holdings": [{"name": "Stock", "weightPercent": 9.5}],
                    "asset_allocation": {"Equity": 100.0},
                    "source": holdings_pipeline.SOURCE_NAME,
                    "source_url": charlie.HOLDINGS_URL.format(code=1),
                }
            }
        },
    )
    charlie.write_json(
        charlie.processed_path("aum", data_dir),
        {
            "schemes": {
                "1": {
                    "scheme_code": 1,
                    "aum_lacs": 200000.0,
                    "quarter": "Apr-Jun 2026",
                    "source": "AMFI scheme-wise AAUM RSS",
                }
            }
        },
    )

    totals = charlie.import_processed(db, data_dir=data_dir)

    assert totals == {"details": 1, "holdings": 1, "aum": 1}
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    stored_details = details_pipeline.load_details(conn, 1)
    assert stored_details["ter"] == 0.84
    stored_holdings = holdings_pipeline.load_holdings(conn, 1)
    assert stored_holdings["holdings"][0]["name"] == "Stock"
    aum_row = conn.execute("SELECT aum_lacs FROM scheme_aum WHERE scheme_code = 1").fetchone()
    assert aum_row["aum_lacs"] == 200000.0
    conn.close()


def test_snapshot_status_reports_scheduled_datasets(tmp_path):
    data_dir = tmp_path / "charlie"
    charlie.update_manifest(
        "metrics",
        data_dir=data_dir,
        fetched_at="2026-11-30T07:00:00+00:00",
        records=257,
        processed_at="2026-11-30T07:05:00+00:00",
    )

    rows = {row["dataset"]: row for row in charlie.snapshot_status(data_dir)}

    assert set(rows) == set(charlie.DATASETS)
    assert rows["metrics"]["records"] == 257
    assert rows["metrics"]["processedAt"] == "2026-11-30T07:05:00+00:00"
    assert rows["holdings"]["fetchedAt"] is None
