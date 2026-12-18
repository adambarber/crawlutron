"""#2386 class closure: secret value extent across sub-delimiters and HTML entities."""

from __future__ import annotations

from html import escape

import pytest

from crawlutron.models.policy_manifest import PolicyDecision, PolicyDecisionLog, PolicyRule
from crawlutron.models.watch_state import WatchState
from crawlutron.models.webhook_target import WebhookTarget
from crawlutron_extract import extract, extract_records
from crawlutron_extract.schema import FieldKind, FieldSpec, Schema
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl
from safe_url.secret_name_opinion import NameSink, is_secret_name
from safe_url.url_redaction import (
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
    secret_query_parameter,
)

_POLICY = HostPolicy.unrestricted()
_ORIGIN = "https://e.test/[REDACTED]"
_QUERY_MASKED = "https://e.test/p?token=[REDACTED]"
_BAD = "https://[bad/[REDACTED]"
_WEBHOOK_MESSAGE = (
    "webhook URL query parameter 'token' carries credential-shaped vocabulary"
    " and is refused; webhook auth is policy credentials, never URL params"
)

#: Each raw/entity tail and whether the query URL fails closed whole (numeric `#`).
VALUE_TAILS = (
    ("qmark", "?tail=SECVAL7", False),
    ("semi", ";tail=SECVAL7", False),
    ("quot", "&quot;&gt;SECVAL7&lt;/a&gt;", False),
    ("dec34", "&#34;SECVAL7", True),
    ("hex22", "&#x22;SECVAL7", True),
    ("gt", "&gt;SECVAL7", False),
    ("amp", "&amp;SECVAL7", False),
)


def _query_expected(whole_origin: bool) -> str:
    """The exact query-URL redaction for one tail row."""
    return _ORIGIN if whole_origin else _QUERY_MASKED


@pytest.mark.parametrize(("tail_id", "tail", "whole_origin"), VALUE_TAILS, ids=[r[0] for r in VALUE_TAILS])
def test_secret_value_extent_masks_tails_across_url_contexts(tail_id, tail, whole_origin):
    """Kills mutants: secret extent stopping at ?, ; or an entity & tail (#2386)."""
    query_url = f"https://e.test/p?token=SECVAL7{tail}"
    query_expected = _query_expected(whole_origin)
    path_url = f"https://e.test/p/token=SECVAL7{tail}"
    fragment_url = f"https://e.test/p#token=SECVAL7{tail}"
    unparseable_url = f"https://[bad/token=SECVAL7{tail}"
    bare = f"token=SECVAL7{tail}"
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        assert redact_url(query_url, sink=sink) == query_expected, (tail_id, sink)
        assert redact_url(query_url, keep_fragment=True, sink=sink) == query_expected, (tail_id, sink)
        assert redact_url(path_url, sink=sink) == _ORIGIN, (tail_id, sink)
        assert redact_url(fragment_url, sink=sink) == "https://e.test/p", (tail_id, sink)
        assert redact_url(fragment_url, keep_fragment=True, sink=sink) == "https://e.test/p#token=[REDACTED]"
        assert redact_url(unparseable_url, sink=sink) == _BAD, (tail_id, sink)
    assert redact_urls_in_text(query_url) == query_expected
    assert mask_urls_for_display(query_url) == query_expected
    assert redact_urls_in_text(path_url) == _ORIGIN
    assert mask_urls_for_display(path_url) == _ORIGIN
    assert redact_urls_in_text(fragment_url) == "https://e.test/p"
    assert mask_urls_for_display(fragment_url) == "https://e.test/p"
    assert redact_urls_in_text(unparseable_url) == _BAD
    assert mask_urls_for_display(unparseable_url) == _BAD
    assert redact_urls_in_text(bare) == "[REDACTED]"
    assert mask_urls_for_display(bare) == "[REDACTED]"
    assert redact_urls_in_text(f"logged {query_url} here") == f"logged {query_expected} here"
    assert mask_urls_for_display(f"logged {query_url} here") == f"logged {query_expected} here"


@pytest.mark.parametrize(("tail_id", "tail", "whole_origin"), VALUE_TAILS, ids=[r[0] for r in VALUE_TAILS])
def test_secret_value_extent_masks_tails_across_extraction_and_serialization(tail_id, tail, whole_origin):
    """Kills mutants: extraction, srcdoc, schema, manifest or watch projections leaking a tail (#2386)."""
    url = f"https://e.test/p?token=SECVAL7{tail}"
    tail_expected = _query_expected(whole_origin)
    html = f'<a href="{escape(url, quote=True)}">x</a>'
    extracted = extract(html.encode(), "text/html", url="https://e.test/")
    assert extracted.markdown == f"[x]({tail_expected})"
    assert [str(link) for link in extracted.links] == [_QUERY_MASKED]
    meta_html = (
        f'<html><head><link rel="canonical" href="{escape(url, quote=True)}">'
        f'<meta property="og:url" content="{escape(url, quote=True)}">'
        "</head><body>hi</body></html>"
    ).encode()
    metadata = extract(meta_html, "text/html", url="https://e.test/").metadata
    assert (metadata["canonical_url"], metadata["og_url"]) == (_QUERY_MASKED, tail_expected)
    form_html = (
        f'<form action="{escape(url, quote=True)}"></form><iframe src="{escape(url, quote=True)}"></iframe>'
    )
    forces = extract(form_html.encode(), "text/html", url="https://e.test/")
    assert (forces.forms[0]["action"], forces.frames[0]["src"]) == (tail_expected, tail_expected)
    schema = Schema(record=".record", fields=(FieldSpec("link", ".link", kind=FieldKind.LINK),))
    rec_html = f'<div class="record"><a class="link" href="{escape(url, quote=True)}">l</a></div>'
    assert extract_records(rec_html, schema, url="https://e.test/").records == ({"link": _QUERY_MASKED},)
    decision = PolicyDecision(url=url, verdict="denied", rule=PolicyRule.SCOPE)
    assert decision.url == tail_expected
    assert repr(decision) == (
        f"PolicyDecision(url={tail_expected!r}, verdict='denied', "
        "rule=<PolicyRule.SCOPE: 'scope'>, classification=None)"
    )
    assert decision.model_dump_json() == (
        f'{{"url":"{tail_expected}","verdict":"denied","rule":"scope","classification":null}}'
    )
    watch = WatchState(
        watch_id="w1",
        url=url,
        interval_seconds=60,
        next_check_at=1.0,
        created_at=0.0,
        updated_at=0.0,
    )
    assert watch.redacted_url() == tail_expected
    assert watch.model_dump()["url"] == tail_expected
    assert f"url={tail_expected!r}" in repr(watch)
    assert "SECVAL7" not in watch.model_dump_json()
    target = WebhookTarget(target=NormalizedUrl(f"https://e.test/hook?token=SECVAL7{tail}", policy=_POLICY))
    redacted = "https://e.test/[REDACTED]?token=[REDACTED]"
    assert target.redacted() == redacted
    assert str(target) == redacted
    assert repr(target) == f"WebhookTarget({redacted!r})"
    with pytest.raises(ValueError) as caught:
        WebhookTarget.admit(f"https://e.test/hook?token=SECVAL7{tail}", host_policy=_POLICY)
    assert str(caught.value) == _WEBHOOK_MESSAGE
    assert "SECVAL7" not in str(caught.value)


_SRCDOC_ROWS = (
    ("qmark", "?tail=SECVAL7", '<a href="https://e.test/p?token=[REDACTED]">l</a>', "same"),
    ("semi", ";tail=SECVAL7", '<a href="https://e.test/p?token=[REDACTED]">l</a>', "same"),
    (
        "quot",
        "&quot;&gt;SECVAL7&lt;/a&gt;",
        "[REDACTED]",
        '<a href="https://e.test/p?token=[REDACTED]">l</a>',
    ),
    ("dec34", "&#34;SECVAL7", "[REDACTED]", '<a href="https://e.test/[REDACTED]">l</a>'),
    ("hex22", "&#x22;SECVAL7", "[REDACTED]", '<a href="https://e.test/[REDACTED]">l</a>'),
    ("gt", "&gt;SECVAL7", '<a href="https://e.test/p?token=[REDACTED]">l</a>', "same"),
    (
        "amp",
        "&amp;SECVAL7",
        '<a href="https://e.test/[REDACTED]">l</a>',
        '<a href="https://e.test/p?token=[REDACTED]">l</a>',
    ),
)


@pytest.mark.parametrize(
    ("tail_id", "tail", "frame_expected", "schema_expected"), _SRCDOC_ROWS, ids=[r[0] for r in _SRCDOC_ROWS]
)
def test_srcdoc_and_schema_document_attributes_mask_entity_tails(
    tail_id, tail, frame_expected, schema_expected
):
    """Kills mutants: srcdoc and DOCUMENT_ATTRIBUTES leaking entity-encoded closing tails (#2386)."""
    if schema_expected == "same":
        schema_expected = frame_expected
    inner = f'<a href="https://e.test/p?token=SECVAL7{tail}">l</a>'
    html = f"<iframe srcdoc='{inner}'></iframe>".encode()
    result = extract(html, "text/html")
    assert result.frames[0]["srcdoc"] == frame_expected
    assert "SECVAL7" not in str(result.frames)
    schema = Schema(record=".record", fields=(FieldSpec("s", ".f", kind=FieldKind.ATTR, attribute="srcdoc"),))
    doc = f'<div class="record"><div class="f" srcdoc="{escape(inner, quote=True)}"></div></div>'
    assert extract_records(doc, schema).records == ({"s": schema_expected},)


@pytest.mark.parametrize(("tail_id", "tail", "whole_origin"), VALUE_TAILS, ids=[r[0] for r in VALUE_TAILS])
def test_masked_marker_followed_by_delimiter_or_entity_tail_fails_closed(tail_id, tail, whole_origin):
    """Kills mutants: marker-tail guard whitelisting ?, ;, & or an entity tail (#2386)."""
    marked = f"token=[REDACTED]{tail}"
    assert redact_urls_in_text(marked) == "[REDACTED]"
    assert mask_urls_for_display(marked) == "[REDACTED]"
    url = f"https://e.test/p?token=[REDACTED]{tail}"
    expected_url = _ORIGIN if whole_origin else _QUERY_MASKED
    for sink in (NameSink.LOG, NameSink.CALLER_VISIBLE):
        assert redact_url(url, sink=sink) == expected_url, (tail_id, sink)
    fragment = f"https://e.test/p#token=[REDACTED]{tail}"
    assert redact_url(fragment, keep_fragment=True) == "https://e.test/p#token=[REDACTED]"


def test_every_printable_character_after_a_marker_follows_the_tail_guard():
    """Kills mutant: `_allowed_after_marker` allowing any unconditional continuation char (#2386)."""
    for code in range(32, 127):
        char = chr(code)
        text = f"token=[REDACTED]{char}SECVAL7"
        if char == " ":
            expected_text = "token=[REDACTED] SECVAL7"
        elif char == "&":
            expected_text = "token=[REDACTED]&SECVAL7"
        else:
            expected_text = "[REDACTED]"
        assert redact_urls_in_text(text) == expected_text, char
        assert mask_urls_for_display(text) == expected_text, char
        url = f"https://e.test/p?token=[REDACTED]{char}SECVAL7"
        expected_url = (
            "https://e.test/p?token=[REDACTED]&SECVAL7"
            if char == "&"
            else "https://e.test/p?token=[REDACTED]"
        )
        assert redact_url(url) == expected_url, char


def test_base_vs_head_subdelimiter_regressions_stay_masked():
    """Base masked ? in redact_url and ; in text doors; the round-5 head regressed both (#2386)."""
    qmark = "https://e.test/p?token=SECVAL7?tail=SECVAL7"
    semi = "https://e.test/p?token=SECVAL7;tail=SECVAL7"
    assert redact_url(qmark) == _QUERY_MASKED
    assert redact_url(semi) == _QUERY_MASKED
    assert redact_urls_in_text(semi) == _QUERY_MASKED
    assert mask_urls_for_display(semi) == _QUERY_MASKED


@pytest.mark.parametrize("name", ["design%2", "bypass%zz", "shipping%2"])
def test_benign_malformed_percent_names_stay_quiet(name):
    """Pinned quiet set: the narrowed malformed-percent containment does not mask benign names."""
    assert is_secret_name(name, sink=NameSink.LOG) is False
    assert is_secret_name(name, sink=NameSink.CALLER_VISIBLE) is False
    assert is_secret_name("%", sink=NameSink.LOG) is False
    assert is_secret_name("%", sink=NameSink.CALLER_VISIBLE) is False
    assert secret_query_parameter(name) is None
    url = f"https://e.test/p?{name}"
    assert redact_url(url) == url
    assert redact_urls_in_text(url) == url
    assert mask_urls_for_display(url) == url
    assert NormalizedUrl(f"{url}=1", policy=_POLICY).raw == f"{url}=1"
    target = WebhookTarget.admit(f"https://example.com/hook?{name}", host_policy=_POLICY)
    assert target.delivery_url() == f"https://example.com/hook?{name}"


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("https://e.test/p?token=SECVAL7?tail=SECVAL7", _QUERY_MASKED),
        ("https://e.test/p?token=SECVAL7&amp;SECVAL7", _QUERY_MASKED),
        ("https://e.test/p?zipcode=90210", "https://e.test/p?zipcode=90210"),
        ("mailto:user@example.com?token=SECVAL7", "<unparseable-url>"),
        ("/relative?token=SECVAL7", "<unparseable-url>"),
    ],
)
def test_policy_decision_masks_at_construction_across_every_projection(raw_url, expected):
    """P2-4 contract: masked at construction; opaque/non-absolute URLs fail closed (#2386)."""
    decision = PolicyDecision(url=raw_url, verdict="denied", rule=PolicyRule.SCOPE)
    assert decision.url == expected
    assert repr(decision) == (
        f"PolicyDecision(url={expected!r}, verdict='denied', "
        "rule=<PolicyRule.SCOPE: 'scope'>, classification=None)"
    )
    assert (
        str(decision)
        == f"url={expected!r} verdict='denied' rule=<PolicyRule.SCOPE: 'scope'> classification=None"
    )
    assert decision.model_dump()["url"] == expected
    assert decision.model_dump_json() == (
        f'{{"url":"{expected}","verdict":"denied","rule":"scope","classification":null}}'
    )
    assert PolicyDecision.model_validate_json(decision.model_dump_json()) == decision
    assert "SECVAL7" not in repr(decision) + str(decision) + decision.model_dump_json()


def test_semicolonless_named_entity_tails_fail_closed():
    """Kills mutants: legacy named entities without `;` slipping past the entity-stem guard (#2386)."""
    for tail in ("&quotSECVAL7", "&gtSECVAL7", "&ampSECVAL7", "&ltSECVAL7", "&aposSECVAL7"):
        marked = f"token=[REDACTED]{tail}"
        assert redact_urls_in_text(marked) == "[REDACTED]", tail
        assert mask_urls_for_display(marked) == "[REDACTED]", tail
        assert redact_url(f"https://e.test/p?{marked}") == _ORIGIN, tail
        assert redact_url(f"https://e.test/p?token=SECVAL7{tail}") == _ORIGIN, tail
        assert redact_urls_in_text(f"token=SECVAL7{tail}") == "[REDACTED]", tail


def test_control_character_after_a_secret_value_fails_closed():
    """Kills mutant: a control char inside a secret value truncating its masked extent (#2386)."""
    url = "https://e.test/p?token=SECVAL7\x01SECVAL7"
    assert redact_url(url) == _QUERY_MASKED
    assert redact_urls_in_text(url) == "[REDACTED]"
    assert mask_urls_for_display(url) == "[REDACTED]"
    assert redact_urls_in_text("token=SECVAL7\x01SECVAL7") == "[REDACTED]"


def test_marker_tail_rejects_malformed_next_pairs():
    """Kills mutants: clean-continuation control, empty-name, or double-`=` branches (#2386)."""
    for tail in ("&\x01SECVAL7", "&=xSECVAL7", "&x=1=2SECVAL7"):
        marked = f"token=[REDACTED]{tail}"
        assert redact_urls_in_text(marked) == "[REDACTED]", tail
        assert mask_urls_for_display(marked) == "[REDACTED]", tail


def test_query_door_preserves_a_leading_raw_separator_in_the_name():
    """Kills mutant: `_SEPARATORS` splitting a raw leading ?/# out of a parameter name (#2386)."""
    assert secret_query_parameter("?token=SECVAL7") == "?token"
    assert secret_query_parameter("#token=SECVAL7") == "#token"


def test_policy_decision_log_stores_only_masked_urls():
    """P2-4: the accumulator cannot retain a raw secret through record() (#2386)."""
    decision_log = PolicyDecisionLog()
    decision_log.record("https://e.test/p?token=SECVAL7?tail=SECVAL7", PolicyRule.SCOPE)
    manifest = decision_log.manifest()
    assert manifest.decisions[0].url == _QUERY_MASKED
    assert "SECVAL7" not in manifest.model_dump_json()
