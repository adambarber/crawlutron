"""The zero-suppression law: the tree carries NO inline suppressor, anywhere."""

from __future__ import annotations

import pathlib
import re
import tokenize

import pytest

from tests._walk_primitives import scan_findings

#: One row per tool grammar that hides a suppression; the count pin below forces a new one in.
#: A row matches only the FIRST token after the hash, so prose about a directive is quiet.
_DIRECTIVES: tuple[str, ...] = (
    r"noqa",
    r"ruff:\s*noqa",
    r"flake8:\s*noqa",
    r"type:\s*ignore",
    r"pyright:\s*ignore",
    r"basedpyright:\s*ignore",
    r"mypy:\s*ignore-errors",
    r"pragma:\s*no\s*cover",
    r"fmt:\s*off",
    r"fmt:\s*on",
    r"isort:\s*skip",
    r"vulture:\s*ignore",
    r"pylint:\s*disable=",
    r"nosec",
)

_DIRECTIVE = re.compile(r"\A#\s*(?:" + "|".join(_DIRECTIVES) + r")")

#: Independent exact-order pin: each dialect with the tool family that owns it.
_PINNED_DIRECTIVE_TOOLS: dict[str, str] = {
    r"noqa": "flake8/ruff",
    r"ruff:\s*noqa": "ruff",
    r"flake8:\s*noqa": "flake8",
    r"type:\s*ignore": "mypy",
    r"pyright:\s*ignore": "pyright",
    r"basedpyright:\s*ignore": "basedpyright",
    r"mypy:\s*ignore-errors": "mypy",
    r"pragma:\s*no\s*cover": "coverage",
    r"fmt:\s*off": "clang-format",
    r"fmt:\s*on": "clang-format",
    r"isort:\s*skip": "isort",
    r"vulture:\s*ignore": "vulture",
    r"pylint:\s*disable=": "pylint",
    r"nosec": "bandit",
}

_PARSE_FAILURE = (tokenize.TokenError, SyntaxError, IndentationError)


def _comment_lines(path: pathlib.Path) -> list[tuple[int, str]] | None:
    """Every (line number, comment text); None when the file does not parse."""
    with path.open("rb") as stream:
        try:
            tokens = list(tokenize.tokenize(stream.readline))
        except _PARSE_FAILURE:
            return None
    return [(token.start[0], token.string) for token in tokens if token.type == tokenize.COMMENT]


def _suppression_findings(path: pathlib.Path) -> list[tuple[int, str]]:
    """Directive-bearing comments as (line, text); a file that will not parse is one too."""
    comments = _comment_lines(path)
    if comments is None:
        return [(1, "unparseable")]
    return [(line, comment) for line, comment in comments if _DIRECTIVE.search(comment)]


def test_no_inline_suppression_anywhere() -> None:
    """One loop reports every file:line suppressor, so no failure hides another."""
    failures = scan_findings(_suppression_findings)
    assert not failures, "inline suppression banned by the zero-suppressor law:\n" + "\n".join(failures)


#: One planted real comment per suppressor dialect, independent of the detector's table.
_PLANTED: tuple[str, ...] = (
    "# noqa",
    "# noqa: E501",
    "# ruff: noqa",
    "# flake8: noqa",
    "# type: ignore[misc]",
    "# pyright: ignore[reportMissingImports]",
    "# basedpyright: ignore",
    "# mypy: ignore-errors",
    "# pragma: no cover",
    "# fmt: off",
    "# fmt: on",
    "# isort: skip",
    "# vulture: ignore",
    "# pylint: disable=unused-import",
    "# nosec",
)


def test_the_directive_table_carries_every_known_dialect() -> None:
    """The pinned table: a tool added without a row is the escape this ticket closed."""
    assert len(_DIRECTIVES) == 14
    assert _DIRECTIVES == tuple(_PINNED_DIRECTIVE_TOOLS)


@pytest.mark.parametrize("comment", _PLANTED)
def test_every_suppressor_dialect_is_reported(tmp_path: pathlib.Path, comment: str) -> None:
    """Kills the mutant that recognises only `noqa` and `type: ignore`."""
    planted = tmp_path / "planted.py"
    planted.write_text(f"x = 1  {comment}\n")
    assert _suppression_findings(planted) == [(1, comment)]


@pytest.mark.parametrize(
    "source",
    [
        "# we must never write # noqa here\n",
        "# a bare `type: ignore` only ever hides a real error\n",
        "# never add a `# pragma: no cover` to dodge an uncovered line\n",
        "# see `nosec` for the bandit shape the tree refuses\n",
    ],
)
def test_prose_mentioning_a_directive_is_quiet(tmp_path: pathlib.Path, source: str) -> None:
    """Anchoring to the first token after the hash keeps explanations quiet."""
    planted = tmp_path / "prose.py"
    planted.write_text(source)
    assert _suppression_findings(planted) == []


def test_a_directive_inside_a_string_literal_is_quiet(tmp_path: pathlib.Path) -> None:
    """`tokenize` emits COMMENT outside strings only, so fixture data is quiet for free."""
    planted = tmp_path / "fixture.py"
    planted.write_text('SPELLINGS = ["# noqa", "# ruff: noqa", "# pragma: no cover"]\n')
    assert _suppression_findings(planted) == []


def test_an_unparseable_file_reports_unparseable(tmp_path: pathlib.Path) -> None:
    """A parse failure hides every comment in the file, so it can never report zero."""
    planted = tmp_path / "broken.py"
    planted.write_text("def f(:\n    # noqa: E501\n")
    assert _suppression_findings(planted) == [(1, "unparseable")]
