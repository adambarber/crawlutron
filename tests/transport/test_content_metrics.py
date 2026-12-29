"""content_metrics must count tags in a single pass with stable keys."""

import pytest

import safe_url.safe_regex as safe_regex
from crawlutron.transport import body_decode
from crawlutron.transport.body_decode import content_metrics


def test_content_metrics_counts_in_single_pass():
    html = (
        '<html><a href="/a">x</a>'
        '<iframe src="y"></iframe>'
        '<frame src="z"></frame>'
        "<frameset><frame></frame></frameset>"
        "<form><input></form></html>"
    )
    m = content_metrics("visible", html)
    assert m["link_count"] == 1
    assert m["frame_count"] == 3  # iframe + 2x <frame>
    assert m["form_count"] == 1
    assert m["has_frameset"] is True
    assert m["html_length"] == len(html)
    assert m["visible_text_length"] == len("visible")


def test_content_metrics_empty_html():
    m = content_metrics(None, None)
    assert m["link_count"] == 0
    assert m["frame_count"] == 0
    assert m["form_count"] == 0
    assert m["has_frameset"] is False
    assert m["text_to_html_ratio"] == 0.0


def _trap_bounded_regex(monkeypatch, calls):
    real_compile = safe_regex.compile_bounded
    real_match = safe_regex.match_bounded

    def counted_compile(*args, **kwargs):
        calls["compile"] += 1
        return real_compile(*args, **kwargs)

    def counted_match(*args, **kwargs):
        calls["match"] += 1
        return real_match(*args, **kwargs)

    monkeypatch.setattr(safe_regex, "compile_bounded", counted_compile)
    monkeypatch.setattr(safe_regex, "match_bounded", counted_match)
    # Catch names bound at import time (current implementation).
    if hasattr(body_decode, "match_bounded"):
        monkeypatch.setattr(body_decode, "match_bounded", counted_match)
    if hasattr(body_decode, "compile_bounded"):
        monkeypatch.setattr(body_decode, "compile_bounded", counted_compile)


def test_content_metrics_scan_is_linear_not_bounded_regex(monkeypatch):
    """The tag scan is a linear stdlib scan (no safe_regex bounded-regex call).

    Mutant: reintroduce compile_bounded/match_bounded scan -> this fails.
    """
    calls = {"compile": 0, "match": 0}
    _trap_bounded_regex(monkeypatch, calls)

    html = '<A href="/x">x</A><iframe></iframe><frame/><frameset></frameset><form></form>'
    m = content_metrics("ok", html)

    assert calls == {"compile": 0, "match": 0}
    assert m["link_count"] == 1
    assert m["frame_count"] == 2
    assert m["form_count"] == 1
    assert m["has_frameset"] is True


@pytest.mark.parametrize(
    ("html", "expected"),
    [
        ('<A HREF="/x">x</A>', {"a": 1, "iframe": 0, "frame": 0, "frameset": 0, "form": 0}),
        ("<IFRAME></IFRAME><FRAME></FRAME>", {"a": 0, "iframe": 1, "frame": 1, "frameset": 0, "form": 0}),
        ("<form\nname=x></form>", {"a": 0, "iframe": 0, "frame": 0, "frameset": 0, "form": 1}),
        ("<frameset><frame></frameset>", {"a": 0, "iframe": 0, "frame": 1, "frameset": 1, "form": 0}),
        ("", {"a": 0, "iframe": 0, "frame": 0, "frameset": 0, "form": 0}),
    ],
    ids=["upper-a", "upper-iframe-frame", "form-newline", "frameset-and-frame", "empty"],
)
def test_content_metrics_case_and_boundary_parity(html, expected):
    m = content_metrics(None, html)
    assert (m["link_count"], m["frame_count"], m["form_count"], m["has_frameset"]) == (
        expected["a"],
        expected["iframe"] + expected["frame"],
        expected["form"],
        expected["frameset"] > 0,
    )


@pytest.mark.parametrize(
    "html",
    ["<article>x</article>", "<formerly>x</formerly>", "<framing>", "<iframe2>", "<a1>", "<framesetter>"],
)
def test_content_metrics_word_boundary_rejects_longer_names(html):
    metrics = content_metrics(None, html)
    observed = (metrics["link_count"], metrics["frame_count"], metrics["form_count"], metrics["has_frameset"])
    assert observed == (0, 0, 0, False)


def test_content_metrics_counts_tags_at_end_of_string():
    # Regex \b matches at end-of-string; linear scan must preserve this.
    cases = [("<a", "link_count", 1), ("<frame", "frame_count", 1), ("<iframe", "frame_count", 1)]
    for html, key, value in cases:
        assert content_metrics(None, html)[key] == value
    assert content_metrics(None, "<frameset")["has_frameset"] is True
    assert content_metrics(None, "<form")["form_count"] == 1


def test_content_metrics_large_input_linear_no_regex(monkeypatch):
    calls = {"compile": 0, "match": 0}
    _trap_bounded_regex(monkeypatch, calls)

    # Large but deterministic payload: no tags, exercises full scan.
    html = ("<div>plain text</div>" * 20000) + "<a href=/x>ok</a>"
    m = content_metrics("t", html)

    assert calls == {"compile": 0, "match": 0}
    assert calls["match"] == 0
    assert m["link_count"] == 1
    assert m["frame_count"] == 0
