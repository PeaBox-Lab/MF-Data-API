"""Generate one public static HTML fund card per scheme.

Usage:
    python scripts/generate_fund_pages.py \
        --out public/funds --api-dir public/api/v1 \
        --base-url https://mfdata.peabox.in

The generated pages and JSON are additive: existing NAV API exports are not
modified.  AUM comes only from the ingested AMFI AAUM table; expense ratio,
holdings and risk metrics are labelled as unavailable until sourced.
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
            _detail("Expense ratio", '<span class="muted">Pending source</span>'),
            _detail("Portfolio holdings", '<span class="muted">Pending source</span>'),
            _detail("Risk metrics", '<span class="muted">Not available</span>'),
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
  <meta name="description" content="Fund card for {esc(name)} ({esc(card['fundHouse'])}): latest NAV, AMFI quarterly average AUM and scheme metadata.">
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

      <div class="note" style="margin-top:24px;max-width:900px">
        <strong>About this card.</strong> {esc(NOTES['aum'])} {esc(NOTES['nav'])}
        Expense ratio, holdings and risk metrics are not estimated: {esc(NOTES['expenseRatio'])}
        {esc(NOTES['holdings'])} {esc(NOTES['risk'])}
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
      <span><a href="../privacy.html">Privacy</a> · <a href="../terms.html">Terms</a> · Not affiliated with AMFI or any AMC.</span>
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
