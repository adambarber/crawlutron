"""The corpus exemption is gated: captured data only, inside tests/fixtures, never code.

A page captured from a live site shares markup with another by nature, and deduplicating
a corpus would falsify it. A widened row, a Python glob and the blanket row are refused.
"""

from __future__ import annotations

import json

import pytest

from scripts import _jscpd_pair_resolution as res


def _config(tmp_path, ignore: list[str]):
    path = tmp_path / "jscpd.json"
    path.write_text(json.dumps({"ignore": ignore}), encoding="utf-8")
    return path


def test_every_test_tree_exemption_is_a_declared_corpus_row() -> None:
    """Kills mutants: adding ``tests/**``, ``tests/fixtures/**`` or another test glob."""
    under_tests = sorted(glob for glob in res.IGNORE_RULES if glob.startswith("tests/"))
    assert under_tests == sorted(res.FIXTURE_CORPUS_GLOBS), (
        "the only test-tree rows are the captured-corpus globs; a wider row is a blanket "
        "exemption wearing a new spelling"
    )


@pytest.mark.parametrize("glob", res.FIXTURE_CORPUS_GLOBS)
def test_a_corpus_row_names_captured_data_under_the_fixtures(glob: str) -> None:
    assert glob.startswith("tests/fixtures/"), "an exemption may not reach outside the fixtures"
    assert "*.py" not in glob and not glob.endswith(".py"), "an exemption may never match Python"
    assert glob.rsplit(".", 1)[-1] in {"html", "json", "txt"}, "a corpus row names data"


@pytest.mark.parametrize(
    "widened",
    [
        "tests/fixtures/**/*.py",
        "tests/**/*.html",
        "scripts/fixtures/**/*.html",
        "tests/fixtures/**",
    ],
)
def test_a_widened_exemption_is_refused_before_any_scan(tmp_path, widened: str) -> None:
    config = _config(tmp_path, [*res.SANCTIONED_IGNORE_GLOBS, widened])

    with pytest.raises(ValueError) as refused:
        res._validate_scan_config(config)
    assert widened in str(refused.value), "the refusal must name the widened glob"


def test_a_python_glob_is_refused_by_the_source_masking_guard() -> None:
    with pytest.raises(ValueError, match="hide Python source"):
        res._reject_source_masking(["tests/fixtures/**/*.py"])


def test_the_blanket_tests_exemption_is_refused_by_name(tmp_path) -> None:
    """RED row: ``.jscpd.json`` regaining a ``tests/**`` entry, named in the refusal."""
    config = _config(tmp_path, [*res.SANCTIONED_IGNORE_GLOBS, "tests/**"])

    with pytest.raises(ValueError) as refused:
        res._validate_scan_config(config)
    assert "'tests/**'" in str(refused.value)
