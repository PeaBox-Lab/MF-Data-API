from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_source_pages_expose_fund_cards_in_nav_and_search():
    pages = sorted((ROOT / "web").glob("*.html"))
    assert pages
    for page in pages:
        markup = page.read_text(encoding="utf-8")
        assert 'href="holdings.html">Fund cards</a>' in markup, page
        assert 'href="holdings-equity.html">Equity fund cards</a>' in markup, page
        assert 'href="holdings-commodities.html">Commodities fund cards</a>' in markup, page
        assert 'id="nav-fund-search"' in markup, page


def test_home_search_links_to_generated_fund_card():
    markup = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="selected-card-link"' in markup
    script = (ROOT / "web" / "assets" / "app.js").read_text(encoding="utf-8")
    assert "funds/${item.schemeCode}.html" in script
    assert 'apiUrl("/holdings/search.json")' in script


def test_holdings_cards_render_top_holdings():
    script = (ROOT / "web" / "assets" / "holdings.js").read_text(encoding="utf-8")
    assert "fund.topHoldings" in script
    assert "weightPercent" in script
    assert "fund.expenseRatio" in script
    assert "fund.riskMetrics" in script
    assert "fund.peerGroup" in script
    overview = (ROOT / "web" / "holdings.html").read_text(encoding="utf-8")
    assert "public fund-data feeds" in overview
    assert "up to 20 top holdings" in overview
    assert "category peer medians" in overview
    assert "best-efforts" in overview


def test_site_has_general_disclaimer_and_no_vendor_brand():
    for page in sorted((ROOT / "web").glob("*.html")):
        markup = page.read_text(encoding="utf-8")
        assert "charlie" not in markup.casefold(), page
        assert "best-efforts" in markup, page
        assert "research purposes only" in markup, page
        assert "may not reflect the latest data" in markup, page
