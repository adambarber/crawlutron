"""The console mask: a credential span on one line, redacted in one forward pass.

Every row here reads a behaviour of ``crawlutron.console`` on text a hostile service can
choose, so the module is kept apart from the parser/connection door beside it.
"""

from __future__ import annotations

import random

import pytest

from crawlutron.console import masked_text, redacted_text, without_userinfo
from safe_url.secret_name_opinion import NameSink
from tests._mask_oracle import legacy_masked_text
from tests._probe_counters import ProbedText


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("http://user:secret@host:bad", "http://host:bad"),
        ("//user:secret@host:abc", "//host:abc"),
        ("user:secret@host:abc", "host:abc"),
        ("http://host:abc#frag@user:secret", "http://host:abc#frag@user:secret"),
        ("//host:abc#frag@user:secret", "//host:abc#frag@user:secret"),
        ("http://host:8765", "http://host:8765"),
    ],
)
def test_without_userinfo_strips_only_the_authority(text, expected):
    """The authority ends at /?#: a credential-looking fragment is not userinfo."""
    assert without_userinfo(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("user:secret @host", "[REDACTED]@host"),
        ("user:sec ret @host", "[REDACTED]@host"),
        ("user:secret  @host", "[REDACTED]@host"),
        ("user:secret: @host.com", "[REDACTED]@host.com"),
        ("user:secret:\t@host", "[REDACTED]@host"),
        ("user:secret:\u00a0@host", "[REDACTED]@host"),
        ("@evil.com", "[REDACTED]@evil.com"),
        ("@user", "@user"),
        ("note: @user", "note: @user"),
        ("note: user@example.com", "[REDACTED]@example.com"),
        ("http://host/@user", "http://host/@user"),
    ],
)
def test_masked_text_masks_the_whole_authority_and_leaves_prose(text, expected):
    """The span, not the word, is the unit: a split credential masks fully, prose stays."""
    assert masked_text(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("user:[REDACTED]@host", "[REDACTED]@host"),
        ("SECRETUSER:[REDACTED]@www.example.com", "[REDACTED]@www.example.com"),
    ],
)
def test_a_partial_marker_before_an_at_sign_still_masks_the_username(text, expected):
    """Kills mutant: a pre-masked marker must never excuse the username before it."""
    assert masked_text(text) == expected


#: Bodies that pin each branch the mask has: prose '@', a stop, a marker, a credential.
_MASK_AGREEMENT_ROWS = (
    "",
    "@",
    "@@",
    "a@b",
    "@a@b",
    "a@b:c@d",
    "a:b@c:d@e:f@",
    "a://@b@c",
    "//@//@",
    "?@#@",
    "a b@c d@e",
    "user:secret@host",
    "http://user:secret@host/path",
    "https://a:b@host:8443/x?y@z",
    "prose @user",
    "email me: bob@example.com",
    "a:/b@c",
    "x:y/z@host q:r@host2",
    "u:se/cret@host",
    "user:sec ret@host",
    "a@b:c@d x:y@z",
    "c# [b\t.\x00\x00.\t:\t a@@c?]",
    "\u00fc#\t\n\x00\n ?\u4e2d?/...a.]\u00fc:c:\t\u00fc@b[\x00:@\u00fc",
    "user:\u00fcn\u00efc\u00f6de@host",
    "[::1]:80@x",
)

#: Two corpora: one prose-shaped, one where every character fights for the same span.
_MASK_ALPHABETS = ("abc@:/.?#[] \n\x00\t\u00fc\u4e2d", "@@::/ \t.a[b]")


def _seeded_texts(alphabet: str, seed: int, count: int) -> list[str]:
    """``count`` pseudo-random strings over ``alphabet`` with a pinned seed."""
    generator = random.Random(seed)
    return [
        "".join(generator.choice(alphabet) for _ in range(generator.randrange(0, 90))) for _ in range(count)
    ]


@pytest.mark.parametrize("alphabet", _MASK_ALPHABETS)
def test_the_one_pass_mask_agrees_with_the_frozen_algorithm(alphabet):
    """Randomized equivalence against the pre-rewrite algorithm, a second source.

    Killer mutant: a mask keeping a whitespace position it just removed (``spaces`` not
    popped), or an emitted mask left standing when a later '@' masks a wider span.
    """
    rows = list(_MASK_AGREEMENT_ROWS) + _seeded_texts(alphabet, seed=20261213, count=1500)
    mismatched = [text for text in rows if masked_text(text) != legacy_masked_text(text)]
    assert not mismatched, [(text, masked_text(text), legacy_masked_text(text)) for text in mismatched[:5]]
    assert any("[" in masked_text(text) for text in rows), "the corpus exercises no mask at all"


#: The probe input is non-masking: every '@' is a prose handle, so the old prefix re-scan
#: dominated and the measurement is about the algorithm, not about credential shapes.
def _many_at(length: int) -> str:
    """A ``length``-character text whose '@' are all prose handles, never a mask."""
    return (" @x" * (length // 3 + 1))[:length]


def _probe_counts(length: int) -> tuple[int, int]:
    """``(calls, characters read)`` for one mask of a ``length``-character many-'@' text."""
    text = ProbedText(_many_at(length))
    masked_text(text)
    return len(text.probes), sum(text.probes)


@pytest.mark.parametrize(
    "text",
    [
        "https://user:secret@host/p?token=SECRET",
        "see user:secret@host?token=CANARY: done",
        "notaurl?next=%253Ftoken%253DSECRETVAL",
        "notaurl?token=[REDACTED]&q=hello",
    ],
)
@pytest.mark.parametrize("sink", [NameSink.LOG, NameSink.CALLER_VISIBLE])
def test_redacted_text_is_idempotent_for_both_sinks(text, sink):
    """Kills mutant: a second seam pass re-masks markers or changes a masked component."""
    once = redacted_text(text, sink=sink)
    assert redacted_text(once, sink=sink) == once


def test_redacted_text_takes_an_explicit_sink_and_preserve_controls_flag():
    """Kills mutant: a single hidden vocabulary over-masks caller-visible code/zipcode."""
    text = "notaurl?code=CANARY&zipcode=90210&token=SECRET"
    assert redacted_text(text) == "notaurl?code=[REDACTED]&zipcode=[REDACTED]&token=[REDACTED]"
    assert redacted_text(text, sink=NameSink.CALLER_VISIBLE) == (
        "notaurl?code=CANARY&zipcode=90210&token=[REDACTED]"
    )
    line = "line\nnotaurl?token=SECRET"
    assert redacted_text(line) == "line\\nnotaurl?token=[REDACTED]"
    assert redacted_text(line, preserve_controls=True) == "line\nnotaurl?token=[REDACTED]"


def test_the_mask_reads_each_character_a_bounded_number_of_times():
    """The mask is one forward pass: probes grow with the text, never with its square.

    Killer mutant: recomputing the authority span from index 0 for each '@' (the old
    ``_span_start``), which measures ~200 probe calls per character here, not ~2.
    """
    bounds = {length: _probe_counts(length) for length in (600, 1200, 2400, 4800)}
    assert all(calls and total for calls, total in bounds.values()), bounds
    over_budget = {length: counts for length, counts in bounds.items() if max(counts) > 8 * length}
    assert not over_budget, over_budget


#: A credential-dense corpus: one mask per 16 characters, so the mask count scales with
#: the text and any per-'@' re-scan is multiplied by it rather than hidden by rarity.
def _credential_dense(length: int) -> str:
    """A ``length``-character text that masks once per 16 characters."""
    return ("user:secret@host " * (length // 16 + 1))[:length]


def _dense_probe_counts(length: int) -> tuple[int, int]:
    """``(calls, characters read)`` for one pass over a ``length``-character masked text."""
    text = ProbedText(_credential_dense(length))
    masked_text(text)
    return len(text.probes), sum(text.probes)


def test_a_credential_dense_text_is_read_a_bounded_number_of_times():
    """Masks on every row still cost ~2 reads per character, so nothing re-scans them.

    Killer mutant: recomputing the authority span from index 0 for each '@' with masks
    present, which measures 9.4 -> 71.6 probe calls per character here, not ~2.
    """
    bounds = {length: _dense_probe_counts(length) for length in (300, 600, 1200, 2400)}
    assert all(calls and total for calls, total in bounds.values()), bounds
    over_budget = {length: counts for length, counts in bounds.items() if max(counts) > 3 * length}
    assert not over_budget, over_budget
