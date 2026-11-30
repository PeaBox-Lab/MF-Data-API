from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.build_sitemap import SITEMAP_NS, page_url, write_sitemap


def _tag(name: str) -> str:
    return f"{{{SITEMAP_NS}}}{name}"


def _child_urls(path: Path) -> list[str]:
    root = ET.parse(path).getroot()
    assert root.tag == _tag("urlset")
    return [node.findtext(_tag("loc")) or "" for node in root.findall(_tag("url"))]


def test_generated_sitemap_follows_search_engine_protocol(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    for name in ("index.html", "docs.html", "analytics.html", "404.html"):
        (web / name).write_text("<!doctype html><title>test</title>", encoding="utf-8")

    out = tmp_path / "sitemap.xml"
    entries = write_sitemap(web, out, base_url="https://example.com", fallback_date="2026-11-27")

    assert [entry["loc"] for entry in entries] == [
        "https://example.com/analytics.html",
        "https://example.com/docs.html",
        "https://example.com/",
    ]
    assert not out.read_bytes().startswith(b"\xef\xbb\xbf")

    root = ET.fromstring(out.read_bytes())
    assert root.tag == _tag("sitemapindex")
    children = root.findall(_tag("sitemap"))
    assert len(children) == 1
    assert children[0].findtext(_tag("loc")) == "https://example.com/sitemap-1.xml"
    assert children[0].findtext(_tag("lastmod")) == "2026-11-27"

    child = out.parent / "sitemap-1.xml"
    assert not child.read_bytes().startswith(b"\xef\xbb\xbf")
    urls = ET.parse(child).getroot().findall(_tag("url"))
    assert len(urls) == 3

    first = urls[0]
    assert first.findtext(_tag("loc")) == "https://example.com/analytics.html"
    assert first.findtext(_tag("lastmod")) == "2026-11-27"
    assert first.findtext(_tag("changefreq")) == "weekly"
    assert first.findtext(_tag("priority")) == "0.9"

    assert all(url.findtext(_tag("loc")) != "https://example.com/404.html" for url in urls)


def test_canonical_root_url():
    assert page_url("https://example.com/", "index.html") == "https://example.com/"
    assert page_url("https://example.com", "docs.html") == "https://example.com/docs.html"
    assert page_url("https://example.com", "funds/125497.html") == (
        "https://example.com/funds/125497.html"
    )


def test_sitemap_includes_generated_fund_pages(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<!doctype html><title>test</title>", encoding="utf-8")

    out = tmp_path / "public"
    funds = out / "funds"
    funds.mkdir(parents=True)
    (funds / "125497.html").write_text("<!doctype html><title>fund</title>", encoding="utf-8")

    entries = write_sitemap(
        web,
        out / "sitemap.xml",
        base_url="https://example.com",
        fallback_date="2026-11-29",
        extra_dirs=[funds],
    )
    fund_entry = next(entry for entry in entries if entry["loc"].endswith("/funds/125497.html"))
    assert fund_entry["lastmod"] == "2026-11-29"
    assert fund_entry["changefreq"] == "weekly"
    assert fund_entry["priority"] == "0.6"
    assert "https://example.com/funds/125497.html" in _child_urls(out / "sitemap-1.xml")


def test_sitemap_index_splits_large_url_sets(tmp_path):
    web = tmp_path / "web"
    web.mkdir()
    for number in range(12):
        (web / f"page-{number:02d}.html").write_text(
            "<!doctype html><title>test</title>", encoding="utf-8"
        )

    out = tmp_path / "public"
    out.mkdir()
    (out / "sitemap-4.xml").write_text("stale", encoding="utf-8")

    entries = write_sitemap(
        web,
        out / "sitemap.xml",
        base_url="https://example.com",
        fallback_date="2026-11-30",
        max_urls=5,
    )
    assert len(entries) == 12

    root = ET.fromstring((out / "sitemap.xml").read_bytes())
    assert root.tag == _tag("sitemapindex")
    locs = [node.findtext(_tag("loc")) for node in root.findall(_tag("sitemap"))]
    assert locs == [
        "https://example.com/sitemap-1.xml",
        "https://example.com/sitemap-2.xml",
        "https://example.com/sitemap-3.xml",
    ]

    counts = []
    child_urls = []
    for number in range(1, 4):
        urls = _child_urls(out / f"sitemap-{number}.xml")
        assert 0 < len(urls) <= 5
        counts.append(len(urls))
        child_urls.extend(urls)
    assert sum(counts) == 12
    assert child_urls == [entry["loc"] for entry in entries]
    assert not (out / "sitemap-4.xml").exists()
