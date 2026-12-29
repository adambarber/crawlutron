"""HTML diagnostics: bounded counts and records over one parse."""

from __future__ import annotations

from crawlutron_extract import html_diagnostics


def test_empty_html_is_zero_counts():
    assert html_diagnostics("") == {
        "frame_count": 0,
        "form_count": 0,
        "link_count": 0,
        "has_frameset": False,
        "frames": [],
        "forms": [],
    }


def test_frameset_page_marks_has_frameset():
    html = "<frameset><frame src='f1'><frame src='f2'></frameset>"
    out = html_diagnostics(html)
    assert out["has_frameset"] is True
    assert out["frame_count"] == 2
    assert out["frames"][0]["src"] == "f1"


def test_nested_iframes_counted():
    html = "<iframe src='a'><iframe src='b'></iframe>"
    out = html_diagnostics(html)
    assert out["frame_count"] == 2


def test_form_with_fields():
    html = (
        "<form action='/submit' method='post'>"
        "<input name='q' value='v'><textarea name='t'>text</textarea>"
        "</form>"
    )
    out = html_diagnostics(html)
    assert out["form_count"] == 1
    assert out["forms"][0]["action"] == "/submit"
    assert out["forms"][0]["method"] == "POST"
    names = [f["name"] for f in out["forms"][0]["fields"]]
    assert "q" in names and "t" in names


def test_links_counted_and_deduped():
    html = (
        '<a href="http://example.com/one">One</a>'
        '<a href="http://example.com/one">One again</a>'
        '<a href="http://example.com/two">Two</a>'
    )
    out = html_diagnostics(html)
    assert out["link_count"] == 2


def test_bytes_input_accepted():
    assert html_diagnostics(b'<a href="http://example.com/x">x</a>')["link_count"] == 1

def test_relative_links_refused_without_source_url():
    assert html_diagnostics('<a href="/one">One</a>')["link_count"] == 0


def test_html_diagnostics_path_does_not_call_bounded_regex(monkeypatch):
    import sys

    import crawlutron_extract.html_diagnostics as _hd  # ensure loaded
    import safe_url.safe_regex as sr

    hd_mod = sys.modules["crawlutron_extract.html_diagnostics"]
    calls: list[str] = []

    def record(name: str):
        def _inner(*a, **k):
            calls.append(name)
            raise AssertionError(f"{name} called")

        return _inner

    monkeypatch.setattr(sr, "match_bounded", record("match_bounded"))
    monkeypatch.setattr(sr, "compile_bounded", record("compile_bounded"))
    for name in ("match_bounded", "compile_bounded"):
        if hasattr(hd_mod, name):
            monkeypatch.setattr(hd_mod, name, record(name))

    # handle_data runs on text nodes, so this triggers the scan path.
    out = html_diagnostics("<p>hello</p><iframe src='http://example.com/a'></iframe>")
    assert calls == []
    assert out["frame_count"] == 1
    assert "match_bounded" not in hd_mod.__dict__
    assert "compile_bounded" not in hd_mod.__dict__


def test_frame_src_quoting_forms_and_case():
    # double quotes
    out = html_diagnostics('<iframe src="http://example.com/d"></iframe>')
    assert out["frames"][0]["src"] == "http://example.com/d"
    # single quotes
    out = html_diagnostics("<iframe src='http://example.com/s'></iframe>")
    assert out["frames"][0]["src"] == "http://example.com/s"
    # case-insensitive tag/attr
    out = html_diagnostics('<IFRAME SRC="http://example.com/u"></IFRAME>')
    assert out["frames"][0]["src"] == "http://example.com/u"
    # frame tag
    out = html_diagnostics("<frameset><frame src='f1'></frame></frameset>")
    assert out["frame_count"] == 1
    assert out["frames"][0]["src"] == "f1"


def test_frame_src_no_false_positive_and_unquoted_ignored():
    # no src
    out = html_diagnostics("<iframe name='x'></iframe>")
    assert out["frame_count"] == 1
    assert out["frames"][0]["src"] == ""
    # unquoted src is not matched by the existing quoted-src scanner
    out = html_diagnostics("<iframe src=http://example.com/x></iframe>")
    assert out["frame_count"] == 1
    # malformed/non-frame tags should not produce frame records from data scan
    out = html_diagnostics("<div>not a frame</div>")
    assert out["frame_count"] == 0


def test_frame_src_large_input_no_timeout():
    # Large input should be handled linearly (no regex backtracking).
    padding = "x" * 200000
    html = f"<div>{padding}</div><iframe src='http://example.com/ok'></iframe>"
    out = html_diagnostics(html)
    assert out["frame_count"] == 1
    assert out["frames"][0]["src"] == "http://example.com/ok"
