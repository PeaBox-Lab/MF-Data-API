"""Generate one public static HTML fund card per scheme.

Usage:
    python scripts/generate_fund_pages.py \
        --out public/funds --api-dir public/api/v1 \
        --base-url https://mfdata.peabox.in

The generated pages and JSON are additive: existing NAV API exports are not
modified.  AUM comes from the ingested AMFI AAUM table, top holdings from AMC
portfolio disclosures, and TER/returns/peer/risk metrics from public fund-data
feeds.  Internal vendor names and URLs are never rendered.  Values without a
source stay clearly unavailable rather than being estimated.
"""

from __future__ import annotations

import argparse
import html
import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.config import load_settings  # noqa: E402
from pipeline.funds import (  # noqa: E402
    COMMODITIES,
    DEBT,
    EQUITY,
    HYBRID,
    NOTES,
    asset_url,
    group_summary,
    holdings_payload,
    iter_fund_cards,
    page_path,
)

GROUP_PAGES = {
    EQUITY: "holdings-equity.html",
    DEBT: "holdings-debt.html",
    HYBRID: "holdings-hybrid.html",
    COMMODITIES: "holdings-commodities.html",
}


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def pct(value) -> str:
    return "—" if value is None else f"{float(value):+.2f}%"


def aum_text(card: dict) -> str:
    value = card.get("avgAumCrore")
    return "Not available" if value is None else f"₹{float(value):,.2f} cr"


def weight_text(value) -> str:
    return "—" if value is None else f"{float(value):.2f}%"


def allocation_chips(allocation: dict) -> str:
    physical = allocation.get("physical") if isinstance(allocation, dict) else None
    if not isinstance(physical, dict):
        return ""
    labels = (
        ("equity_pct", "Equity"),
        ("debt_pct", "Debt"),
        ("fund_unit_pct", "Fund units"),
        ("commodity_pct", "Commodity"),
        ("cash_pct", "Cash"),
    )
    chips = []
    for key, label in labels:
        try:
            number = float(physical.get(key))
        except (TypeError, ValueError):
            continue
        if number > 0:
            chips.append(f'<span class="pill">{esc(label)} {number:.2f}%</span>')
    return f'<div class="allocation-chips">{"".join(chips)}</div>' if chips else ""


def holdings_section(card: dict) -> str:
    rows = card.get("topHoldings") or []
    if not rows:
        return (
            '<section class="card" style="padding:24px;margin-top:24px">'
            "<h2>Top holdings</h2>"
            '<p class="muted">Not available — no sourced portfolio disclosure for this scheme.</p>'
            "</section>"
        )

    total = card.get("holdingsTotal")
    count = card.get("holdingsCount") or len(rows)
    scope = f"Top {count} of {total}" if total else f"Top {count}"
    as_of = esc(card.get("holdingsAsOf") or "—")
    source = card.get("holdingsSource") or "Public AMC portfolio disclosures"
    source_url = card.get("holdingsSourceUrl")
    source_html = (
        f'<a href="{esc(source_url)}" rel="noopener">{esc(source)}</a>'
        if source_url
        else esc(source)
    )

    body = []
    for index, item in enumerate(rows, start=1):
        name = esc(item.get("name") or "—")
        meta_parts = [str(item[key]) for key in ("industry", "type") if item.get(key)]
        meta_html = (
            f'<div class="holding-meta">{esc(" · ".join(meta_parts))}</div>'
            if meta_parts
            else ""
        )
        isin = esc(item.get("isin") or "—")
        label = esc(weight_text(item.get("weightPercent")))
        try:
            width = max(0.0, min(float(item.get("weightPercent") or 0), 100.0))
        except (TypeError, ValueError):
            width = 0.0
        body.append(
            "<tr>"
            f"<td>{index}</td>"
            f'<td><strong>{name}</strong>{meta_html}</td>'
            f"<td><code>{isin}</code></td>"
            f'<td><div class="holding-weight"><strong>{label}</strong>'
            f'<span class="weight-track"><span style="width:{width:.2f}%"></span></span>'
            "</div></td>"
            "</tr>"
        )

    return (
        '<section class="card holdings-section" style="padding:24px;margin-top:24px">'
        '<div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center">'
        "<h2 style=\"margin:0\">Top holdings</h2>"
        f'<span class="pill">{esc(scope)}</span>'
        "</div>"
        f'<p class="muted text-sm">As of {as_of} · Source: {source_html}</p>'
        f'{allocation_chips(card.get("assetAllocation") or {})}'
        '<div class="table-wrap" style="margin-top:14px">'
        "<table>"
        "<thead><tr><th>#</th><th>Holding</th><th>ISIN</th>"
        "<th>Allocation (% of NAV)</th></tr></thead>"
        f'<tbody>{"".join(body)}</tbody>'
        "</table>"
        "</div>"
        '<p class="muted text-sm" style="margin-top:14px">'
        "Weights are from the latest AMC portfolio disclosure, not live positions. "
        "Cash rows and non-positive weights are excluded from the top list."
        "</p>"
        "</section>"
    )


def _detail(label: str, value: str) -> str:
    return (
        '<div class="detail-row">'
        f'<span class="detail-label">{esc(label)}</span>'
        f'<span class="detail-value">{value}</span>'
        "</div>"
    )


def _stat(label: str, value: str, sub: str = "") -> str:
    sub_html = f'<div class="stat-label">{esc(sub)}</div>' if sub else ""
    return (
        '<div class="stat">'
        f'<div class="stat-value">{value}</div>'
        f'<div class="stat-label">{esc(label)}</div>'
        f"{sub_html}"
        "</div>"
    )


def source_link(url, label: str) -> str:
    if not url:
        return esc(label)
    return f'<a href="{esc(url)}" rel="noopener">{esc(label)}</a>'


def expense_ratio_detail(card: dict) -> str:
    value = card.get("expenseRatio")
    if value is None:
        return '<span class="muted">Pending source</span>'
    label = f"{float(value):.2f}%"
    as_of = card.get("expenseRatioAsOf")
    return esc(f"{label} · {as_of}" if as_of else label)


def _risk_value(values: dict, key: str, suffix: str = "") -> str:
    if key not in values:
        return "—"
    return f"{float(values[key]):.2f}{suffix}"


def risk_detail(card: dict) -> str:
    periods = card.get("riskMetrics") or {}
    for period in ("3Y", "1Y", "5Y", "10Y"):
        values = periods.get(period)
        if not isinstance(values, dict) or not values:
            continue
        parts = []
        if "sharpeRatio" in values:
            parts.append(f"{period} Sharpe {_risk_value(values, 'sharpeRatio')}")
        if "trailingCagr" in values:
            parts.append(f"CAGR {_risk_value(values, 'trailingCagr', '%')}")
        as_of = card.get("riskAsOf")
        label = " · ".join(parts)
        return esc(f"{label} · {as_of}" if as_of else label)
    return '<span class="muted">Not available</span>'


def returns_detail(card: dict) -> str:
    parts = []
    since = card.get("sinceInceptionCagr")
    if since is not None:
        parts.append(f"Since inception {float(since):.2f}%")
    periods = card.get("riskMetrics") or {}
    for period in ("3Y", "1Y", "5Y", "10Y"):
        values = periods.get(period)
        if isinstance(values, dict) and "trailingCagr" in values:
            parts.append(f"{period} {_risk_value(values, 'trailingCagr', '%')}")
            break
    return esc(" · ".join(parts)) if parts else '<span class="muted">Not available</span>'


def peer_detail(card: dict) -> str:
    peer = card.get("peerGroup") or {}
    periods = peer.get("periods") or {}
    for period in ("3Y", "1Y", "5Y", "10Y"):
        values = periods.get(period)
        if not isinstance(values, dict) or "trailingCagr" not in values:
            continue
        label = f"{period} median {float(values['trailingCagr']):.2f}%"
        if values.get("sampleCount"):
            label += f" (n={values['sampleCount']})"
        return esc(label)
    return '<span class="muted">Not available</span>'


def returns_section(card: dict) -> str:
    fund_periods = card.get("riskMetrics") or {}
    peer = card.get("peerGroup") or {}
    peer_periods = peer.get("periods") or {}
    since = card.get("sinceInceptionCagr")
    has_fund_returns = since is not None or any(
        isinstance(values, dict) and "trailingCagr" in values
        for values in fund_periods.values()
    )
    if not has_fund_returns and not peer_periods:
        return (
            '<section class="card" style="padding:24px;margin-top:24px">'
            "<h2>Returns &amp; peer comparison</h2>"
            '<p class="muted">Not available — no sourced return or peer data for this scheme.</p>'
            "</section>"
        )

    def row(label: str, fund_value, peer_value, sample=None) -> str:
        fund_text = "—" if fund_value is None else f"{float(fund_value):.2f}%"
        peer_text = "—" if peer_value is None else f"{float(peer_value):.2f}%"
        if fund_value is None or peer_value is None:
            difference = "—"
        else:
            difference = f"{float(fund_value) - float(peer_value):+.2f} pp"
        sample_text = "—" if sample in (None, "") else esc(sample)
        return (
            "<tr>"
            f"<td>{esc(label)}</td>"
            f"<td>{fund_text}</td>"
            f"<td>{peer_text}</td>"
            f"<td>{difference}</td>"
            f"<td>{sample_text}</td>"
            "</tr>"
        )

    rows = [row("Since inception", since, None)]
    for period in ("1Y", "3Y", "5Y", "10Y"):
        values = fund_periods.get(period)
        peer_values = peer_periods.get(period)
        fund_value = values.get("trailingCagr") if isinstance(values, dict) else None
        peer_value = peer_values.get("trailingCagr") if isinstance(peer_values, dict) else None
        sample = peer_values.get("sampleCount") if isinstance(peer_values, dict) else None
        if fund_value is not None or peer_value is not None:
            rows.append(row(period, fund_value, peer_value, sample))

    foot = []
    if card.get("riskAsOf"):
        foot.append(f"As of {esc(card['riskAsOf'])}")
    if peer.get("peerCount"):
        foot.append(f"Peer group: {esc(peer['peerCount'])} schemes")
    if peer.get("category"):
        foot.append(f"Category {esc(peer['category'])}")
    sources = []
    if card.get("sinceInceptionSourceUrl"):
        sources.append(source_link(card["sinceInceptionSourceUrl"], "daily NAV history"))
    if card.get("riskSourceUrl"):
        sources.append(source_link(card["riskSourceUrl"], "metrics"))
    if sources:
        foot.append(f"Sources: {' · '.join(sources)}")
    foot.append("Since-inception CAGR is NAV-only and excludes distributions.")

    return (
        '<section class="card returns-section" style="padding:24px;margin-top:24px">'
        "<h2>Returns &amp; peer comparison</h2>"
        '<div class="table-wrap" style="margin-top:10px">'
        "<table><thead><tr><th>Period</th><th>Fund CAGR</th><th>Peer median CAGR</th>"
        "<th>Difference</th><th>Peer sample</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
        f'<p class="muted text-sm" style="margin-top:10px">{" · ".join(foot)}</p>'
        "</section>"
    )


def costs_risks_section(card: dict) -> str:
    ter = card.get("expenseRatio")
    periods = card.get("riskMetrics") or {}
    if ter is None and not periods:
        return (
            '<section class="card" style="padding:24px;margin-top:24px">'
            "<h2>Costs &amp; risk</h2>"
            '<p class="muted">Not available — no sourced TER or risk metrics for this scheme.</p>'
            "</section>"
        )

    parts = [
        '<section class="card costs-risks-section" style="padding:24px;margin-top:24px">',
        "<h2>Costs &amp; risk</h2>",
    ]
    if ter is None:
        parts.append('<p class="muted">Expense ratio: Pending source</p>')
    else:
        as_of = card.get("expenseRatioAsOf") or "date unavailable"
        source = source_link(
            card.get("expenseRatioSourceUrl"),
            card.get("expenseRatioSource") or "Public fund analytics feed",
        )
        parts.append(
            '<div class="detail-row">'
            '<span class="detail-label">Expense ratio (TER)</span>'
            f'<span class="detail-value">{float(ter):.2f}% · {esc(as_of)}</span>'
            "</div>"
            f'<p class="muted text-sm">TER source: {source}</p>'
        )

    if periods:
        header = (
            "<h3 style=\"margin-top:20px\">Risk metrics</h3>"
            '<div class="table-wrap" style="margin-top:10px">'
            "<table><thead><tr><th>Period</th><th>Trailing CAGR</th><th>Volatility</th>"
            "<th>Beta</th><th>Alpha</th><th>Sharpe</th><th>Sortino</th>"
            "<th>Max drawdown</th></tr></thead><tbody>"
        )
        rows = []
        for period in ("1Y", "3Y", "5Y", "10Y"):
            values = periods.get(period)
            if not isinstance(values, dict) or not values:
                continue
            rows.append(
                "<tr>"
                f"<td>{esc(period)}</td>"
                f"<td>{_risk_value(values, 'trailingCagr', '%')}</td>"
                f"<td>{_risk_value(values, 'volatility', '%')}</td>"
                f"<td>{_risk_value(values, 'beta')}</td>"
                f"<td>{_risk_value(values, 'alpha')}</td>"
                f"<td>{_risk_value(values, 'sharpeRatio')}</td>"
                f"<td>{_risk_value(values, 'sortinoRatio')}</td>"
                f"<td>{_risk_value(values, 'maxDrawdown', '%')}</td>"
                "</tr>"
            )
        as_of = card.get("riskAsOf")
        benchmark = card.get("riskBenchmark")
        foot = []
        if as_of:
            foot.append(f"As of {esc(as_of)}")
        if benchmark:
            foot.append(f"Benchmark {esc(benchmark)}")
        source = source_link(
            card.get("riskSourceUrl"),
            card.get("riskSource") or "Public fund analytics feed",
        )
        foot.append(f"Source: {source}")
        parts.extend(
            [
                header,
                "".join(rows),
                "</tbody></table></div>",
                f'<p class="muted text-sm" style="margin-top:10px">{" · ".join(foot)}</p>',
            ]
        )

    parts.append("</section>")
    return "".join(parts)


def fund_page_html(card: dict, *, base_url: str = "", generated_at: str = "") -> str:
    """Render a single self-contained fund card page."""

    code = card["schemeCode"]
    name = card["schemeName"]
    group = card["group"]
    canonical = asset_url(base_url, f"funds/{code}.html")
    group_href = asset_url("", GROUP_PAGES[group])
    priority = '<span class="pill">Priority fund</span>' if card["priority"] else ""
    open_label = "Open-ended" if card["isOpenEnded"] else "Close-ended / interval"
    aum_note = (
        f"Quarter: {esc(card['aumQuarter'])} · Source: {esc(card['aumSource'])}"
        if card["aumQuarter"]
        else "No sourced AAUM row for this scheme yet."
    )
    holdings_rows = card.get("topHoldings") or []
    if holdings_rows:
        holdings_count = card.get("holdingsCount") or len(holdings_rows)
        holdings_total = card.get("holdingsTotal")
        holdings_scope = (
            f"Top {holdings_count} of {holdings_total}"
            if holdings_total
            else f"Top {holdings_count}"
        )
        holdings_as_of = card.get("holdingsAsOf") or "date unavailable"
        holdings_detail = esc(f"{holdings_scope} · {holdings_as_of}")
    else:
        holdings_detail = '<span class="muted">Pending source</span>'
    details = "".join(
        [
            _detail("AMFI scheme code", esc(code)),
            _detail("Fund house", esc(card["fundHouse"])),
            _detail("AMFI category", esc(card["schemeCategory"])),
            _detail("Scheme type", esc(card["schemeType"])),
            _detail("ISIN (growth)", esc(card["isinGrowth"] or "—")),
            _detail("ISIN (IDCW)", esc(card["isinDivReinvestment"] or "—")),
            _detail("AAUM", esc(aum_text(card))),
            _detail("AAUM reporting", aum_note),
            _detail("Expense ratio", expense_ratio_detail(card)),
            _detail("Portfolio holdings", holdings_detail),
            _detail("Returns (CAGR)", returns_detail(card)),
            _detail("Peer comparison", peer_detail(card)),
            _detail("Risk metrics", risk_detail(card)),
        ]
    )
    stats = "".join(
        [
            _stat("Latest NAV", esc(card["latestNav"] or "—"), esc(card["latestNavDate"] or "")),
            _stat("Avg AUM (quarter)", esc(aum_text(card)), "AMFI AAUM"),
            _stat("1-month NAV change", esc(pct(card["navChange1m"])), "NAV-derived"),
            _stat("Structure", esc(open_label), esc(group)),
        ]
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(name)} — Fund card — MF Data API</title>
  <meta name="description" content="Fund card for {esc(name)} ({esc(card['fundHouse'])}): latest NAV, AMFI quarterly AAUM, top holdings, TER, CAGR, peer medians and scheme metadata.">
  <meta name="theme-color" content="#060b16">
  <link rel="canonical" href="{esc(canonical)}">
  <link rel="icon" href="../assets/favicon.svg" type="image/svg+xml">
  <link rel="stylesheet" href="../assets/style.css">
  <style>
    .detail-row {{ display:flex; gap:16px; justify-content:space-between; padding:11px 0; border-bottom:1px solid rgba(255,255,255,.08); }}
    .detail-row:last-child {{ border-bottom:0; }}
    .detail-label {{ color:#9aa7bd; font-size:.875rem; }}
    .detail-value {{ text-align:right; font-weight:600; max-width:65%; }}
  </style>
</head>
<body>
  <a class="skip-link" href="#main">Skip to content</a>
  <header class="site-header">
    <div class="container header-inner">
      <a class="brand" href="../index.html" aria-label="MF Data API — Mutual Funds Data by PeaBox Labs home">
        <span class="brand-mark" aria-hidden="true">↗</span>
        <span>MF Data API<small>Mutual Funds Data by PeaBox Labs</small></span>
      </a>
      <nav class="nav-links" id="site-nav" aria-label="Main navigation">
        <a href="../index.html#features">Features</a>
        <a href="../holdings.html">Fund cards</a>
        <div class="dropdown">
          <a href="../holdings.html">Browse ▾</a>
          <div class="dropdown-content">
            <a href="../holdings-equity.html">Equity fund cards</a>
            <a href="../holdings-debt.html">Debt fund cards</a>
            <a href="../holdings-hybrid.html">Hybrid fund cards</a>
            <a href="../holdings-commodities.html">Commodities fund cards</a>
            <div class="dropdown-divider"></div>
            <a href="../schemes.html">All schemes</a>
            <a href="../categories.html">Categories</a>
            <a href="../fund-houses.html">Fund houses</a>
          </div>
        </div>
        <a href="../docs.html">Docs</a>
        <a href="../explorer.html">Explorer</a>
        <a href="../analytics.html">Analytics</a>
        <a href="../status.html">Status</a>
        <a href="../data-sources.html">Sources</a>
      </nav>
      <div class="nav-actions">
        <div class="nav-search" role="search">
          <label class="sr-only" for="nav-fund-search">Search fund cards</label>
          <input id="nav-fund-search" type="search" placeholder="Search fund cards…" autocomplete="off" aria-label="Search fund cards">
          <div id="nav-search-results" class="nav-search-results" role="listbox" aria-live="polite"></div>
        </div>
        <a class="btn btn-primary btn-sm" href="../holdings.html">Fund cards</a>
        <button class="nav-toggle" type="button" aria-label="Toggle navigation" aria-expanded="false" aria-controls="site-nav">☰</button>
      </div>
    </div>
  </header>

  <main id="main">
    <section class="docs-hero">
      <div class="container">
        <span class="eyebrow">{esc(group)} funds {priority}</span>
        <h1>{esc(name)}</h1>
        <p>{esc(card['fundHouse'])} · AMFI scheme code {esc(code)}</p>
      </div>
    </section>

    <div class="container" style="padding:30px 0 80px;max-width:1080px">
      <div class="stats-grid" style="margin-bottom:24px">{stats}</div>

      <section class="card" style="padding:24px">
        <h2>Essential details</h2>
        {details}
      </section>

      {holdings_section(card)}

      {returns_section(card)}

      {costs_risks_section(card)}

      <div class="note" style="margin-top:24px;max-width:900px">
        <strong>About this card.</strong> {esc(NOTES['aum'])} {esc(NOTES['nav'])}
        Sourced values are not estimated: {esc(NOTES['expenseRatio'])}
        {esc(NOTES['holdings'])} {esc(NOTES['returns'])} {esc(NOTES['peer'])}
        {esc(NOTES['risk'])}
        <strong>Disclaimer.</strong> {esc(NOTES['disclaimer'])}
        {f' Generated: {esc(generated_at)}.' if generated_at else ''}
      </div>

      <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:20px">
        <a class="btn btn-primary" href="../explorer.html">Open API explorer</a>
        <a class="btn btn-ghost" href="../api/v1/mf/{code}.json">NAV history JSON</a>
        <a class="btn btn-ghost" href="{esc(group_href)}">All {esc(group)} funds</a>
      </div>
    </div>
  </main>

  <footer class="site-footer">
    <div class="container footer-bottom">
      <span>© <span data-year>2026</span> MF Data API. Built by <a href="https://peabox.in" rel="noopener">PeaBox Labs</a>. Data sourced from AMFI India.</span>
      <span><a href="../privacy.html">Privacy</a> · <a href="../terms.html">Terms</a> · Not affiliated with AMFI or any AMC. Data is refreshed monthly on a best-efforts basis. No guarantee of accuracy, completeness or timeliness. For research purposes only; may not reflect the latest data.</span>
    </div>
  </footer>

  <script src="../assets/config.js"></script>
  <script src="../assets/app.js"></script>
</body>
</html>
"""


def _write_json(path: Path, payload, *, compact: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if compact:
        text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    else:
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    path.write_text(text + "\n", encoding="utf-8")


def generate(
    db_path: Path,
    *,
    out_dir: Path,
    api_dir: Path,
    base_url: str = "",
    log_fn=None,
) -> dict:
    """Write per-fund HTML pages and the public holdings JSON payload."""

    emit = log_fn or (lambda message: None)
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cards = iter_fund_cards(conn)
    finally:
        conn.close()

    generated_at = datetime.now(UTC).replace(microsecond=0).isoformat()
    out_dir.mkdir(parents=True, exist_ok=True)
    for stale in out_dir.glob("*.html"):
        stale.unlink()

    for index, card in enumerate(cards, start=1):
        page = page_path(out_dir, card["schemeCode"])
        page.write_text(
            fund_page_html(card, base_url=base_url, generated_at=generated_at),
            encoding="utf-8",
        )
        if index % 2000 == 0:
            emit(f"  generated {index:,} fund pages...")

    payload = holdings_payload(cards)
    payload["generatedAt"] = generated_at
    _write_json(api_dir / "holdings" / "funds.json", payload)
    _write_json(
        api_dir / "holdings" / "search.json",
        {
            "generatedAt": generated_at,
            "funds": [
                {
                    "code": card["schemeCode"],
                    "name": card["schemeName"],
                    "house": card["fundHouse"],
                    "group": card["group"],
                    "pageUrl": card["pageUrl"],
                    "priority": card["priority"],
                }
                for card in cards
            ],
        },
    )
    _write_json(
        api_dir / "holdings" / "summary.json",
        {
            "generatedAt": generated_at,
            "notes": NOTES,
            "priorityRule": payload["priorityRule"],
            "summary": group_summary(cards),
        },
        compact=False,
    )

    emit(f"Generated {len(cards):,} fund pages in {out_dir}")
    return {
        "funds": len(cards),
        "pages": len(cards),
        "groups": {row["group"]: row["schemes"] for row in payload["summary"]},
        "generated_at": generated_at,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db-path", default=None, help="SQLite database (default: settings)")
    parser.add_argument("--out", type=Path, default=Path("public/funds"), help="HTML output dir")
    parser.add_argument(
        "--api-dir", type=Path, default=Path("public/api/v1"), help="Static API output dir"
    )
    parser.add_argument("--base-url", default="https://mfdata.peabox.in", help="Canonical URL")
    args = parser.parse_args()

    db_path = Path(args.db_path) if args.db_path else load_settings().db_path
    if not db_path.exists():
        raise SystemExit(f"Database not found: {db_path}")
    summary = generate(db_path, out_dir=args.out, api_dir=args.api_dir, base_url=args.base_url)
    print(
        f"Fund pages generated: {summary['funds']:,} "
        f"({summary['groups']})"
    )


if __name__ == "__main__":
    main()
