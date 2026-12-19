"""Render registry pages to HTML: escaped markdown, one template, and relative links.

Every link derives from ``url_for`` over output paths, so the same bytes resolve under
both the project base path and a custom domain without a second build.
"""

from __future__ import annotations

import html
import posixpath
from string import Template

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from mdit_py_plugins.anchors import anchors_plugin

from scripts.site.model import INDEX_PAGE
from utils.site_model import Page, Registry

BASE_PATH = "/crawlutron/"
SITE_TITLE = "crawlutron documentation"
STYLESHEET = "assets/site.css"

_THEME_SCRIPT = (
    "<script>try{var h=document.documentElement;"
    "if(localStorage.getItem('crawlutron.theme')==='light'){"
    "h.dataset.theme='light';h.style.colorScheme='light'}}catch(e){}"
    "function sync(b){var l=h.dataset.theme==='light';"
    "b.setAttribute('aria-pressed',l?'true':'false');"
    "b.textContent=l?'Dark mode':'Light mode'}"
    "addEventListener('DOMContentLoaded',function(){"
    "var b=document.getElementById('theme-toggle');if(!b)return;"
    "sync(b);b.onclick=function(){var l=h.dataset.theme!=='light';"
    "if(l){h.dataset.theme='light';h.style.colorScheme='light'}"
    "else{h.removeAttribute('data-theme');h.style.colorScheme='dark'}"
    "try{localStorage[l?'setItem':'removeItem']('crawlutron.theme','light')}catch(e){}"
    "sync(b)}})</script>"
)

_TEMPLATE = Template(
    """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
$theme_script
<link rel="stylesheet" href="$stylesheet">
<title>$title · $site_title</title>
<meta name="description" content="$summary">
</head>
<body>
<a class="skip-link" href="#main">Skip to content</a>
<header class="masthead">
<p class="label">Field manual · survey instrument</p>
<p class="wordmark"><a href="$home_href">crawlutron</a></p>
<p class="annotation">policy-driven self-hosted web crawler</p>
</header>
<div class="layout">
<nav class="site-nav" aria-label="Documentation">
$nav
</nav>
<main id="main">
<article>
<header class="page-head">
<p class="label">$quadrant</p>
<h1>$title</h1>
<p class="summary">$summary</p>
</header>
$body
</article>
<footer class="provenance">
<p class="annotation">slug <span>$slug</span> · quadrant <span>$quadrant</span>$binding</p>
<button id="theme-toggle" type="button" aria-pressed="false">Light mode</button>
</footer>
</main>
</div>
</body>
</html>
"""
)


def _cell_text(token: Token) -> str:
    """The text and inline-code content of one table cell token."""
    return "".join(child.content for child in (token.children or ()) if child.type in {"text", "code_inline"})


def _label_table_cells(state: StateCore) -> None:
    """Copy each header cell's text onto its body cells as ``data-label`` for stacked tables."""
    headers: list[str] = []
    in_head = False
    column = 0
    for token in state.tokens:
        if token.type == "thead_open":
            in_head = True
            headers = []
        elif token.type == "thead_close":
            in_head = False
        elif in_head and token.type == "inline":
            headers.append(_cell_text(token))
        elif token.type == "tr_open":
            column = 0
        elif token.type == "td_open" and headers:
            token.attrSet("data-label", headers[column % len(headers)])
            column += 1


def _demote_headings(state: StateCore) -> None:
    """Shift every body heading down one level so the template page-head is the only H1."""
    for token in state.tokens:
        if token.type in {"heading_open", "heading_close"}:
            token.tag = f"h{min(int(token.tag[1]) + 1, 6)}"


def _markdown() -> MarkdownIt:
    """The one markdown parser: commonmark with raw HTML off, tables on, and heading ids."""
    parser = MarkdownIt("commonmark", {"html": False}).enable("table")
    parser.use(anchors_plugin, max_level=6)
    parser.core.ruler.before("anchor", "demote_headings", _demote_headings)
    parser.core.ruler.after("inline", "table_labels", _label_table_cells)
    return parser


_MARKDOWN = _markdown()


def markdown_to_html(body: str) -> str:
    """Render one page body; raw HTML stays text and duplicate headings get unique ids."""
    return _MARKDOWN.render(body)


def output_path(page: Page) -> str:
    """The site-relative HTML path a registry page is written to."""
    if page.path == INDEX_PAGE:
        return "index.html"
    return f"{page.slug}.html"


def url_for(from_path: str, target_path: str) -> str:
    """A relative URL from one output path to another, with any fragment kept."""
    base, separator, fragment = target_path.partition("#")
    relative = posixpath.relpath(base, posixpath.dirname(from_path) or ".")
    return f"{relative}{separator}{fragment}"


def nav_html(registry: Registry, current: Page, page_path: str) -> str:
    """The navigation list, grouped by quadrant in registry order."""
    sections: list[str] = []
    for quadrant in registry.quadrants:
        pages = registry.for_quadrant(quadrant.key)
        if not pages:
            continue
        links: list[str] = []
        for page in pages:
            href = html.escape(url_for(page_path, output_path(page)))
            current_attr = ' aria-current="page"' if page.slug == current.slug else ""
            title = html.escape(page.title)
            links.append(f'<li><a href="{href}"{current_attr}>{title}</a></li>')
        sections.append(
            f'<section class="nav-section"><h2>{html.escape(quadrant.title)}</h2>'
            f"<ul>{''.join(links)}</ul></section>"
        )
    return "\n".join(sections)


def _binding_label(page: Page) -> str:
    """The provenance note naming a page's binding, or nothing for an unbound page."""
    binding = page.binding
    if binding is None:
        return ""
    owner = binding.generator or binding.source
    if not owner:
        return ""
    return f" · binding <span>{html.escape(owner)}</span>"


def render_page(registry: Registry, page: Page) -> str:
    """The complete HTML document for one registry page."""
    page_path = output_path(page)
    index = next((item for item in registry.pages if item.path == INDEX_PAGE), registry.pages[0])
    quadrant = next(item.title for item in registry.quadrants if item.key == page.quadrant)
    return _TEMPLATE.substitute(
        theme_script=_THEME_SCRIPT,
        stylesheet=html.escape(url_for(page_path, STYLESHEET)),
        title=html.escape(page.title),
        site_title=html.escape(SITE_TITLE),
        summary=html.escape(page.summary),
        home_href=html.escape(url_for(page_path, output_path(index))),
        nav=nav_html(registry, page, page_path),
        quadrant=html.escape(quadrant),
        slug=html.escape(page.slug),
        body=markdown_to_html(page.body),
        binding=_binding_label(page),
    )
