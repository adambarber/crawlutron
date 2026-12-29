"""JS endpoints: fetch/axios/jQuery/XHR literals admitted, deduped, capped."""

from __future__ import annotations

from crawlutron_extract import ExtractLimits, extract_js_endpoints
from tests._assertions import install_bounded_door_guard


def _urls(html: str, *, limits: ExtractLimits | None = None) -> list[str]:
    return [str(u) for u in extract_js_endpoints(html, "http://example.com/", limits=limits)]


def test_fetch_and_axios_literals_admitted():
    html = '<script>fetch("/api/a"); axios.post("http://example.com/api/b");</script>'
    assert _urls(html) == ["http://example.com/api/a", "http://example.com/api/b"]


def test_jquery_and_xhr_literals_admitted():
    html = "<script>$.ajax('/api/c'); xhr.open('GET', '/api/d');</script>"
    assert _urls(html) == ["http://example.com/api/c", "http://example.com/api/d"]


def test_template_literal_admitted():
    assert _urls("<script>fetch(`/api/e`);</script>") == ["http://example.com/api/e"]


def test_url_in_comment_admitted_heuristic():
    assert _urls("<script>// fetch('/api/f')</script>") == ["http://example.com/api/f"]


def test_javascript_url_refused():
    assert extract_js_endpoints("<script>fetch('javascript:alert(1)');</script>", "http://example.com/") == []


def test_deduped_and_capped():
    html = "<script>" + "".join(f'fetch("/api/{i}");' for i in range(6)) + "</script>"
    out = extract_js_endpoints(html, "http://example.com/", limits=ExtractLimits(max_links=3))
    assert len(out) == 3


def test_empty_html_returns_empty():
    assert extract_js_endpoints("", "http://example.com/") == []


def test_none_source_url_returns_empty():
    assert extract_js_endpoints("<script>fetch('/api/a');</script>", None) == []


def test_extract_js_endpoints_never_reaches_the_bounded_regex_door(monkeypatch):
    """Linear scan only; mutant: reintroduce bounded-regex scan => RegexTimeout."""
    calls = install_bounded_door_guard(monkeypatch)
    html = (
        "<script>fetch('/api/a'); axios.post('/api/b'); $.ajax('/api/c'); "
        "xhr.open('GET', '/api/d'); fetch(`/api/e`);</script>"
    )
    assert _urls(html) == [
        "http://example.com/api/a",
        "http://example.com/api/b",
        "http://example.com/api/c",
        "http://example.com/api/d",
        "http://example.com/api/e",
    ]
    assert calls == [], f"bounded regex door was called: {calls}"


def test_mixed_case_and_quote_forms_admitted():
    html = """
    <script>
    FETCH("/api/a"); Axios.Get('/api/b'); $.AJAX("/api/c");
    XHR.open('GET', '/api/d'); XMLHttpRequest.OPEN("POST", "/api/e");
    fetch(`/api/f`);
    </script>"""
    assert _urls(html) == [
        "http://example.com/api/a",
        "http://example.com/api/b",
        "http://example.com/api/c",
        "http://example.com/api/d",
        "http://example.com/api/e",
        "http://example.com/api/f",
    ]


def test_missing_or_empty_literal_ignored():
    html = """
    <script>
    fetch(""); fetch(''); fetch(``); axios.get(); $.ajax( );
    xhr.open('GET', ''); fetch("/api/ok");
    </script>"""
    assert _urls(html) == ["http://example.com/api/ok"]


def test_non_http_schemes_refused():
    html = """
    <script>
    fetch('javascript:alert(1)'); fetch('data:text/html,hi');
    fetch('mailto:a@example.com'); axios.get('tel:+123');
    xhr.open('GET', 'javascript:void(0)'); fetch(`/api/ok`);
    </script>"""
    assert _urls(html) == ["http://example.com/api/ok"]


def test_dedupe_and_cap_boundary():
    html = "<script>fetch('/api/1'); fetch('/api/1'); fetch('/api/2'); fetch('/api/3');</script>"
    assert _urls(html, limits=ExtractLimits(max_links=2)) == [
        "http://example.com/api/1",
        "http://example.com/api/2",
    ]


def test_whitespace_and_newlines_between_tokens():
    html = """<script>
    fetch   (   "/api/a"   );
    axios.post  (
        '/api/b'
    );
    $.ajax
      (  "/api/c"  );
    xhr.open  (  'GET'  ,   '/api/d'  );
    fetch  (  ` /api/e `  );
    </script>"""
    assert _urls(html) == [
        "http://example.com/api/a",
        "http://example.com/api/b",
        "http://example.com/api/c",
        "http://example.com/api/d",
        "http://example.com/api/e",
    ]


def test_xhr_open_method_and_url_arg_shape():
    html = """
    <script>
    xhr.open('POST', '/api/post');
    XMLHttpRequest.open("PATCH", "http://example.com/api/patch");
    xhr.open('GET',"/api/tight");
    xhr.open('DELETE',   "/api/spaced");
    xhr.open('GET', noQuote);
    </script>"""
    assert _urls(html) == [
        "http://example.com/api/post",
        "http://example.com/api/patch",
        "http://example.com/api/tight",
        "http://example.com/api/spaced",
    ]


def test_large_input_no_timeout(monkeypatch):
    """Large input stays linear; mutant: bounded-regex scan => RegexTimeout."""
    calls = install_bounded_door_guard(monkeypatch)
    noise = "x" * 200_000
    html = noise + "fetch('/api/late');" + noise
    assert _urls(html) == ["http://example.com/api/late"]
    assert calls == [], f"bounded regex door was called: {calls}"
