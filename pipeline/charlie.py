"""Local weekly snapshots for Charlie API and AMFI AAUM.

Full public responses are downloaded to ``data/charlie/raw`` on the laptop.
That directory is intentionally ignored by Git because NAV histories are large.
The processing/filtering happens locally, and only compact sourced slices are
written to ``data/charlie/processed`` for the GitHub workflow to import without
making any network calls.

Weekday split (see README):

* Monday    catalog + bulk category metrics
* Tuesday   full portfolio disclosures
* Wednesday daily NAV histories (for NAV-only since-inception CAGR)
* Thursday  AMFI quarterly AAUM feeds
* Friday    dedicated TER histories (the bulk TER field is not trusted)

AMFI NAV stays on the existing twice-daily GitHub sync.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import sqlite3
import time
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from . import aum as aum_pipeline
from . import details as details_pipeline
from . import holdings as holdings_pipeline

DATA_DIR = Path("data/charlie")
RAW_SUBDIR = "raw"
PROCESSED_SUBDIR = "processed"
MANIFEST_NAME = "manifest.json"

DATASETS = ("catalog", "metrics", "holdings", "hnav", "aum", "ter")
PERIODS = details_pipeline.PERIODS

CATEGORIES_URL = "https://api.charliealpha.in/v1/mf/categories"
SCHEMES_URL = "https://api.charliealpha.in/v1/mf/schemes"
METRICS_BY_CAT_URL = "https://api.charliealpha.in/v1/mf/metrics-by-cat/{slug}"
HOLDINGS_PERIODS_URL = "https://api.charliealpha.in/v1/mf/holdings-periods"
HOLDINGS_URL = holdings_pipeline.HOLDINGS_URL
HNAV_URL = details_pipeline.HNAV_URL
TER_URL = details_pipeline.TER_URL
AMC_PAGE = aum_pipeline.AMC_PAGE
AUM_FEED = aum_pipeline.AUM_FEED

USER_AGENT = "MFDataAPI/1.0 (+https://mfdata.peabox.in)"
REQUEST_DELAY = 0.21  # Charlie public limit: 50 requests / 10 seconds

Fetch = Callable[[str], bytes]
Log = Callable[[str], None]


def default_fetch(url: str) -> bytes:
    """Fetch a public endpoint with a browser-like user agent."""

    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, application/xml"},
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        return response.read()


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _emit(log_fn: Log | None, message: str) -> None:
    if log_fn:
        log_fn(message)


def ensure_dirs(data_dir: Path = DATA_DIR) -> None:
    (data_dir / RAW_SUBDIR).mkdir(parents=True, exist_ok=True)
    (data_dir / PROCESSED_SUBDIR).mkdir(parents=True, exist_ok=True)


def raw_path(dataset: str, data_dir: Path = DATA_DIR) -> Path:
    return data_dir / RAW_SUBDIR / f"{dataset}.jsonl.gz"


def processed_path(name: str, data_dir: Path = DATA_DIR) -> Path:
    return data_dir / PROCESSED_SUBDIR / f"{name}.json"


def _record(url: str, body: bytes, **extra) -> dict:
    return {
        "url": url,
        "fetched_at": _now(),
        "body": base64.b64encode(body).decode("ascii"),
        **extra,
    }


# Public helper for writing synthetic/raw records in tests and manual recovery.
make_record = _record


def body_of(record: dict) -> bytes:
    """Decode a raw record body, whether stored as base64 or JSON."""

    body = record.get("body")
    if isinstance(body, str):
        return base64.b64decode(body)
    if body is None:
        return b""
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def json_of(record: dict) -> dict | list | None:
    try:
        payload = json.loads(body_of(record))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return payload


def write_raw(dataset: str, records: list[dict], data_dir: Path = DATA_DIR) -> tuple[Path, str]:
    """Write a gzip JSONL file and return its path and SHA-256 digest."""

    ensure_dirs(data_dir)
    path = raw_path(dataset, data_dir)
    tmp = path.with_suffix(path.suffix + ".tmp")
    digest = hashlib.sha256()
    with gzip.open(tmp, "wt", encoding="utf-8", newline="\n", compresslevel=6) as handle:
        for record in records:
            line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            handle.write(line)
            digest.update(line.encode("utf-8"))
    tmp.replace(path)
    return path, digest.hexdigest()


def read_raw(dataset: str, data_dir: Path = DATA_DIR) -> list[dict]:
    path = raw_path(dataset, data_dir)
    if not path.exists():
        return []
    records: list[dict] = []
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                records.append(json.loads(line))
    return records


def load_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def load_manifest(data_dir: Path = DATA_DIR) -> dict:
    return load_json(data_dir / MANIFEST_NAME, {"version": 1, "datasets": {}})


def update_manifest(dataset: str, *, data_dir: Path = DATA_DIR, **values) -> dict:
    manifest = load_manifest(data_dir)
    entry = manifest.setdefault("datasets", {}).setdefault(dataset, {})
    entry.update(values)
    entry["updated_at"] = _now()
    manifest["updated_at"] = _now()
    write_json(data_dir / MANIFEST_NAME, manifest)
    return manifest


def _priority_codes(db_path: Path | None, codes: list[int] | None, limit: int | None) -> list[int]:
    if codes is not None:
        selected = [int(code) for code in codes]
    elif db_path is None:
        raise ValueError("db_path is required when codes are not supplied")
    else:
        conn = sqlite3.connect(str(db_path))
        try:
            selected = holdings_pipeline.priority_codes(conn)
        finally:
            conn.close()
    return selected[:limit] if limit is not None else selected


def _priority_code_set(db_path: Path | None) -> set[str] | None:
    """Priority codes as strings, or ``None`` when no local DB is available."""

    if db_path is None or not Path(db_path).exists():
        return None
    conn = sqlite3.connect(str(db_path))
    try:
        return {str(code) for code in holdings_pipeline.priority_codes(conn)}
    finally:
        conn.close()


def fetch_dataset(
    dataset: str,
    *,
    data_dir: Path = DATA_DIR,
    db_path: Path | None = None,
    fetch: Fetch | None = None,
    codes: list[int] | None = None,
    delay: float = REQUEST_DELAY,
    limit: int | None = None,
    log_fn: Log | None = None,
) -> dict:
    """Download one full dataset to the ignored local raw directory."""

    if dataset not in DATASETS:
        raise ValueError(f"Unknown dataset: {dataset}")
    getter = fetch or default_fetch
    ensure_dirs(data_dir)
    records: list[dict] = []
    request_count = 0
    errors = 0

    def get(url: str, **extra) -> bytes:
        nonlocal request_count, errors
        try:
            payload = getter(url)
        except Exception as exc:  # one failed endpoint must not discard the snapshot
            errors += 1
            payload = b"{}"
            records.append({**_record(url, payload, **extra), "error": str(exc)})
            _emit(log_fn, f"  request failed for {url}: {exc}")
        else:
            records.append(_record(url, payload, **extra))
        request_count += 1
        if request_count % 200 == 0:
            _emit(log_fn, f"  fetched {request_count:,} records...")
        if delay:
            time.sleep(delay)
        return payload

    if dataset == "catalog":
        get(CATEGORIES_URL, kind="categories")
        get(SCHEMES_URL, kind="schemes")

    elif dataset == "metrics":
        categories_raw = get(CATEGORIES_URL, kind="categories")
        categories = json.loads(categories_raw)
        slugs = sorted(
            {
                str(item.get("slug") or "").strip()
                for group in categories.get("categories", {}).values()
                for item in group
                if item.get("slug")
            }
        )
        if limit is not None:
            slugs = slugs[:limit]
        for slug in slugs:
            for horizon in PERIODS:
                url = f"{METRICS_BY_CAT_URL.format(slug=slug)}?horizon={horizon}"
                get(url, kind="category_metrics", slug=slug, horizon=horizon)

    elif dataset in {"holdings", "hnav", "ter"}:
        selected = _priority_codes(db_path, codes, limit)
        if dataset == "holdings":
            get(HOLDINGS_PERIODS_URL, kind="coverage")
            for code in selected:
                get(HOLDINGS_URL.format(code=code), kind="holdings", scheme_code=code)
        elif dataset == "hnav":
            for code in selected:
                get(HNAV_URL.format(code=code), kind="hnav", scheme_code=code)
        else:
            for code in selected:
                get(TER_URL.format(code=code), kind="ter", scheme_code=code)

    elif dataset == "aum":
        page = get(AMC_PAGE, kind="aum_index")
        amcs = aum_pipeline.discover_amcs(page)
        feeds = list(amcs.items())
        if limit is not None:
            feeds = feeds[:limit]
        for mf_id, mf_name in feeds:
            get(AUM_FEED.format(mf_id=mf_id), kind="aum_feed", mf_id=mf_id, mf_name=mf_name)

    path, digest = write_raw(dataset, records, data_dir)
    update_manifest(
        dataset,
        data_dir=data_dir,
        raw_file=path.as_posix(),
        raw_sha256=digest,
        records=len(records),
        requests=request_count,
        errors=errors,
        fetched_at=_now(),
        limit=limit,
    )
    _emit(log_fn, f"Downloaded {len(records):,} {dataset} records to {path} ({errors} errors)")
    return {
        "dataset": dataset,
        "records": len(records),
        "errors": errors,
        "raw_file": path.as_posix(),
        "raw_sha256": digest,
        "fetched_at": _now(),
    }


def _load_details(data_dir: Path = DATA_DIR) -> dict[str, dict]:
    payload = load_json(processed_path("details", data_dir), {"schemes": {}})
    return payload.get("schemes", {})


def _save_details(schemes: dict[str, dict], data_dir: Path = DATA_DIR) -> dict:
    counts = {
        "schemes": len(schemes),
        "withTer": sum(1 for row in schemes.values() if row.get("ter") is not None),
        "withRisk": sum(1 for row in schemes.values() if row.get("periods")),
        "withReturns": sum(1 for row in schemes.values() if row.get("sinceInception")),
        "withPeer": sum(
            1
            for row in schemes.values()
            if isinstance(row.get("peer"), dict) and row["peer"].get("periods")
        ),
    }
    write_json(
        processed_path("details", data_dir),
        {
            "version": 1,
            "generatedAt": _now(),
            "source": details_pipeline.SOURCE_NAME,
            "summary": counts,
            "schemes": schemes,
        },
    )
    return counts


def _normalized_periods(values) -> dict:
    if not isinstance(values, dict):
        return {}
    row = {}
    for key, source_key in details_pipeline.RISK_FIELDS:
        number = details_pipeline.number(values.get(source_key))
        if number is not None:
            row[key] = number
    return row


def _peer_slice(payload: dict, slug: str) -> dict:
    source = payload.get("category_medians")
    if not isinstance(source, dict):
        return {"periods": {}}

    periods: dict[str, dict] = {}
    source_periods = source.get("metrics")
    sample_periods = None
    samples = source.get("sample_counts")
    if isinstance(samples, dict):
        sample_periods = samples.get("metrics")
    if not isinstance(source_periods, dict):
        source_periods = {}

    for horizon in PERIODS:
        values = source_periods.get(horizon)
        if not isinstance(values, dict):
            continue
        cagr = details_pipeline.number(values.get("trailing_cagr"))
        if cagr is None:
            continue
        row: dict[str, int | float] = {"trailingCagr": cagr}
        if isinstance(sample_periods, dict):
            horizon_samples = sample_periods.get(horizon)
            if isinstance(horizon_samples, dict):
                count = details_pipeline.integer(horizon_samples.get("trailing_cagr"))
                if count is not None:
                    row["sampleCount"] = count
        periods[horizon] = row

    return {
        "category": str(payload.get("category") or "").strip() or None,
        "peerCount": details_pipeline.integer(source.get("peer_count")),
        "periods": periods,
        "source": details_pipeline.SOURCE_NAME,
        "sourceUrl": f"{METRICS_BY_CAT_URL.format(slug=slug)}?horizon=1Y",
    }


def _process_catalog(data_dir: Path, db_path: Path | None, log_fn: Log | None) -> dict:
    payloads = {}
    for record in read_raw("catalog", data_dir):
        if record.get("error"):
            continue
        payloads[record.get("kind") or record["url"]] = json_of(record)
    previous = load_json(processed_path("catalog", data_dir), {})
    categories = payloads.get("categories") or previous.get("categories") or {}
    source_schemes = payloads.get("schemes") or previous.get("schemes") or {}

    # The full Charlie directory has ~9k rows. Keep only the priority schemes
    # used by the public fund cards in the tracked snapshot.
    selected = _priority_code_set(db_path)
    source_groups = source_schemes.get("categories", []) if isinstance(source_schemes, dict) else []
    groups = []
    count = 0
    for group in (source_groups if isinstance(source_groups, list) else []):
        if not isinstance(group, dict):
            continue
        rows = []
        for item in group.get("schemes", []):
            if not isinstance(item, dict):
                continue
            code = str(item.get("code") or "").strip()
            if selected is not None and code not in selected:
                continue
            rows.append(item)
        groups.append({**group, "schemes": rows, "prioritySchemes": len(rows)})
        count += len(rows)
    compact_schemes = {
        **(source_schemes if isinstance(source_schemes, dict) else {}),
        "categories": groups,
        "total_schemes": count,
    }
    write_json(
        processed_path("catalog", data_dir),
        {
            "version": 1,
            "generatedAt": _now(),
            "priorityOnly": selected is not None,
            "categories": categories,
            "schemes": compact_schemes,
        },
    )
    _emit(
        log_fn,
        f"Processed catalog snapshot: {count:,} priority schemes in {len(groups):,} categories",
    )
    return {"schemes": count, "categories": len(groups)}


def _process_metrics(data_dir: Path, db_path: Path | None, log_fn: Log | None) -> dict:
    schemes = _load_details(data_dir)
    selected = _priority_code_set(db_path)
    if selected is not None:
        schemes = {code: row for code, row in schemes.items() if code in selected}
    for record in read_raw("metrics", data_dir):
        if record.get("kind") != "category_metrics":
            continue
        payload = json_of(record)
        if not isinstance(payload, dict):
            continue
        horizon = str(payload.get("horizon") or "").strip()
        slug = str(record.get("slug") or payload.get("category_slug") or "").strip()
        if horizon not in PERIODS or not slug:
            continue
        peer = _peer_slice(payload, slug)
        for row in payload.get("schemes", []):
            if not isinstance(row, dict):
                continue
            code = str(row.get("code") or "").strip()
            if not code:
                continue
            if selected is not None and code not in selected:
                continue
            entry = schemes.setdefault(code, {"periods": {}, "peer": None})
            previous_peer = entry.get("peer") if isinstance(entry.get("peer"), dict) else {}
            merged_peer = dict(previous_peer)
            for key in ("category", "peerCount", "source", "sourceUrl"):
                if peer.get(key) is not None:
                    merged_peer[key] = peer[key]
            merged_periods = dict(merged_peer.get("periods") or {})
            merged_periods.update(peer.get("periods") or {})
            merged_peer["periods"] = merged_periods

            # The bulk ``ter`` field is unreliable for some schemes. TER is
            # stored only by the dedicated ``ter`` dataset below.
            entry.update(
                {
                    "dataAsOf": str(row.get("data_as_of") or "").strip() or None,
                    "allTimeMaxDrawdown": details_pipeline.number(
                        row.get("all_time_max_drawdown")
                    ),
                    "periods": {
                        **(entry.get("periods") or {}),
                        horizon: _normalized_periods(row.get("metrics")),
                    },
                    "peer": merged_peer,
                    "terUrl": details_pipeline.TER_URL.format(code=code),
                    "metricsUrl": details_pipeline.METRICS_URL.format(code=code),
                    "source": details_pipeline.SOURCE_NAME,
                }
            )
            # ``benchmark`` is not in the bulk response; keep a prior sourced
            # value if one was captured by an earlier per-scheme snapshot.
            entry.setdefault("benchmark", None)

    counts = _save_details(schemes, data_dir)
    _emit(
        log_fn,
        f"Processed bulk metrics: {counts['schemes']:,} schemes, "
        f"{counts['withPeer']:,} with peer medians",
    )
    return counts


def _process_hnav(data_dir: Path, log_fn: Log | None) -> dict:
    schemes = _load_details(data_dir)
    updated = 0
    for record in read_raw("hnav", data_dir):
        if record.get("kind") != "hnav":
            continue
        code = int(record["scheme_code"])
        parsed = details_pipeline.parse_since_inception(body_of(record), scheme_code=code)
        if not parsed:
            continue
        entry = schemes.setdefault(str(code), {"periods": {}, "peer": None})
        entry["sinceInception"] = parsed
        entry.setdefault("terUrl", details_pipeline.TER_URL.format(code=code))
        entry.setdefault("metricsUrl", details_pipeline.METRICS_URL.format(code=code))
        entry.setdefault("source", details_pipeline.SOURCE_NAME)
        updated += 1
    _save_details(schemes, data_dir)
    _emit(log_fn, f"Processed NAV histories: {updated:,} since-inception CAGRs")
    return {"updated": updated}


def _process_ter(data_dir: Path, log_fn: Log | None) -> dict:
    """Apply dedicated TER histories over the bulk metrics snapshot."""

    schemes = _load_details(data_dir)
    updated = 0
    for record in read_raw("ter", data_dir):
        if record.get("kind") != "ter":
            continue
        code = int(record["scheme_code"])
        payload = json_of(record)
        if not isinstance(payload, dict):
            continue
        ter = details_pipeline.number(payload.get("latest_ter"))
        if ter is None or ter < 0:
            continue
        entry = schemes.setdefault(str(code), {"periods": {}, "peer": None})
        entry["ter"] = ter
        entry["terDate"] = str(payload.get("latest_date") or "").strip() or None
        entry["terUrl"] = TER_URL.format(code=code)
        entry.setdefault("metricsUrl", details_pipeline.METRICS_URL.format(code=code))
        entry.setdefault("source", details_pipeline.SOURCE_NAME)
        updated += 1
    _save_details(schemes, data_dir)
    _emit(log_fn, f"Processed dedicated TER histories: {updated:,} schemes")
    return {"updated": updated}


def _process_holdings(data_dir: Path, log_fn: Log | None) -> dict:
    previous = load_json(processed_path("holdings", data_dir), {"schemes": {}})
    schemes: dict[str, dict] = dict(previous.get("schemes") or {})
    for record in read_raw("holdings", data_dir):
        if record.get("kind") != "holdings":
            continue
        parsed = holdings_pipeline.parse_holdings(body_of(record))
        if not parsed:
            continue
        code = str(record.get("scheme_code") or parsed["code"]).strip()
        if code:
            schemes[code] = parsed
    write_json(
        processed_path("holdings", data_dir),
        {
            "version": 1,
            "generatedAt": _now(),
            "source": holdings_pipeline.SOURCE_NAME,
            "topN": holdings_pipeline.TOP_N,
            "summary": {"schemes": len(schemes)},
            "schemes": schemes,
        },
    )
    _emit(log_fn, f"Processed holdings: top {holdings_pipeline.TOP_N} for {len(schemes):,} schemes")
    return {"schemes": len(schemes)}


def _process_aum(data_dir: Path, db_path: Path | None, log_fn: Log | None) -> dict:
    if db_path is None:
        raise ValueError("db_path is required to match AAUM rows")
    page = b""
    feeds = []
    for record in read_raw("aum", data_dir):
        if record.get("kind") == "aum_index":
            page = body_of(record)
        elif record.get("kind") == "aum_feed":
            feeds.append(record)

    amcs = aum_pipeline.discover_amcs(page)
    items = []
    for record in feeds:
        mf_id = str(record.get("mf_id") or "")
        house = str(record.get("mf_name") or amcs.get(mf_id, ""))
        items.extend(aum_pipeline.parse_aum_feed(body_of(record), house))

    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        matched = aum_pipeline.match_items(conn, items)
    finally:
        conn.close()
    previous = load_json(processed_path("aum", data_dir), {"schemes": {}})
    rows = dict(previous.get("schemes") or {})
    rows.update({str(code): row for code, row in matched.items()})
    write_json(
        processed_path("aum", data_dir),
        {
            "version": 1,
            "generatedAt": _now(),
            "source": "AMFI scheme-wise AAUM RSS",
            "summary": {"feedItems": len(items), "matched": len(rows)},
            "schemes": rows,
        },
    )
    _emit(log_fn, f"Processed AAUM feeds: {len(rows):,} schemes matched")
    return {"feedItems": len(items), "matched": len(rows)}


def process_dataset(
    dataset: str,
    *,
    data_dir: Path = DATA_DIR,
    db_path: Path | None = None,
    log_fn: Log | None = None,
) -> dict:
    """Filter a full local raw snapshot into a compact tracked JSON file."""

    if dataset not in DATASETS:
        raise ValueError(f"Unknown dataset: {dataset}")
    if dataset == "catalog":
        result = _process_catalog(data_dir, db_path, log_fn)
    elif dataset == "metrics":
        result = _process_metrics(data_dir, db_path, log_fn)
    elif dataset == "hnav":
        result = _process_hnav(data_dir, log_fn)
    elif dataset == "ter":
        result = _process_ter(data_dir, log_fn)
    elif dataset == "holdings":
        result = _process_holdings(data_dir, log_fn)
    else:
        result = _process_aum(data_dir, db_path, log_fn)
    update_manifest(dataset, data_dir=data_dir, processed_at=_now(), processed=result)
    return result


def seed_from_db(
    db_path: Path,
    *,
    data_dir: Path = DATA_DIR,
    log_fn: Log | None = None,
) -> dict:
    """Seed compact snapshots from an existing local database (no network)."""

    ensure_dirs(data_dir)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        details: dict[str, dict] = {}
        for row in conn.execute(
            "SELECT scheme_code, ter, ter_date, details_json, source, source_url "
            "FROM scheme_details"
        ):
            try:
                parsed = json.loads(row["details_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            parsed["ter"] = row["ter"]
            parsed["terDate"] = row["ter_date"]
            parsed["source"] = row["source"]
            parsed["metricsUrl"] = row["source_url"]
            details[str(row["scheme_code"])] = parsed
        detail_counts = _save_details(details, data_dir)

        holdings: dict[str, dict] = {}
        for row in conn.execute("SELECT scheme_code FROM scheme_holdings"):
            parsed = holdings_pipeline.load_holdings(conn, int(row["scheme_code"]))
            if parsed:
                holdings[str(row["scheme_code"])] = parsed
        write_json(
            processed_path("holdings", data_dir),
            {
                "version": 1,
                "generatedAt": _now(),
                "source": holdings_pipeline.SOURCE_NAME,
                "topN": holdings_pipeline.TOP_N,
                "summary": {"schemes": len(holdings)},
                "schemes": holdings,
            },
        )

        aum_rows: dict[str, dict] = {}
        for row in conn.execute(
            "SELECT scheme_code, aum_lacs, quarter, source FROM scheme_aum"
        ):
            aum_rows[str(row["scheme_code"])] = {
                "scheme_code": int(row["scheme_code"]),
                "aum_lacs": float(row["aum_lacs"]),
                "quarter": row["quarter"],
                "source": row["source"],
            }
        write_json(
            processed_path("aum", data_dir),
            {
                "version": 1,
                "generatedAt": _now(),
                "source": "AMFI scheme-wise AAUM RSS",
                "summary": {"matched": len(aum_rows)},
                "schemes": aum_rows,
            },
        )
    finally:
        conn.close()

    for dataset in DATASETS:
        update_manifest(dataset, data_dir=data_dir, seeded_from_db_at=_now(), raw_file=None)
    _emit(
        log_fn,
        f"Seeded snapshots from database: {detail_counts['schemes']:,} details, "
        f"{len(holdings):,} holdings, {len(aum_rows):,} AAUM rows",
    )
    return {**detail_counts, "holdings": len(holdings), "aum": len(aum_rows)}


def import_processed(
    db_path: Path | str,
    *,
    data_dir: Path = DATA_DIR,
    log_fn: Log | None = None,
) -> dict:
    """Load tracked compact snapshots into SQLite. This never uses the network."""

    conn = sqlite3.connect(str(db_path), timeout=60)
    conn.row_factory = sqlite3.Row
    totals = {"details": 0, "holdings": 0, "aum": 0}
    try:
        details_payload = load_json(processed_path("details", data_dir), None)
        if isinstance(details_payload, dict):
            for code, parsed in (details_payload.get("schemes") or {}).items():
                if isinstance(parsed, dict):
                    details_pipeline.store_details(conn, int(code), parsed)
                    totals["details"] += 1

        holdings_payload = load_json(processed_path("holdings", data_dir), None)
        if isinstance(holdings_payload, dict):
            for code, parsed in (holdings_payload.get("schemes") or {}).items():
                if isinstance(parsed, dict):
                    holdings_pipeline.store_holdings(conn, int(code), parsed)
                    totals["holdings"] += 1

        aum_payload = load_json(processed_path("aum", data_dir), None)
        if isinstance(aum_payload, dict):
            for code, row in (aum_payload.get("schemes") or {}).items():
                if isinstance(row, dict):
                    aum_pipeline.store_aum(conn, int(code), row)
                    totals["aum"] += 1
    finally:
        conn.close()

    _emit(
        log_fn,
        "Imported local snapshots: "
        f"{totals['details']:,} details, {totals['holdings']:,} holdings, "
        f"{totals['aum']:,} AAUM rows",
    )
    return totals


def snapshot_status(data_dir: Path = DATA_DIR) -> list[dict]:
    """Return freshness information for each scheduled dataset."""

    manifest = load_manifest(data_dir)
    rows = []
    for dataset in DATASETS:
        entry = manifest.get("datasets", {}).get(dataset, {})
        fetched_at = entry.get("fetched_at")
        age_days = None
        if fetched_at:
            try:
                age_days = (datetime.now(UTC) - datetime.fromisoformat(fetched_at)).days
            except ValueError:
                age_days = None
        rows.append(
            {
                "dataset": dataset,
                "fetchedAt": fetched_at,
                "ageDays": age_days,
                "records": entry.get("records", 0),
                "processedAt": entry.get("processed_at"),
            }
        )
    return rows
