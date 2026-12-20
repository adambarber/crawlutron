"""Exact-byte EOF and line-terminator rows for the release pin and metadata renderer."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.release._pin_tree import (
    CLASSIFIER_BLOCK,
    URLS_BLOCK,
    render_one_owned,
    stage_owned_override,
)

NEWLINE_CASES = (("\n", "lf"), ("\r\n", "crlf"))
FINAL_CASES = ((False, "no-final-newline"), (True, "final-newline"))


def _classifiers(newline: str) -> str:
    return CLASSIFIER_BLOCK.replace("\n", newline)


def _urls(newline: str) -> str:
    return URLS_BLOCK.replace("\n", newline)


def _base(newline: str, *, pin: str = ">=0.6.0") -> str:
    return (
        f'[project]{newline}name = "sample-core"{newline}version = "0.6.0"{newline}'
        f'{_classifiers(newline)}dependencies = ["sample-extract{pin}"]{newline}'
    )


def _append_expected(original: str, newline: str) -> str:
    separator = "" if original.endswith("\n") else newline
    return original + separator + _urls(newline)


def _trailing_tool(newline: str, final: bool) -> tuple[str, str]:
    original = _base(newline) + f"[tool.demo]{newline}keep = 1" + (newline if final else "")
    return original, _append_expected(original, newline)


def _trailing_comment(newline: str, final: bool) -> tuple[str, str]:
    original = _base(newline) + "# trailing comment" + (newline if final else "")
    return original, _append_expected(original, newline)


def _inline_urls(newline: str, final: bool) -> tuple[str, str]:
    original = (
        _base(newline)
        + 'urls = { Homepage = "https://old.invalid" } # inline owned'
        + (newline if final else "")
    )
    return original, _base(newline) + _urls(newline)


def _dotted_urls(newline: str, final: bool) -> tuple[str, str]:
    original = (
        _base(newline)
        + f'urls.Homepage = "https://old.invalid"{newline}'
        + 'urls.Issues = "https://old.invalid/issues"'
        + (newline if final else "")
    )
    return original, _base(newline) + _urls(newline)


def _existing_urls_table(newline: str, final: bool) -> tuple[str, str]:
    original = (
        _base(newline)
        + f'[project.urls]{newline}Homepage = "https://old.invalid"'
        + (newline if final else "")
    )
    return original, _base(newline) + _urls(newline)


def _absent_urls_owned_last_line(newline: str, final: bool) -> tuple[str, str]:
    base = _base(newline)
    original = base if final else base[: -len(newline)]
    return original, _append_expected(original, newline)


def _absent_urls_unowned_last_line(newline: str, final: bool) -> tuple[str, str]:
    original = _base(newline) + 'note = "keep"' + (newline if final else "")
    return original, _append_expected(original, newline)


def _stale_pin_last_line(newline: str, final: bool) -> tuple[str, str]:
    original = _base(newline, pin=">=0.5.0")
    if not final:
        original = original[: -len(newline)]
    updated = original.replace("sample-extract>=0.5.0", "sample-extract>=0.6.0")
    return original, _append_expected(updated, newline)


SHAPES: tuple[tuple[str, Callable[[str, bool], tuple[str, str]]], ...] = (
    ("trailing-tool-table", _trailing_tool),
    ("trailing-comment", _trailing_comment),
    ("inline-urls", _inline_urls),
    ("dotted-urls", _dotted_urls),
    ("existing-urls-table", _existing_urls_table),
    ("absent-urls-owned-last-line", _absent_urls_owned_last_line),
    ("absent-urls-unowned-last-line", _absent_urls_unowned_last_line),
    ("stale-pin-last-line", _stale_pin_last_line),
)

CASES = tuple(
    (shape_name, builder, newline, newline_id, final, final_id)
    for shape_name, builder in SHAPES
    for newline, newline_id in NEWLINE_CASES
    for final, final_id in FINAL_CASES
)


@pytest.mark.parametrize(
    ("shape_name", "builder", "newline", "newline_id", "final", "final_id"),
    CASES,
    ids=[
        f"{shape}-{newline_id}-{final_id}"
        for shape, _builder in SHAPES
        for _newline, newline_id in NEWLINE_CASES
        for _final, final_id in FINAL_CASES
    ],
)
def test_render_exact_bytes_for_eof_and_line_ending_shapes(
    tmp_path: Path,
    shape_name: str,
    builder: Callable[[str, bool], tuple[str, str]],
    newline: str,
    newline_id: str,
    final: bool,
    final_id: str,
) -> None:
    """Kills mutants M-EOF-OWN/INPLACE/OLD-PREFIX/BLANK/CRLF across every EOF shape."""
    del shape_name, newline_id, final_id
    original, expected = builder(newline, final)
    stage_owned_override(tmp_path, "packages/core/pyproject.toml", original)
    result = render_one_owned(tmp_path, "packages/core/pyproject.toml")
    assert result.decode("utf-8") == expected
