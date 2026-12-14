"""At most one whole governed tree may stay exempt from the duplication gate."""

from __future__ import annotations

import pytest

from scripts import _jscpd_pair_resolution as res
from utils.paths import python_bearing_roots

#: Whole governed trees the sanctioned table still exempts: the pin is the single
#: authority (an equality, not a ceiling), and it reaches 0 with the row deletion.
WHOLE_ROOT_EXEMPTIONS = 1


#: The house-style decoration a glob may carry; stripped until one segment is left.
_LEADING = ("./", "/", "**/")
_TRAILING = ("/**/*", "/**", "/*", "/")


def _strip_decoration(glob: str) -> str:
    """Peel the leading and trailing glob decoration off a table row."""
    name = glob.strip()
    peeled = True
    while peeled:
        peeled = False
        for prefix in _LEADING:
            if name.startswith(prefix):
                name, peeled = name[len(prefix) :], True
        for suffix in _TRAILING:
            if name.endswith(suffix):
                name, peeled = name[: -len(suffix)], True
    return name


def _whole_root_of(glob: str) -> str | None:
    """The governed root a whole-tree glob blinds, or None for a slice-shaped glob.

    The script's whole-tree predicate refuses a glob that hides every root; this one refuses
    a glob that blinds exactly one governed root, so the two cannot diverge into one door.
    """
    name = _strip_decoration(glob)
    return name if name in set(python_bearing_roots()) else None


def _whole_root_exemptions(table: dict[str, tuple[str, int]]) -> list[str]:
    """Sanctioned globs that can hide an entire python-bearing root, not a slice of one."""
    return sorted(glob for glob in table if _whole_root_of(glob) is not None)


def _assert_the_exempt_roots(table: dict[str, tuple[str, int]]) -> None:
    roots: dict[str, str] = {}
    for glob in table:
        root = _whole_root_of(glob)
        if root is not None:
            roots[glob] = root
    exempted = sorted(roots)
    assert len(exempted) == WHOLE_ROOT_EXEMPTIONS, (
        f"{len(exempted)} whole governed roots exempted by rows {exempted} "
        f"(roots {sorted(set(roots.values()))}), pinned at {WHOLE_ROOT_EXEMPTIONS}; "
        "lower the pin with the deletion, never widen the table"
    )


_WHOLE_ROOT_ROWS = [
    "scripts",
    "scripts/",
    "scripts/**",
    "scripts/*",
    "scripts/**/*",
    "**/scripts/**",
    "./scripts/",
    "/scripts/**",
]


@pytest.mark.parametrize("row", _WHOLE_ROOT_ROWS)
def test_a_whole_root_row_in_any_house_style_is_named(row: str) -> None:
    """Kills mutants: a guard matching only a bare root, only the trailing ``/**`` form,
    only the leading ``**/`` form, or only the ``./`` and ``/`` spellings.
    """
    widened = dict(res.IGNORE_RULES) | {row: ("moving boilerplate out", 40)}

    with pytest.raises(AssertionError) as refused:
        _assert_the_exempt_roots(widened)

    message = refused.value.args[0]
    assert row in message, message
    assert _whole_root_exemptions(widened) == sorted(["tests/**", row]), "the second root is counted"


_SLICE_ROWS = [
    "**/packages/core/src/crawlutron/storage/migrations/**",
    "scripts/blah/*.py",
    "apps/service/**/handlers.py",
]


@pytest.mark.parametrize("row", _SLICE_ROWS)
def test_a_slice_row_is_not_mistaken_for_a_whole_root(row: str) -> None:
    """Kills mutants: a normaliser that keeps only the first path segment, reading every
    slice row whose head is a governed root as a whole-root row.
    """
    widened = dict(res.IGNORE_RULES) | {row: ("a slice, not a tree", 1)}

    _assert_the_exempt_roots(widened)
    assert _whole_root_exemptions(widened) == ["tests/**"]


def test_only_one_whole_governed_root_is_exempt_from_the_duplication_gate() -> None:
    """A gate's ignore set may exempt a whole governed tree only as the measured residual.

    Mutant killed: adding `scripts/**` (or any second whole-root row) to `IGNORE_RULES`,
    which every other row here accepts because the config and the table agree.
    """
    _assert_the_exempt_roots(res.IGNORE_RULES)
    assert _whole_root_exemptions(res.IGNORE_RULES) == ["tests/**"]


def test_the_pin_is_the_single_authority_in_both_directions() -> None:
    """Kills mutants: a ceiling check (`len <= pin`) that passes a missing row, and a
    literal equality that would speak before the pin does.
    """
    fewer = {glob: row for glob, row in res.IGNORE_RULES.items() if glob != "tests/**"}

    with pytest.raises(AssertionError) as refused:
        _assert_the_exempt_roots(fewer)

    assert f"pinned at {WHOLE_ROOT_EXEMPTIONS}" in str(refused.value.args[0])
