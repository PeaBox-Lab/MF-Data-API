"""Fund grouping and fund-card KPI construction for the public holdings pages.

Only fields with a real source are populated.  AUM comes from AMFI's scheme-wise
AAUM RSS feeds; NAV changes come from observed NAV history.  Portfolio holdings
are a compact top-N snapshot of public AMC disclosures.  TER, returns, peer
medians and risk metrics come from public fund-data feeds.  Missing values stay
explicitly unavailable instead of being estimated.  Vendor names and source
URLs are kept internal and are never exposed on the public site.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from .dates import to_api_date

EQUITY = "Equity"
DEBT = "Debt"
HYBRID = "Hybrid"
COMMODITIES = "Commodities"
GROUPS = (EQUITY, DEBT, HYBRID, COMMODITIES)

PRIORITY_AUM_LACS = 100_000  # > INR 1,000 crore

PUBLIC_ANALYTICS_SOURCE = "Public fund analytics feed"
PUBLIC_HOLDINGS_SOURCE = "Public AMC portfolio disclosures"
INTERNAL_SOURCE_MARKERS = ("charlie", "charliealpha.in")


def public_source(value, fallback: str) -> str:
    """Return a site-safe source label, hiding internal vendor branding."""

    text = str(value or "").strip()
    lowered = text.casefold()
    if not text or any(marker in lowered for marker in INTERNAL_SOURCE_MARKERS):
        return fallback
    return text


def public_source_url(value) -> str | None:
    """Return a source URL only when it does not point at an internal vendor."""

    text = str(value or "").strip()
    lowered = text.casefold()
    if not text or any(marker in lowered for marker in INTERNAL_SOURCE_MARKERS):
        return None
    return text


NOTES = {
    "aum": (
        "Average AUM (AAUM) for the reporting quarter, as published by AMFI in "
        "INR lakh; card values are also shown in INR crore."
    ),
    "nav": "NAV changes are calculated from stored AMFI NAV history.",
    "expenseRatio": (
        "Latest TER comes from a public fund-data feed and is shown with the "
        "source date. It is not published in the AMFI NAV/AAUM feeds."
    ),
    "holdings": (
        "Top holdings come from the latest AMC monthly/fortnightly portfolio "
        "disclosure available in the public data feed. Cash rows and non-positive "
        "weights are excluded; weights are percent of NAV at the disclosure date, "
        "not live positions."
    ),
    "risk": (
        "Period-wise risk metrics (CAGR, AMFI volatility, beta, alpha, Sharpe, Sortino "
        "and max drawdown) come from a public fund analytics feed and are not estimated here."
    ),
    "returns": (
        "1Y/3Y/5Y/10Y trailing CAGR comes from a public fund analytics feed. "
        "Since-inception CAGR is calculated from the first and last values of a public "
        "daily NAV history; it is a NAV CAGR and excludes distributions."
    ),
    "peer": (
        "Peer figures are category-median trailing CAGR values from the same metrics feed, "
        "with the source's peer count and period sample counts. They are medians, not a rank."
    ),
    "disclaimer": (
        "Data is refreshed monthly on a best-efforts basis. No guarantee of accuracy, "
        "completeness or timeliness is given. For research purposes only; values may "
        "not reflect the latest data."
    ),
}


def classify_fund(scheme_name: str, scheme_category: str, scheme_type: str = "") -> str:
    """Place every AMFI scheme into one of the four holdings sections.

    The rules are deliberately deterministic and are ordered by specificity:
    commodities first, then debt, then hybrid, with equity as the final bucket
    for the remaining equity/index/ETF/FoF/growth categories.
    """

    name = (scheme_name or "").casefold()
    category = (scheme_category or "").casefold()
    ftype = (scheme_type or "").casefold()
    text = f"{category} {name}"

    # Commodities: gold/silver ETFs and commodity-linked names.
    if any(word in text for word in ("gold", "silver", "commodity", "precious metal")):
        return COMMODITIES

    # Debt: AMFI's debt/income categories plus explicit debt index and ETF types.
    debt_markers = (
        "debt scheme",
        "income",
        "gilt",
        "liquid fund",
        "overnight fund",
        "money market",
        "bond fund",
        "duration fund",
        "duration scheme",
        "fixed term",
        "other debt scheme",
        "index funds - debt",
        "debt etf",
        "income/debt oriented",
    )
    if any(marker in category for marker in debt_markers) or ftype.startswith(("income", "debt")):
        return DEBT

    # Hybrid: multi-asset, balanced, arbitrage and solution-oriented categories.
    hybrid_markers = (
        "hybrid",
        "balanced",
        "arbitrage",
        "asset allocation",
        "equity savings",
        "life cycle",
        "retirement",
        "children",
        "solution oriented",
        "fof domestic",
        "fund of funds scheme (domestic)",
        "index funds - hybrid",
        "hybrid etf",
    )
    if any(marker in category for marker in hybrid_markers):
        return HYBRID

    # Equity: equity categories, ELSS, equity/index ETFs and overseas FoFs.
    equity_markers = (
        "equity scheme",
        "equity schemes",
        "equity",
        "elss",
        "growth",
        "index funds - equity",
        "other scheme - index funds",
        "other etf",
        "equity etf",
        "etfs investing overseas",
        "fof overseas",
        "investing overseas",
    )
    if any(marker in category for marker in equity_markers) or "elss" in name:
        return EQUITY

    # Every remaining scheme still belongs in one of the four sections; equity
    # is the safe default for AMFI's residual index/ETF/growth categories.
    return EQUITY


def is_open_ended(scheme_type: str) -> bool:
    return "open ended" in (scheme_type or "").casefold()


def _get(row: Mapping, key: str, default=None):
    try:
        return row[key]
    except (KeyError, IndexError):
        return default


def _number(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return round(number, 4)


def _fmt_pct(value) -> float | None:
    return _number(value)


def build_fund_card(row: Mapping) -> dict:
    """Build one public fund card from a joined schemes/AAUM/KPI row."""

    code = int(_get(row, "scheme_code"))
    name = _get(row, "scheme_name") or ""
    category = _get(row, "scheme_category") or ""
    ftype = _get(row, "scheme_type") or ""
    aum_lacs = _get(row, "aum_lacs")
    latest_nav = _get(row, "latest_nav")
    latest_date = _get(row, "latest_date")
    open_ended = is_open_ended(ftype)

    top_holdings: list[dict] = []
    raw_holdings = _get(row, "holdings_json")
    if raw_holdings:
        try:
            parsed_holdings = json.loads(raw_holdings)
            if isinstance(parsed_holdings, list):
                top_holdings = parsed_holdings
        except (json.JSONDecodeError, TypeError):
            top_holdings = []
    allocation: dict = {}
    raw_allocation = _get(row, "allocation_json")
    if raw_allocation:
        try:
            parsed_allocation = json.loads(raw_allocation)
            if isinstance(parsed_allocation, dict):
                allocation = parsed_allocation
        except (json.JSONDecodeError, TypeError):
            allocation = {}
    holdings_total = _get(row, "holdings_total")
    holdings_count = _get(row, "holdings_count")
    try:
        holdings_total = int(holdings_total) if holdings_total is not None else None
    except (TypeError, ValueError):
        holdings_total = None
    try:
        holdings_count = int(holdings_count) if holdings_count is not None else None
    except (TypeError, ValueError):
        holdings_count = None

    details: dict = {}
    raw_details = _get(row, "details_json")
    if raw_details:
        try:
            parsed_details = json.loads(raw_details)
            if isinstance(parsed_details, dict):
                details = parsed_details
        except (json.JSONDecodeError, TypeError):
            details = {}
    source_periods = details.get("periods")
    risk_metrics = source_periods if isinstance(source_periods, dict) else {}

    ter = _number(_get(row, "ter"))
    if ter is None:
        ter = _number(details.get("ter"))
    ter_date = _get(row, "ter_date") or details.get("terDate") or None
    details_source = public_source(
        _get(row, "details_source") or details.get("source"),
        PUBLIC_ANALYTICS_SOURCE,
    )
    details_source_url = public_source_url(_get(row, "details_source_url"))
    peer_group = details.get("peer")
    if not isinstance(peer_group, dict):
        peer_group = {}
    peer_source_periods = peer_group.get("periods")
    peer_periods = peer_source_periods if isinstance(peer_source_periods, dict) else {}
    peer_group = {
        **peer_group,
        "periods": peer_periods,
        "source": public_source(peer_group.get("source"), PUBLIC_ANALYTICS_SOURCE),
        "sourceUrl": public_source_url(peer_group.get("sourceUrl")),
    }
    since_inception = details.get("sinceInception")
    if not isinstance(since_inception, dict):
        since_inception = {}

    card = {
        "schemeCode": code,
        "schemeName": name,
        "fundHouse": _get(row, "fund_house") or "",
        "schemeType": ftype,
        "schemeCategory": category,
        "isinGrowth": _get(row, "isin_growth") or None,
        "isinDivReinvestment": _get(row, "isin_div_reinvestment") or None,
        "group": classify_fund(name, category, ftype),
        "isOpenEnded": open_ended,
        "priority": open_ended and aum_lacs is not None and aum_lacs > PRIORITY_AUM_LACS,
        "latestNav": f"{float(latest_nav):.5f}" if latest_nav is not None else None,
        "latestNavDate": to_api_date(latest_date) if latest_date else None,
        "navChange1d": _fmt_pct(_get(row, "nav_change_1d")),
        "navChange1w": _fmt_pct(_get(row, "nav_change_1w")),
        "navChange1m": _fmt_pct(_get(row, "nav_change_1m")),
        "avgAumLacs": round(float(aum_lacs), 2) if aum_lacs is not None else None,
        "avgAumCrore": round(float(aum_lacs) / 100, 2) if aum_lacs is not None else None,
        "aumQuarter": _get(row, "quarter") or None,
        "aumSource": _get(row, "source") or None,
        "expenseRatio": ter,
        "expenseRatioStatus": "Available" if ter is not None else "Pending source",
        "expenseRatioAsOf": ter_date,
        "expenseRatioSource": details_source,
        "expenseRatioSourceUrl": public_source_url(details.get("terUrl")),
        "holdingsStatus": "Available" if top_holdings else "Pending source",
        "topHoldings": top_holdings,
        "holdingsAsOf": _get(row, "holdings_as_of") or None,
        "holdingsTotal": holdings_total,
        "holdingsCount": holdings_count,
        "assetAllocation": allocation,
        "holdingsSource": public_source(
            _get(row, "holdings_source"), PUBLIC_HOLDINGS_SOURCE
        ),
        "holdingsSourceUrl": public_source_url(_get(row, "holdings_source_url")),
        "holdingsUpdatedAt": _get(row, "holdings_updated_at") or None,
        "sinceInceptionCagr": _number(since_inception.get("cagr")),
        "sinceInceptionStartDate": since_inception.get("startDate") or None,
        "sinceInceptionEndDate": since_inception.get("endDate") or None,
        "sinceInceptionYears": _number(since_inception.get("years")),
        "sinceInceptionSourceUrl": public_source_url(since_inception.get("sourceUrl")),
        "sinceInceptionMethod": since_inception.get("method") or None,
        "returnsStatus": (
            "Available"
            if since_inception.get("cagr") is not None
            or any(
                isinstance(values, dict) and "trailingCagr" in values
                for values in risk_metrics.values()
            )
            else "Not available"
        ),
        "peerGroup": peer_group,
        "peerStatus": "Available" if peer_periods else "Not available",
        "riskStatus": "Available" if risk_metrics else "Not available",
        "riskMetrics": risk_metrics,
        "riskAsOf": details.get("dataAsOf") or None,
        "riskBenchmark": details.get("benchmark") or None,
        "allTimeMaxDrawdown": _number(details.get("allTimeMaxDrawdown")),
        "riskSource": details_source,
        "riskSourceUrl": details_source_url or public_source_url(details.get("metricsUrl")),
        "detailsUpdatedAt": _get(row, "details_updated_at") or None,
        "pageUrl": f"funds/{code}.html",
    }
    return card


def _table_names(conn) -> set[str]:
    return {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def iter_fund_cards(conn) -> list[dict]:
    """Return one card per scheme, joining AAUM and NAV-derived KPI values."""

    tables = _table_names(conn)
    selects = [
        "s.scheme_code",
        "s.scheme_name",
        "s.fund_house",
        "s.scheme_type",
        "s.scheme_category",
        "s.isin_growth",
        "s.isin_div_reinvestment",
        "s.latest_date",
        "s.latest_nav",
    ]
    joins = []
    if "scheme_aum" in tables:
        selects.extend(["a.aum_lacs", "a.quarter", "a.source"])
        joins.append("LEFT JOIN scheme_aum a ON a.scheme_code = s.scheme_code")
    else:
        selects.extend(["NULL AS aum_lacs", "NULL AS quarter", "NULL AS source"])
    if "scheme_kpis" in tables:
        selects.extend(
            ["k.nav_change_1d", "k.nav_change_1w", "k.nav_change_1m"]
        )
        joins.append("LEFT JOIN scheme_kpis k ON k.scheme_code = s.scheme_code")
    else:
        selects.extend(
            ["NULL AS nav_change_1d", "NULL AS nav_change_1w", "NULL AS nav_change_1m"]
        )
    if "scheme_holdings" in tables:
        selects.extend(
            [
                "h.as_of AS holdings_as_of",
                "h.total_holdings AS holdings_total",
                "h.holding_count AS holdings_count",
                "h.holdings_json",
                "h.allocation_json",
                "h.source AS holdings_source",
                "h.source_url AS holdings_source_url",
                "h.updated_at AS holdings_updated_at",
            ]
        )
        joins.append("LEFT JOIN scheme_holdings h ON h.scheme_code = s.scheme_code")
    else:
        selects.extend(
            [
                "NULL AS holdings_as_of",
                "NULL AS holdings_total",
                "NULL AS holdings_count",
                "NULL AS holdings_json",
                "NULL AS allocation_json",
                "NULL AS holdings_source",
                "NULL AS holdings_source_url",
                "NULL AS holdings_updated_at",
            ]
        )
    if "scheme_details" in tables:
        selects.extend(
            [
                "d.ter AS ter",
                "d.ter_date AS ter_date",
                "d.details_json AS details_json",
                "d.source AS details_source",
                "d.source_url AS details_source_url",
                "d.updated_at AS details_updated_at",
            ]
        )
        joins.append("LEFT JOIN scheme_details d ON d.scheme_code = s.scheme_code")
    else:
        selects.extend(
            [
                "NULL AS ter",
                "NULL AS ter_date",
                "NULL AS details_json",
                "NULL AS details_source",
                "NULL AS details_source_url",
                "NULL AS details_updated_at",
            ]
        )

    sql = (
        "SELECT " + ", ".join(selects) + " FROM schemes s "
        + " ".join(joins)
        + " ORDER BY s.scheme_code"
    )
    return [build_fund_card(row) for row in conn.execute(sql)]


def group_summary(cards: Iterable[dict]) -> list[dict]:
    """Aggregate card counts and real AUM totals for the overview page."""

    cards = list(cards)
    summary = []
    for group in GROUPS:
        subset = [card for card in cards if card["group"] == group]
        with_aum = [card for card in subset if card["avgAumCrore"] is not None]
        with_holdings = [card for card in subset if card["topHoldings"]]
        with_ter = [card for card in subset if card["expenseRatio"] is not None]
        with_returns = [card for card in subset if card["returnsStatus"] == "Available"]
        with_peer = [card for card in subset if card["peerStatus"] == "Available"]
        with_risk = [card for card in subset if card["riskMetrics"]]
        summary.append(
            {
                "group": group,
                "schemes": len(subset),
                "openEnded": sum(1 for card in subset if card["isOpenEnded"]),
                "priority": sum(1 for card in subset if card["priority"]),
                "withAum": len(with_aum),
                "withHoldings": len(with_holdings),
                "withExpenseRatio": len(with_ter),
                "withReturns": len(with_returns),
                "withPeerComparison": len(with_peer),
                "withRiskMetrics": len(with_risk),
                "totalAumCrore": round(sum(card["avgAumCrore"] for card in with_aum), 2),
            }
        )
    return summary


def holdings_payload(cards: list[dict]) -> dict:
    """Public static JSON payload consumed by the holdings pages."""

    return {
        "generatedAt": datetime.now(UTC).replace(microsecond=0).isoformat(),
        "source": {
            "aum": "AMFI scheme-wise Average AUM (AAUM) RSS feeds",
            "nav": "AMFI NAV history",
            "holdings": PUBLIC_HOLDINGS_SOURCE,
            "expenseRatio": f"{PUBLIC_ANALYTICS_SOURCE} — TER feed",
            "returns": f"{PUBLIC_ANALYTICS_SOURCE} — metrics and daily NAV history",
            "peer": f"{PUBLIC_ANALYTICS_SOURCE} — category-median metrics",
            "risk": f"{PUBLIC_ANALYTICS_SOURCE} — metrics feed",
        },
        "notes": NOTES,
        "priorityRule": (
            "Priority schemes are open-ended and have quarterly AAUM above "
            "INR 1,000 crore (100,000 lakh)."
        ),
        "summary": group_summary(cards),
        "funds": cards,
    }


def asset_url(base_url: str = "", path: str = "") -> str:
    """Join an optional canonical base URL with a site-relative path."""

    base = (base_url or "").rstrip("/")
    relative = path.lstrip("/")
    return f"{base}/{relative}" if base else relative


def slug_for_file(name: str) -> str:
    """Return a safe, readable file stem for a generated HTML page."""

    stem = "".join(char if char.isalnum() else "-" for char in name).strip("-")
    return stem.casefold() or "fund"


def page_path(out_dir: Path | str, scheme_code: int) -> Path:
    return Path(out_dir) / f"{scheme_code}.html"
