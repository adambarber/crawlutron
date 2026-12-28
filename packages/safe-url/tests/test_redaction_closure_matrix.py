"""Wrapper, split-name and sentence-colon closure rows through the public text doors."""

from __future__ import annotations

import pytest

from safe_url.secret_name_opinion import NameSink
from safe_url.text_delimiters import DELIMITERS
from safe_url.url_redaction import (
    mask_urls_for_display,
    redact_url,
    redact_urls_in_text,
)

_CANARY = "S3CR3TXYZ"
_SINKS = (NameSink.LOG, NameSink.CALLER_VISIBLE)
_MALFORMED_CORES = (
    "https://host:badport/x",
    "https://token:S3CR3TXYZ/x",
    "https://host:badport/p/token:SECRET",
    "/p/token:SECRET",
    "/p/(token:SECRET",
    "#token:SECRET",
    "//token:SECRET/x",
    "https://host%28token/x",
    "https://token%40host/x",
)


def _doors(value: str, *, keep_fragment: bool = True) -> tuple[str, str]:
    shown = [
        redact_urls_in_text(value, keep_fragment=keep_fragment, escape_controls=False),
        mask_urls_for_display(value, keep_fragment=keep_fragment),
    ]
    return (shown[0], shown[1])


@pytest.mark.parametrize("row", DELIMITERS, ids=[row.kind.value for row in DELIMITERS])
def test_every_wrapper_around_every_malformed_core_masks_exact_both_doors(row) -> None:
    """All 19 DELIMITERS wrappers × malformed cores mask with exact suffix bytes."""
    from safe_url.url_redaction import credential_finding

    for core in _MALFORMED_CORES:
        for suffix in ("", ":", "."):
            text = f"{row.opener}{core}{row.closer}{suffix}"
            expected = "[REDACTED]" + suffix
            for door in _doors(text):
                assert door == expected, (text, door)
                assert _CANARY not in door and "SECRET" not in door
            for sink in _SINKS:
                url_out = redact_url(text, keep_fragment=True, sink=sink)
                assert _CANARY not in url_out and "SECRET" not in url_out
                assert url_out == "<unparseable-url>" or "[REDACTED]" in url_out, (text, sink)
            assert credential_finding(text) is not None, text


# Representative delimiter subset: every quote mode plus a spread of stack wrappers.
# Full 19-wrapper coverage lives in test_every_wrapper_around_every_malformed_core.
_SPLIT_DELIMITERS = DELIMITERS[:14]
_SPLIT_TAIL_DELIMITERS = DELIMITERS[14:]
_MAIN_SPLIT_SHAPES = (
    "opener-equals",
    "opener-colon",
    "matched",
    "closer-colon",
    "closer-equals",
    "json-opener",
    "json-closer",
)
_TAIL_SPLIT_SHAPES = ("opener-colon-tail", "closer-colon-tail", "matched-tail", "json-opener-tail")


def _split_shape_value(shape: str, inserted: str, closer: str, matched: str) -> str:
    values = {
        "opener-equals": f"{inserted}=S3CR3TXYZ",
        "opener-colon": f"{inserted}:S3CR3TXYZ",
        "matched": f"{matched}:S3CR3TXYZ",
        "closer-colon": f"{closer}:S3CR3TXYZ",
        "closer-equals": f"{closer}=S3CR3TXYZ",
        "json-opener": '{"' + inserted + '":"S3CR3TXYZ"}',
        "json-closer": '{"' + closer + '":"S3CR3TXYZ"}',
        "opener-colon-tail": f"{inserted}:S3CR3TXYZ",
        "closer-colon-tail": f"{closer}:S3CR3TXYZ",
        "matched-tail": f"{matched}:S3CR3TXYZ",
        "json-opener-tail": '{"' + inserted + '":"S3CR3TXYZ"}',
    }
    return values[shape]


def _split_rows() -> list[tuple[str, str]]:
    collected: list[tuple[str, str]] = []
    specs = ((_SPLIT_DELIMITERS, ("token", "password"), False), (_SPLIT_TAIL_DELIMITERS, ("token",), True))
    for wrappers, names, tail in specs:
        shapes = _TAIL_SPLIT_SHAPES if tail else _MAIN_SPLIT_SHAPES
        for wrapper in wrappers:
            for name in names:
                indices = [len(name) - 1] if tail else sorted({1, len(name) - 1})
                for index in indices:
                    head, tail_name = name[:index], name[index:]
                    inserted = f"{head}{wrapper.opener}{tail_name}"
                    closer = f"{head}{wrapper.closer}{tail_name}"
                    matched = f"{head}{wrapper.opener}{tail_name}{wrapper.closer}"
                    for shape in shapes:
                        collected.append((_split_shape_value(shape, inserted, closer, matched), shape))
    return collected


@pytest.mark.parametrize(("text", "shape"), _split_rows())
def test_split_name_roster_derived_from_delimiters_masks_both_doors(text: str, shape: str) -> None:
    """Token/password split at every boundary by opener/matched/unmatched closer/JSON."""
    for door in _doors(text):
        assert _CANARY not in door and "SECRET" not in door, (shape, text, door)
        assert door == "[REDACTED]", (shape, text, door)


@pytest.mark.parametrize(
    "text",
    (
        "(https://token:S3CR3TXYZ/x)",
        "pa(ssword=S3CR3TXYZ",
        "to(ken:S3CR3TXYZ",
        "pa[ssword=S3CR3TXYZ",
        "to)ken:S3CR3TXYZ",
        '{"pa(ssword":"S3CR3TXYZ"}',
        '{"to(ken":"S3CR3TXYZ"}',
        "\u201cpa(ssword=S3CR3TXYZ",
    ),
)
def test_unresolved_and_split_name_shapes_mask_whole_both_doors(text: str) -> None:
    """UNRESOLVED and split-name shapes mask whole through both text doors."""
    for door in _doors(text):
        assert door == "[REDACTED]", (text, door)


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        ("https://e.test/token:SECRET: prose\nnext", "[REDACTED]: prose\nnext"),
        ("/p/token:SECRET: prose\nnext", "[REDACTED]: prose\nnext"),
        ("'https://e.test/token:SECRET': prose\nnext", "[REDACTED]: prose\nnext"),
        ('"https://e.test/token:SECRET": prose\nnext', "[REDACTED]: prose\nnext"),
        ("https://e.test/token:SECRET: prose", "[REDACTED]: prose"),
        ("/p/token:SECRET: prose", "[REDACTED]: prose"),
        ("/nonexistent/p;token=SECRETVAL: policy files", "[REDACTED]: policy files"),
        ("/nonexistent/p%3Btoken%3DSECRETVAL: policy files", "[REDACTED]: policy files"),
        ("https://e.test/p?q=token: VALUE", "[REDACTED]"),
        ("https://e.test/p?q=token:", "[REDACTED]"),
        ("https://e.test/p?q=token:;", "[REDACTED]"),
        ("https://e.test/p?q=token:.", "[REDACTED]"),
        ("https://e.test/p?q=token:)", "[REDACTED]"),
        ("token: VALUE", "[REDACTED]"),
        ("token:\nSECRET", "[REDACTED]\nSECRET"),
        ("?q=token: VALUE", "[REDACTED]"),
        ("?q=token:", "[REDACTED]"),
        ("https://e.test/p?q=token:; VALUE next", "[REDACTED] VALUE next"),
        ("https://e.test/p?q=token:. VALUE next", "[REDACTED] VALUE next"),
    ),
)
def test_sentence_colon_open_pair_and_generic_prose_rows(text: str, expected: str) -> None:
    """Exact sentence-colon preservation and preserved open-pair consumption rows."""
    for door in _doors(text):
        assert door == expected, (text, door)


@pytest.mark.parametrize(
    "text",
    (
        "?q=()",
        "?q=hello:",
        "hello)",
        "page: ()",
        "note: hello",
        "ValueError:",
        "prefix matched: ()",
        '"https://e.test/token" = 5',
        "(https://e.test/token) = 5",
        "(https://e.test/p?q=hello)",
        "https://@host/x",
        "https://e.test/p?q=hello:",
        "https://e.test/p?q=hello",
        "./:",
    ),
)
def test_quiet_class_closure_rows_are_byte_identical_both_doors(text: str) -> None:
    """Quiet rows stay byte-identical through both text doors."""
    for door in _doors(text):
        assert door == text, (text, door)


@pytest.mark.parametrize("row", DELIMITERS, ids=[row.kind.value for row in DELIMITERS])
def test_matched_quiet_wrappers_all_nineteen_are_byte_identical(row) -> None:
    """Every matched quiet wrapper keeps every byte through both text doors."""
    text = f"{row.opener}https://e.test/p?q=hello{row.closer}"
    for door in _doors(text):
        assert door == text, (text, door)


@pytest.mark.parametrize("text", ("(https://e.test/p?q=hello",))
def test_unmatched_benign_wrappers_are_accepted_overmask_residual(text: str) -> None:
    """Unmatched wrappers around a URL are accepted overmask residuals, never quiet rows."""
    for door in _doors(text):
        assert door == "[REDACTED]", (text, door)


@pytest.mark.parametrize(
    "text", tuple("hello" + row.closer for row in DELIMITERS if row.closer != row.opener)
)
def test_every_lone_asymmetric_closer_stays_quiet(text: str) -> None:
    """Lone asymmetric closing delimiters remain inert and quiet."""
    for door in _doors(text):
        assert door == text, (text, door)
