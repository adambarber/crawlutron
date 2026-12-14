"""The labeler config is a render of the manifest, and every rendered regex is V8-safe."""

from __future__ import annotations

import re

import pytest
import yaml

from scripts.labels_manifest import allow, load_config
from scripts.labels_render import LABELER, labeler_pattern, render_labeler, unportable_reason
from tests._walk_primitives import read_file_text


def _rendered() -> dict[str, list[str]]:
    """The committed labeler config as the action reads it: label to regex entries."""
    document = yaml.safe_load(read_file_text(LABELER))
    assert isinstance(document, dict)
    return {str(label): [str(entry) for entry in entries] for label, entries in document.items()}


def test_the_committed_labeler_config_is_the_render_of_the_manifest() -> None:
    """Kills a hand-edited labeler.yml, or a manifest edit that forgot its render."""
    assert read_file_text(LABELER) == render_labeler(load_config())


def test_every_rendered_label_is_in_the_allow_list() -> None:
    """Kills a render that emits a label the repository cannot own."""
    assert set(_rendered()) <= allow(load_config())


def test_every_rendered_label_has_exactly_one_entry() -> None:
    """The action ANDs a label's entries, so a second entry is a silent conjunction."""
    for label, entries in _rendered().items():
        assert len(entries) == 1, f"{label} carries {len(entries)} entries"


def test_severity_is_never_rendered() -> None:
    """The prose table refuses severity; the render proves no severity label escaped."""
    assert not [label for label in _rendered() if label.startswith("severity:")]


def test_every_rendered_entry_is_the_case_insensitive_delimited_form() -> None:
    """Kills a bare entry: the action matches case-sensitively without the `i` flag."""
    for label, entries in _rendered().items():
        assert entries[0].startswith("/") and entries[0].endswith("/i"), f"{label}: {entries[0]}"


UNPORTABLE = [
    (r"(?P<name>x)", "named group"),
    (r"(?P=name)", "backreference"),
    (r"(?<=x)y", "lookbehind"),
    (r"(?<!x)y", "lookbehind"),
    (r"x\Ky", r"\K"),
    (r"(?i)x", "inline flags"),
    (r"(?>x)", "atomic"),
    (r"(?#note)", "comment"),
    (r"x++", "possessive"),
    (r"\Ax", "anchor"),
    (r"\Z", "anchor"),
    (r"\z", "anchor"),
    (r"\G", "anchor"),
    (r"\p{L}", "unicode property"),
    (r"\P{L}", "unicode property"),
    (r"(?(1)a|b)", "conditional"),
]


@pytest.mark.parametrize(("pattern", "reason"), UNPORTABLE)
def test_a_python_only_construct_is_refused_by_name(pattern: str, reason: str) -> None:
    """Kills a detector narrower than its name: each banned shape gets its own row."""
    found = unportable_reason(pattern)
    assert found is not None
    assert reason in found


def test_a_portable_pattern_has_no_reason() -> None:
    """Kills a detector that reds ordinary alternation, classes and anchors."""
    assert unportable_reason(r"(?:\bpackages/rest(?:/|\b)|\bapi\b)") is None


def test_a_delimited_entry_runs_its_body_not_its_slashes() -> None:
    """Kills a reader that hands the flags and delimiters to the subset check."""
    assert labeler_pattern("/\\bapi\\b/i") == r"\bapi\b"
    assert labeler_pattern(r"\bapi\b") == r"\bapi\b"


def test_the_shipped_labeler_config_is_portable() -> None:
    """The action runs V8 RegExp; a Python-only construct would fail at event time."""
    for label, entries in _rendered().items():
        for entry in entries:
            assert unportable_reason(labeler_pattern(entry)) is None, f"{label}: {entry}"


NEGATED = [
    (
        "area:orchestration",
        "stateless-surface rule NOT violated (auth infra, not caller frontier).",
        "the frontier batch reloads the queue",
    ),
    (
        "area:auth-keys",
        "The PBKDF2-raise half is OUT OF SCOPE (owner policy).",
        "The PBKDF2 iterations are 210k.",
    ),
    ("area:orchestration", "does nothing for the frontier", "the frontier batch reloads"),
    ("area:orchestration", "isn\u2019t about the frontier", "the frontier batch reloads"),
]


@pytest.mark.parametrize(("label", "quiet", "loud"), NEGATED, ids=[row[0] for row in NEGATED])
def test_a_negated_mention_never_tags_at_event_time(label: str, quiet: str, loud: str) -> None:
    """The action has no lookbehind, so the rendered guard must exclude the negation itself."""
    pattern = labeler_pattern(_rendered()[label][0])
    assert re.search(pattern, quiet, re.IGNORECASE) is None
    assert re.search(pattern, loud, re.IGNORECASE) is not None, "the guard must not red the affirmed line"
