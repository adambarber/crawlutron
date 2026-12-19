"""#2386 class closure: span-split secret extent, strict/non-strict sinks, semicolon grammar."""

from __future__ import annotations

import string
from html import escape

import pytest

from crawlutron.models.watch_state import WatchState
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron.service.error_rendering import ErrorDoor, render_error
from crawlutron.service.errors import DomainError
from crawlutron_cli.output import redacted_line
from crawlutron_extract import extract, extract_records
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema
from safe_url import HostPolicy, NormalizedUrl
from safe_url.secret_name_opinion import NameSink
from safe_url.url_redaction import (
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
    secret_query_parameter,
)
from tests._nested_secret_fixtures import assert_extraction_doors as _assert_extraction_doors
from tests._nested_secret_fixtures import srcdoc_and_schema_doors as _srcdoc_and_schema_doors

_POLICY = HostPolicy.unrestricted()
_ORIGIN = "https://e.test/[REDACTED]"
_QUERY_MASKED = "https://e.test/p?token=[REDACTED]"
_DOC_MASKED = '<a href="https://e.test/p?token=[REDACTED]">l</a>'
_WEBHOOK_MESSAGE = (
    "webhook URL query parameter 'token;' carries credential-shaped vocabulary"
    " and is refused; webhook auth is policy credentials, never URL params"
)
_LINK_SCHEMA = Schema(
    record=".record", fields=(FieldSpec("link", ".link", kind=FieldKind.LINK, attribute="href"),)
)

_SPAN_SPLIT_URLS = (
    "https://e.test/p?token=SECVAL7//OTHERVAL",
    "https://e.test/p?token=SECVAL7//SECVAL7",
    "https://e.test/p?token=SECVAL7/https://x/OTHERVAL",
    "https://e.test/p?token=//OTHERVAL",
)


@pytest.mark.parametrize("url", _SPAN_SPLIT_URLS)
def test_span_split_secret_value_fails_closed_across_doors(url):
    """Kills mutant: removing the joined guard so a // or nested-scheme span split leaks (#2386)."""
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        assert redact_url(url, sink=sink) == _QUERY_MASKED
        assert redact_url(url, keep_fragment=True, sink=sink) == _QUERY_MASKED
    assert redact_urls_in_text(url) == "[REDACTED]"
    assert mask_urls_for_display(url) == "[REDACTED]"
    assert mask_urls_for_display(url, strict_tokens=False) == "[REDACTED]"
    assert redact_urls_in_text(f"see {url} now") == "see [REDACTED] now"
    assert mask_urls_for_display(f"see {url} now") == "see [REDACTED] now"
    _assert_extraction_doors(
        url,
        markdown="[x]([REDACTED])",
        links=[_QUERY_MASKED],
        canonical=_QUERY_MASKED,
        og=_QUERY_MASKED,
        form="[REDACTED]",
        frame="[REDACTED]",
        link_record=_QUERY_MASKED,
    )
    refusal = DomainError(400, "bad_request", f"cannot reach {url}", {"url": url})
    for door in ErrorDoor:
        rendered = render_error(refusal, door)
        assert rendered.message == "cannot reach [REDACTED]"
        assert rendered.details == {"url": "[REDACTED]"}
    mcp_wire = render_error(refusal, ErrorDoor.MCP).wire
    assert mcp_wire == {
        "resultType": "complete",
        "content": [{"type": "text", "text": "cannot reach [REDACTED]"}],
        "isError": True,
    }
    assert redacted_line(f"cannot reach {url}") == b"cannot reach [REDACTED]"


@pytest.mark.parametrize("tail", ["//OTHERVAL", "//SECVAL7", "?OTHERVAL", ";OTHERVAL"])
def test_span_split_token_keeps_the_whitespace_boundary(tail):
    """Kills mutant: swallowing prose after a span-split token instead of failing that token closed."""
    token = f"token=SECVAL7{tail}"
    assert redact_urls_in_text(f"logged {token} here") == "logged [REDACTED] here"
    assert mask_urls_for_display(f"logged {token} here") == "logged [REDACTED] here"
    assert redact_urls_in_text(token) == "[REDACTED]"
    assert mask_urls_for_display(token, strict_tokens=False) == "[REDACTED]"


_DOC_TAILS = (
    "?OTHERVAL",
    ";OTHERVAL",
    "&OTHERVAL",
    "//OTHERVAL",
    '"OTHERVAL',
    "&quot;OTHERVAL",
    "&#34;OTHERVAL",
    "&#x22;OTHERVAL",
    "&gt;OTHERVAL",
    "&amp;OTHERVAL",
    "<OTHERVAL",
)


def _doc_expected(tail: str) -> tuple[str, str, str]:
    """Exact (frame, raw schema, escaped schema) values for one srcdoc tail."""
    amp_doc = '<a href="https://e.test/p?token=[REDACTED]&OTHERVAL">l</a>'
    if tail in {"?OTHERVAL", ";OTHERVAL", "&gt;OTHERVAL"}:
        return (_DOC_MASKED, _DOC_MASKED, _DOC_MASKED)
    if tail in {"//OTHERVAL", '"OTHERVAL', "<OTHERVAL"}:
        return ("[REDACTED]", "[REDACTED]", "[REDACTED]")
    if tail == "&quot;OTHERVAL":
        return ("[REDACTED]", "[REDACTED]", _DOC_MASKED)
    if tail in {"&#34;OTHERVAL", "&#x22;OTHERVAL"}:
        return ("[REDACTED]", "[REDACTED]", '<a href="https://e.test/[REDACTED]">l</a>')
    if tail == "&OTHERVAL":
        return (amp_doc, amp_doc, amp_doc)
    return (amp_doc, amp_doc, _DOC_MASKED)


@pytest.mark.parametrize("value", ["SECVAL7", "[REDACTED]"])
@pytest.mark.parametrize("tail", _DOC_TAILS)
def test_srcdoc_and_schema_tail_matrix_fails_closed(value, tail):
    """Kills mutant: strict_tokens=False skipping the marker-tail guard in srcdoc/schema (#2386)."""
    frame_expected, raw_expected, escaped_expected = _doc_expected(tail)
    token = f"token={value}{tail}"
    expected_bare = token if value == "[REDACTED]" and tail == "&OTHERVAL" else "[REDACTED]"
    assert redact_urls_in_text(token) == expected_bare
    assert mask_urls_for_display(token) == expected_bare
    assert mask_urls_for_display(token, strict_tokens=False) == expected_bare
    inner = f'<a href="https://e.test/p?{token}">l</a>'
    frame, raw_records, escaped_records = _srcdoc_and_schema_doors(inner)
    assert frame == frame_expected
    assert raw_records == ({"s": raw_expected},)
    assert escaped_records == ({"s": escaped_expected},)


@pytest.mark.parametrize(
    ("inner", "strict_expected", "document_expected"),
    [
        (
            '<a href="https://e.test/p?token=SECVAL7"OTHERVAL">l</a>',
            "<a [REDACTED]",
            "[REDACTED]",
        ),
        (
            '<a href="https://e.test/p?token=[REDACTED]"OTHERVAL">l</a>',
            "<a [REDACTED]",
            "[REDACTED]",
        ),
        (
            '<a href="https://e.test/p?token=SECVAL7&quot;OTHERVAL">l</a>',
            "<a [REDACTED]",
            _DOC_MASKED,
        ),
        (
            '<a href="https://e.test/p?token=[REDACTED]&quot;OTHERVAL">l</a>',
            "<a [REDACTED]",
            _DOC_MASKED,
        ),
        (
            '<a href="https://e.test/p?token=[REDACTED]<OTHERVAL">l</a>',
            "<a [REDACTED]",
            "[REDACTED]",
        ),
    ],
)
def test_strict_and_non_strict_doors_fail_closed_identically_in_effect(
    inner, strict_expected, document_expected
):
    """Both strict and non-strict doors fail closed: strict token, document preserves no suffix."""
    assert mask_urls_for_display(inner) == strict_expected
    assert redact_urls_in_text(inner) == strict_expected
    assert mask_urls_for_display(inner, strict_tokens=False) == document_expected


_SEMICOLON_CASES = (
    ("token;=SECVAL7", "https://e.test/p?token;=[REDACTED]", "https://e.test/p?token%3B=SECVAL7", "token;"),
    (
        "a=1&token;=SECVAL7",
        "https://e.test/p?a=1&token;=[REDACTED]",
        "https://e.test/p?a=1&token%3B=SECVAL7",
        "token;",
    ),
    (
        "a=1&key;=SECVAL7",
        "https://e.test/p?a=1&key;=[REDACTED]",
        "https://e.test/p?a=1&key%3B=SECVAL7",
        "key;",
    ),
    (
        "a=1&pass;=SECVAL7",
        "https://e.test/p?a=1&pass;=[REDACTED]",
        "https://e.test/p?a=1&pass%3B=SECVAL7",
        "pass;",
    ),
    ("&key;=SECVAL7", "https://e.test/p?&key;=[REDACTED]", "https://e.test/p?key%3B=SECVAL7", "key;"),
    ("&pass;=SECVAL7", "https://e.test/p?&pass;=[REDACTED]", "https://e.test/p?pass%3B=SECVAL7", "pass;"),
    (
        "token%3B=SECVAL7",
        "https://e.test/p?token%3B=[REDACTED]",
        "https://e.test/p?token%3B=SECVAL7",
        "token;",
    ),
    (
        "a=1&token%3B=SECVAL7",
        "https://e.test/p?a=1&token%3B=[REDACTED]",
        "https://e.test/p?a=1&token%3B=SECVAL7",
        "token;",
    ),
)


@pytest.mark.parametrize(("query", "redacted", "normalized", "expected_secret"), _SEMICOLON_CASES)
def test_semicolon_named_secret_pairs_mask_and_refuse_at_every_door(
    query, redacted, normalized, expected_secret
):
    """Kills mutants: semicolon pairing dropping name;= or entity check swallowing &token; (#2386)."""
    url = f"https://e.test/p?{query}"
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        assert redact_url(url, sink=sink) == redacted
    assert redact_urls_in_text(url) == redacted
    assert mask_urls_for_display(url) == redacted
    bare_expected = "[REDACTED]" if query.startswith("token") else redacted.removeprefix("https://e.test/p?")
    assert redact_urls_in_text(query) == bare_expected
    assert mask_urls_for_display(query) == bare_expected
    assert secret_query_parameter(query) == expected_secret
    normalized_url = NormalizedUrl(url, policy=_POLICY)
    assert normalized_url.raw == normalized
    normalized_redacted = normalized.replace("SECVAL7", "[REDACTED]")
    assert redact_url(normalized_url.raw, sink=NameSink.CALLER_VISIBLE) == normalized_redacted
    watch = WatchState(
        watch_id="w1",
        url=url,
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
    expected_watch = WatchState(
        watch_id="w1",
        url=redacted,
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
    assert watch.redacted_url() == redacted
    assert watch.model_dump()["url"] == redacted
    assert watch.model_dump_json() == expected_watch.model_dump_json()
    assert repr(watch) == repr(expected_watch)
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(f"https://e.test/hook?{query}", host_policy=_POLICY)
    assert str(caught.value) == (
        f"webhook URL query parameter {expected_secret!r} carries credential-shaped vocabulary"
        " and is refused; webhook auth is policy credentials, never URL params"
    )
    html = f'<a href="{escape(url, quote=True)}">x</a>'.encode()
    extracted = extract(html, "text/html", url="https://e.test/")
    assert extracted.markdown == f"[x]({redacted})"
    assert [str(link) for link in extracted.links] == [normalized_redacted]
    rec_html = f'<div class="record"><a class="link" href="{escape(url, quote=True)}">l</a></div>'
    assert extract_records(rec_html, _LINK_SCHEMA, url="https://e.test/").records == (
        {"link": normalized_redacted},
    )


def test_semicolon_webhook_message_names_token_semicolon():
    """Exact semicolon-name refusal message for token;=SECVAL7."""
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit("https://e.test/hook?token;=SECVAL7", host_policy=_POLICY)
    assert str(caught.value) == _WEBHOOK_MESSAGE


@pytest.mark.parametrize(
    ("query", "normalized"),
    [
        ("a=1&amp;b=2", "https://e.test/p?a=1&amp%3Bb=2"),
        ("a=1&lt;b=2", "https://e.test/p?a=1&lt%3Bb=2"),
        ("a=1&gt;b=2", "https://e.test/p?a=1&gt%3Bb=2"),
        ("a=1&nbsp;b=2", "https://e.test/p?a=1&nbsp%3Bb=2"),
        ("a=1&foo;b=2", "https://e.test/p?a=1&foo%3Bb=2"),
    ],
)
def test_quiet_real_entities_canonicalize_byte_exact(query, normalized):
    """P2-3 quiet canonicalization: real HTML5 entities keep their base spelling."""
    assert NormalizedUrl(f"https://e.test/p?{query}", policy=_POLICY).raw == normalized
    assert redact_url(f"https://e.test/p?{query}") == f"https://e.test/p?{query}"
    assert redact_urls_in_text(f"https://e.test/p?{query}") == f"https://e.test/p?{query}"
    assert mask_urls_for_display(f"https://e.test/p?{query}") == f"https://e.test/p?{query}"


@pytest.mark.parametrize(
    "token",
    [
        "token=[REDACTED]%26SECVAL7",
        "token=[REDACTED]%3BSECVAL7",
        "token=[REDACTED]%3FSECVAL7",
        "token=[REDACTED]%23SECVAL7",
    ],
)
def test_encoded_marker_continuations_fail_closed_at_every_text_door(token):
    """Kills mutant raw-marker-guard-off: removing the raw guard leaks decoded %26 continuations."""
    assert redact_urls_in_text(token) == "[REDACTED]"
    assert mask_urls_for_display(token) == "[REDACTED]"
    assert mask_urls_for_display(token, strict_tokens=False) == "[REDACTED]"
    assert redact_url(f"https://e.test/p?{token}") == _QUERY_MASKED


_VALUE_TERMINATORS = frozenset("\"'<\\^`{|}")
_PUNCTUATION = string.punctuation


def test_strict_and_non_strict_echo_and_malformed_flag_fail_closed():
    """Kills mutants: strict echo guard and pair grammar's malformed flag-equals handling."""
    for text in ("https://e.test/p?token=SECVAL7 SECVAL7", "token=SECVAL7 SECVAL7"):
        assert redact_urls_in_text(text) == "[REDACTED]"
        assert mask_urls_for_display(text) == "[REDACTED]"
        assert mask_urls_for_display(text, strict_tokens=False) == "[REDACTED]"
    assert redact_urls_in_text("token&=SECVAL7") == "[REDACTED]"
    assert mask_urls_for_display("token&=SECVAL7") == "[REDACTED]"
    url = "https://e.test/p?token&=SECVAL7"
    assert redact_url(url) == "https://e.test/p?[REDACTED]"
    assert redact_urls_in_text(url) == "https://e.test/p?[REDACTED]"
    assert mask_urls_for_display(url) == "https://e.test/p?[REDACTED]"
    assert mask_urls_for_display(url, strict_tokens=False) == "https://e.test/p?[REDACTED]"
    assert redact_urls_in_text("token =SECVAL7") == "[REDACTED]"
    assert mask_urls_for_display("token =SECVAL7") == "[REDACTED]"


def test_encoded_secret_value_crossing_span_boundary_fails_closed():
    """Kills mutant residual_pair_guard_off: decoded echo/span boundary leaves an encoded secret."""
    for query, redacted in (
        ('token"=SEC%56AL7', 'https://e.test/p?token"=[REDACTED]'),
        ("token<=SEC%56AL7", "https://e.test/p?token<=[REDACTED]"),
    ):
        url = f"https://e.test/p?{query}"
        assert redact_url(url) == redacted
        assert redact_urls_in_text(url) == "[REDACTED]"
        assert mask_urls_for_display(url) == "[REDACTED]"
        assert mask_urls_for_display(url, strict_tokens=False) == "[REDACTED]"


def test_quiet_nonsecret_semicolon_name_survives_byte_exact():
    """Kills mutant semicolon_pairing_off: a non-secret x;= value is not an empty-name pair."""
    url = "https://e.test/p?x;=SECVAL7"
    assert redact_url(url) == url
    assert redact_urls_in_text(url) == url
    assert mask_urls_for_display(url) == url
    assert mask_urls_for_display(url, strict_tokens=False) == url
    assert redact_urls_in_text("x;=SECVAL7") == "x;=SECVAL7"
    assert mask_urls_for_display("x;=SECVAL7") == "x;=SECVAL7"


@pytest.mark.parametrize(
    ("query", "normalized", "redacted", "norm_redacted"),
    [
        (
            "token=SECVAL7&amp;SECVAL7",
            "https://e.test/p?token=SECVAL7%26amp%3BSECVAL7",
            "https://e.test/p?token=[REDACTED]",
            "https://e.test/p?token=[REDACTED]",
        ),
        (
            "a=1&token=SECVAL7&amp;b=2",
            "https://e.test/p?a=1&token=SECVAL7%26amp%3Bb%3D2",
            "https://e.test/p?a=1&token=[REDACTED]",
            "https://e.test/p?a=1&token=[REDACTED]",
        ),
        (
            "a=1&amp;token=SECVAL7",
            "https://e.test/p?a=1&amp%3Btoken=SECVAL7",
            "https://e.test/p?a=1&amp;token=[REDACTED]",
            "https://e.test/p?a=1&amp%3Btoken=[REDACTED]",
        ),
    ],
)
def test_entity_run_canonicalization_keeps_secret_extent_masked(query, normalized, redacted, norm_redacted):
    """Kills mutant entity_run_canonical_split: entity canonicalization hiding a secret tail."""
    url = f"https://e.test/p?{query}"
    assert NormalizedUrl(url, policy=_POLICY).raw == normalized
    assert redact_url(url) == redacted
    assert redact_url(normalized) == norm_redacted
    assert redact_urls_in_text(normalized) == norm_redacted
    assert mask_urls_for_display(normalized) == norm_redacted


def test_nonstrict_marker_lt_tail_fails_closed():
    """Kills mutant nonstrict_lt_guard_off: marker-adjacent `<` tail fails closed in documents."""
    for url in ("https://e.test/p?token=SECVAL7<OTHERVAL", "https://e.test/p?token=[REDACTED]<OTHERVAL"):
        assert redact_urls_in_text(url) == "[REDACTED]"
        assert mask_urls_for_display(url) == "[REDACTED]"
        assert mask_urls_for_display(url, strict_tokens=False) == "[REDACTED]"


@pytest.mark.parametrize("tail", ["%26", "%3B", "%3F", "%23"])
def test_fragment_encoded_marker_continuation_fails_closed(tail):
    """Kills mutant raw_marker_guard_off: fragment raw marker tail fails closed before decode."""
    url = f"https://e.test/p#token=[REDACTED]{tail}SECVAL7"
    assert redact_url(url, keep_fragment=True) == "https://e.test/p#token=[REDACTED]"


def test_unparseable_path_encoded_marker_continuation_fails_closed():
    """Kills mutant raw_marker_guard_off: unparseable path relies on _masked_pair_token directly."""
    url = "https://[bad/token=[REDACTED]%26SECVAL7"
    assert redact_url(url) == "https://[bad/[REDACTED]"
    assert redact_urls_in_text(url) == "https://[bad/[REDACTED]"
    assert mask_urls_for_display(url) == "https://[bad/[REDACTED]"


def test_empty_name_param_value_masks_in_links_and_schema():
    """Kills mutant empty-name value branch: an empty-name value leaks through normalization."""
    url = "https://e.test/p?token&=SECVAL7"
    assert redact_url(url) == _QUERY_MASKED.replace("token=[REDACTED]", "[REDACTED]")
    html = f'<a href="{escape(url, quote=True)}">x</a>'.encode()
    extracted = extract(html, "text/html", url="https://e.test/")
    assert extracted.markdown == "[x](https://e.test/p?[REDACTED])"
    normalized_expected = "https://e.test/p?=[REDACTED]&token=[REDACTED]"
    assert [str(link) for link in extracted.links] == [normalized_expected]
    rec_html = f'<div class="record"><a class="link" href="{escape(url, quote=True)}">l</a></div>'
    assert extract_records(rec_html, _LINK_SCHEMA, url="https://e.test/").records == (
        {"link": normalized_expected},
    )


def _assert_matrix_doors(url: str, expected_url: str, expected_text: str, char: str) -> None:
    """Assert both text doors and both sinks equal one exact matrix expectation."""
    assert redact_url(url) == expected_url, char
    assert redact_urls_in_text(url) == expected_text, char
    assert mask_urls_for_display(url) == expected_text, char
    assert mask_urls_for_display(url, strict_tokens=False) == expected_text, char


@pytest.mark.parametrize("char", _PUNCTUATION)
def test_printable_value_position_delimiter_matrix_is_exact(char):
    """Full printable delimiter matrix in value position; every non-separator fails closed."""
    query = f"token=SECVAL7{char}SECVAL7"
    expected_url = _ORIGIN if char == "&" else _QUERY_MASKED
    expected_text = _ORIGIN if char == "&" else "[REDACTED]" if char in _VALUE_TERMINATORS else _QUERY_MASKED
    _assert_matrix_doors(f"https://e.test/p?{query}", expected_url, expected_text, char)


@pytest.mark.parametrize("char", _PUNCTUATION)
def test_printable_name_position_delimiter_matrix_is_exact(char):
    """Full printable delimiter matrix between a secret name and its equals sign."""
    query = f"token{char}=SECVAL7"
    if char == "#":
        expected_url = "https://e.test/p?token"
    elif char == "&":
        expected_url = "https://e.test/p?[REDACTED]"
    elif char == "=":
        expected_url = _QUERY_MASKED
    else:
        expected_url = f"https://e.test/p?token{char}=[REDACTED]"
    expected_text = "[REDACTED]" if char in _VALUE_TERMINATORS else expected_url
    _assert_matrix_doors(f"https://e.test/p?{query}", expected_url, expected_text, char)


@pytest.mark.parametrize("char", _PUNCTUATION)
def test_printable_marker_tail_matrix_is_exact(char):
    """Full printable delimiter matrix after a mask: only clean & continuation survives."""
    token = f"token=[REDACTED]{char}SECVAL7"
    expected = "token=[REDACTED]&SECVAL7" if char == "&" else "[REDACTED]"
    assert redact_urls_in_text(token) == expected, char
    assert mask_urls_for_display(token) == expected, char
    assert mask_urls_for_display(token, strict_tokens=False) == expected, char
