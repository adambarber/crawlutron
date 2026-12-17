"""The renderer: escaped markdown, stable heading ids, registry nav, and the floor-safe CSS."""

from __future__ import annotations

import pathlib

from scripts.site import model, render
from scripts.walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.site.site_fixtures import write_page

FORBIDDEN_CSS = (
    ":has(",
    "@container",
    "subgrid",
    "@layer",
    "dialog",
    "100dvh",
    "oklch(",
    "color-mix(",
    "gradient(",
    "box-shadow",
    "text-shadow",
    "prefers-color-scheme",
)


def _site_css() -> str:
    """The live stylesheet read through the sanctioned read door."""
    return read_file_text(REPO_ROOT / "site" / "assets" / "site.css")


def _declared_tokens(css: str, selector: str) -> dict[str, str]:
    """Every custom property declared in the first block starting with ``selector``."""
    start = css.index(selector)
    opening = css.index("{", start)
    block = css[opening + 1 : css.index("}", opening)]
    found: dict[str, str] = {}
    for declaration in block.split(";"):
        name, separator, value = declaration.partition(":")
        if separator and name.strip().startswith("--"):
            found[name.strip()] = value.strip()
    return found


def _channel(value: int) -> float:
    """One sRGB channel linearised for relative luminance."""
    scaled = value / 255
    return scaled / 12.92 if scaled <= 0.04045 else ((scaled + 0.055) / 1.055) ** 2.4


def _luminance(colour: str) -> float:
    """Relative luminance of a six-digit hex colour."""
    red, green, blue = bytes.fromhex(colour.lstrip("#"))
    return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)


def _contrast(first: str, second: str) -> float:
    """WCAG contrast ratio between two hex colours."""
    bright, dim = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (bright + 0.05) / (dim + 0.05)


def test_raw_html_is_escaped_while_fences_and_tables_render() -> None:
    """Raw HTML from a page becomes text; fenced code and tables render normally."""
    rendered = render.markdown_to_html(
        "# Title\n\n<script>alert(1)</script>\n\n<b>bold</b>\n\n"
        "```python\nprint(1)\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n"
    )
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in rendered
    assert "&lt;b&gt;bold&lt;/b&gt;" in rendered
    assert "<script" not in rendered and "<b>" not in rendered
    assert '<code class="language-python">print(1)\n</code>' in rendered
    assert "<table>" in rendered
    assert '<td data-label="a">1</td>' in rendered


def test_duplicate_headings_get_numbered_ids() -> None:
    """Repeated headings receive -1, -2 suffixes rather than colliding ids."""
    rendered = render.markdown_to_html("## Repeat\n\n## Repeat\n\n## Repeat\n")
    assert 'id="repeat"' in rendered
    assert 'id="repeat-1"' in rendered
    assert 'id="repeat-2"' in rendered


def test_navigation_follows_registry_order_and_groups(tmp_path: pathlib.Path) -> None:
    """The nav groups pages by quadrant and follows the registry's (quadrant, order) order."""
    write_page(tmp_path, "index.md", slug="index", order=0, title="Home")
    write_page(tmp_path, "second.md", slug="second", order=2, title="Second field note")
    write_page(tmp_path, "first.md", slug="first", order=1, title="First field note")
    write_page(tmp_path, "guide.md", slug="guide", quadrant="how-to", order=1, title="Field guide")
    registry = model.load_registry(tmp_path)
    html = render.render_page(registry, registry.by_slug["first"])
    nav = html[html.index("<nav") : html.index("</nav>")]
    assert nav.index("Field guide") < nav.index("First field note") < nav.index("Second field note")
    assert nav.index("How-to guides") < nav.index("Explanation")
    assert '<a href="first.html" aria-current="page">First field note</a>' in nav
    assert '<a href="guide.html">Field guide</a>' in nav
    assert '<a href="index.html">Home</a>' in nav


def test_url_for_is_relative_and_keeps_fragments() -> None:
    """Links are relative from the page's own output path, never rooted at a site base path."""
    assert render.url_for("index.html", "assets/site.css") == "assets/site.css"
    assert render.url_for("how-to/guide.html", "index.html") == "../index.html"
    assert render.url_for("how-to/guide.html", "assets/site.css") == "../assets/site.css"
    assert render.url_for("index.html", "other.html#part") == "other.html#part"
    assert render.BASE_PATH == "/crawlutron/"


def test_render_page_escapes_metadata_and_bootstraps_the_theme(tmp_path: pathlib.Path) -> None:
    """Template metadata is escaped, the stylesheet is relative, and the bootstrap precedes it."""
    write_page(
        tmp_path,
        "index.md",
        slug="index",
        order=0,
        title="A <Title> & Co",
        summary='Say "hi"',
    )
    registry = model.load_registry(tmp_path)
    html = render.render_page(registry, registry.by_slug["index"])
    assert "<title>A &lt;Title&gt; &amp; Co · crawlutron documentation</title>" in html
    assert 'name="description" content="Say &quot;hi&quot;"' in html
    assert 'href="assets/site.css"' in html
    assert '<meta name="color-scheme" content="dark">' in html
    assert html.index("<script>") < html.index('rel="stylesheet"')
    assert "crawlutron.theme" in html
    assert 'id="theme-toggle"' in html and 'aria-pressed="false"' in html


def test_stylesheet_respects_the_ios15_floor_and_brand_rules() -> None:
    """The stylesheet is non-trivial, avoids every feature above the 6S floor, and never fills a button."""
    css = _site_css()
    size = len(css.encode("utf-8"))
    assert 2048 < size <= 24 * 1024, size
    for token in FORBIDDEN_CSS:
        assert token not in css, token
    assert "&" not in css
    assert ":focus {" in css
    assert "outline: 2px solid var(--amber)" in css
    assert "font-variant-numeric: tabular-nums" in css
    assert "min-height: 44px" in css
    assert "background: transparent" in css
    assert "background: var(--patina)" not in css
    assert "background: var(--amber)" not in css


def test_both_theme_tables_meet_aa_contrast_and_keep_dark_default() -> None:
    """Dark tokens are the default table; the light table is a value override with AA pairs."""
    css = _site_css()
    dark = _declared_tokens(css, ":root {")
    light = _declared_tokens(css, ':root[data-theme="light"] {')
    assert dark["--field"] == "#1B1D1C"
    assert light["--field"] == "#F3EFE5"
    for table in (dark, light):
        for name in ("--ink", "--ink-muted", "--patina", "--amber", "--hazard"):
            assert _contrast(table[name], table["--field"]) >= 4.5, (name, table[name])
