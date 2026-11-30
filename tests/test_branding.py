from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_source_pages_carry_peabox_branding():
    pages = sorted((ROOT / "web").glob("*.html"))
    assert pages
    for page in pages:
        markup = page.read_text(encoding="utf-8")
        assert "Mutual Funds Data by PeaBox Labs" in markup, page
        assert '<a href="https://peabox.in" rel="noopener">PeaBox Labs</a>' in markup, page
