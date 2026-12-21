"""Guard-arm coverage rows for the release pin and metadata planner."""

from __future__ import annotations

import json
import runpy
import sys
import tomllib
from pathlib import Path

import pytest

from scripts import render_release_pins
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._pin_tree import (
    CLASSIFIER_BLOCK,
    URLS_BLOCK,
    project,
    root_manifest,
    write_tree,
)
from utils.paths import file_bytes


def _fresh(root: Path, *, pin: str = ">=0.6.0", security_line: str = "0.6") -> Path:
    write_tree(root, pin=pin, security_line=security_line)
    return root


def _write_core(root: Path, body: str) -> None:
    (root / "packages/core/pyproject.toml").write_text(
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n' + body, encoding="utf-8"
    )


def _refusal(root: Path, expected: str) -> ValueError:
    with pytest.raises(ValueError) as raised:
        render_release_pins.check(root)
    assert str(raised.value) == expected
    return raised.value


_SEMANTIC_INVALID_BASE = CLASSIFIER_BLOCK + 'dependencies = ["sample-extract>=0.6.0"]\n' + URLS_BLOCK


def _tree_bytes(root: Path) -> dict[str, bytes]:
    names = (
        "pyproject.toml",
        "packages/core/pyproject.toml",
        "packages/extract/pyproject.toml",
        "SECURITY.md",
    )
    return {name: file_bytes(root / name) for name in names if (root / name).exists()}


@pytest.mark.parametrize(
    ("tail", "tomllib_message"),
    [
        ("[tool.demo]\nkeep = 1\nkeep = 2\n", "Cannot overwrite a value (at line 14, column 9)"),
        (
            "[tool.demo]\nkeep = 1\n[tool.demo]\nother = 2\n",
            "Cannot declare ('tool', 'demo') twice (at line 14, column 11)",
        ),
        (
            "[tool.demo]\nmeta = { a = 1, a = 2 }\n",
            "Duplicate inline table key 'a' (at line 13, column 22)",
        ),
        (
            "[tool.demo]\nmeta.a = 1\nmeta = { b = 2 }\n",
            "Cannot overwrite a value (at line 14, column 17)",
        ),
    ],
    ids=[
        "duplicate-non-owned-key",
        "duplicate-table-header",
        "duplicate-inline-table-key",
        "dotted-conflict",
    ],
)
def test_semantic_invalid_toml_is_labelled_plain_value_error(
    tmp_path: Path, tail: str, tomllib_message: str
) -> None:
    """Kills mutant M-TOML-WRAPPER: leaking tomllib.TOMLDecodeError on semantic errors."""
    root = _fresh(tmp_path)
    _write_core(root, _SEMANTIC_INVALID_BASE + tail)
    expected = f"packages/core/pyproject.toml: not valid TOML: {tomllib_message}"
    before = _tree_bytes(root)
    for call in (render_release_pins.check, render_release_pins.render):
        with pytest.raises(ValueError) as raised:
            call(root)
        error = raised.value
        assert type(error) is ValueError
        assert str(error) == expected
        assert type(error.__cause__) is tomllib.TOMLDecodeError
        assert _tree_bytes(root) == before


def test_release_and_config_json_shape_errors_are_labelled(tmp_path: Path) -> None:
    """Kills mutant: trusting a non-object manifest or a non-table packages config."""
    root = _fresh(tmp_path / "manifest")
    (root / ".release-please-manifest.json").write_text("[]\n", encoding="utf-8")
    _refusal(root, ".release-please-manifest.json is not a JSON object")
    root = _fresh(tmp_path / "config")
    (root / "release-please-config.json").write_text('{"packages": []}\n', encoding="utf-8")
    _refusal(root, "release-please-config.json declares no packages table")


def test_member_versions_refuses_an_entry_without_package_name_or_version(tmp_path: Path) -> None:
    """Kills mutant: skipping a malformed config entry instead of refusing it."""
    root = _fresh(tmp_path)
    config = json.loads(read_file_text(root / "release-please-config.json"))
    config["packages"]["packages/core"] = {}
    (root / "release-please-config.json").write_text(json.dumps(config), encoding="utf-8")
    _refusal(root, "packages/core lacks a package-name or manifest version")


def test_root_version_errors_name_the_manifest_problem(tmp_path: Path) -> None:
    """Kills mutants: accepting a manifest with no root version or a non-major.minor line."""
    root = _fresh(tmp_path / "missing")
    manifest = json.loads(read_file_text(root / ".release-please-manifest.json"))
    del manifest["."]
    (root / ".release-please-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _refusal(root, "the manifest carries no root version")
    root = _fresh(tmp_path / "line")
    manifest = json.loads(read_file_text(root / ".release-please-manifest.json"))
    manifest["."] = "0"
    (root / ".release-please-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    _refusal(root, "root version has no major.minor line: '0'")


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("# Security\n", "SECURITY.md must carry exactly one supported-versions block"),
        (
            "# Security\n<!-- SUPPORTED_VERSIONS:END -->\n<!-- SUPPORTED_VERSIONS:BEGIN -->\n",
            "SECURITY.md supported-versions block ends before it begins",
        ),
    ],
)
def test_security_block_shape_errors_are_refused(tmp_path: Path, body: str, message: str) -> None:
    """Kills mutants: accepting a missing/reordered supported-versions block."""
    root = _fresh(tmp_path)
    (root / "SECURITY.md").write_text(body, encoding="utf-8")
    _refusal(root, message)


def test_root_metadata_requires_a_project_table(tmp_path: Path) -> None:
    """Kills mutant: reading root metadata from a root manifest with no [project]."""
    root = _fresh(tmp_path)
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n', encoding="utf-8")
    _refusal(root, "root pyproject.toml declares no [project] table")


def test_escaped_root_metadata_values_and_quoted_url_keys_round_trip(tmp_path: Path) -> None:
    """Kills mutants: mishandling basic-string escapes or bare URL keys needing quotes."""
    root = _fresh(tmp_path)
    decoded = 'back\\slash "quote" tab\tnew\nline\rreturn\x01\x7f'
    literal = json.dumps(decoded)
    classifiers_block = f"classifiers = [\n    {literal},\n]\n"
    urls_block = f"[project.urls]\n{json.dumps('Docs Page')} = {literal}\n"
    (root / "pyproject.toml").write_text(
        root_manifest(">=0.6.0", classifiers_block=classifiers_block, urls_block=urls_block),
        encoding="utf-8",
    )
    render_release_pins.render(root)
    for path in (root / "packages/core/pyproject.toml", root / "packages/extract/pyproject.toml"):
        parsed = project(path)
        assert parsed["classifiers"] == [decoded]
        assert parsed["urls"] == {"Docs Page": decoded}


def test_member_metadata_edits_refuse_array_urls_and_table_dependencies(tmp_path: Path) -> None:
    """Kills mutants: accepting array-table urls or table-shaped project.dependencies."""
    root = _fresh(tmp_path / "urls")
    _write_core(
        root,
        f"{CLASSIFIER_BLOCK}"
        'dependencies = ["sample-extract>=0.6.0"]\n'
        '[[project.urls]]\nHomepage = "https://example.invalid/sample"\n',
    )
    _refusal(
        root,
        "packages/core/pyproject.toml: unsupported TOML spelling for owned metadata: "
        "project.urls cannot contain nested table project.urls",
    )
    root = _fresh(tmp_path / "deps")
    _write_core(
        root,
        f'{CLASSIFIER_BLOCK}{URLS_BLOCK}[[project.dependencies]]\nname = "sample-extract"\n',
    )
    _refusal(
        root,
        "packages/core/pyproject.toml: unsupported TOML spelling for owned metadata: "
        "project.dependencies cannot contain nested table project.dependencies",
    )


@pytest.mark.parametrize(
    ("dependency_literal", "expected"),
    [
        (r'"sample-extract>=0.5\u002e0"', "sample-extract>=0.6.0"),
        (r'"sample-extract\t>=0.5.0"', "sample-extract\t>=0.6.0"),
        (r'"sample-extract>=0.5.\U00000030"', "sample-extract>=0.6.0"),
    ],
    ids=["unicode-escape", "simple-escape", "long-unicode-escape"],
)
def test_escaped_requirement_literals_rewrite_only_the_version_span(
    tmp_path: Path, dependency_literal: str, expected: str
) -> None:
    """Kills mutants: ignoring escaped requirement literals or shifting raw offsets."""
    root = _fresh(tmp_path)
    _write_core(
        root,
        f"{CLASSIFIER_BLOCK}dependencies = [{dependency_literal}]\n{URLS_BLOCK}",
    )
    render_release_pins.render(root)
    member = root / "packages/core/pyproject.toml"
    assert project(member)["dependencies"] == [expected]
    assert render_release_pins.check(root) == []


def test_line_ending_backslash_requirement_literal_is_labelled_refusal(tmp_path: Path) -> None:
    """Kills mutant: raising the escaped-requirement refusal without its file label."""
    root = _fresh(tmp_path)
    _write_core(
        root,
        f'{CLASSIFIER_BLOCK}dependencies = ["""sample-extract>=0.5.0\\\n"""]\n{URLS_BLOCK}',
    )
    error = _refusal(root, "packages/core/pyproject.toml: unsupported escaped requirement literal")
    assert type(error) is ValueError


def test_space_separated_datetime_in_member_is_a_labelled_plain_value_error(tmp_path: Path) -> None:
    """Kills mutant: leaking a TomlLexError or TOMLDecodeError instead of a labelled ValueError."""
    root = _fresh(tmp_path)
    _write_core(
        root,
        "released = 1979-05-27 07:32:00Z\n"
        f'{CLASSIFIER_BLOCK}dependencies = ["sample-extract>=0.6.0"]\n{URLS_BLOCK}',
    )
    error = _refusal(
        root,
        "packages/core/pyproject.toml: not valid TOML: space-separated datetime: 1979-05-27",
    )
    assert type(error) is ValueError


def test_vacuous_render_with_no_internal_pins_is_refused(tmp_path: Path) -> None:
    """Kills mutant: a tree with no internal pins rendering quietly."""
    root = _fresh(tmp_path)
    root_manifest_path = root / "pyproject.toml"
    root_manifest_path.write_text(
        read_file_text(root_manifest_path).replace(
            'dependencies = ["sample-core>=0.6.0", "sample-extract>=0.6.0"]\n',
            "dependencies = []\n",
        ),
        encoding="utf-8",
    )
    for path in (root / "packages/core/pyproject.toml", root / "packages/extract/pyproject.toml"):
        path.write_text(
            read_file_text(path).replace('dependencies = ["sample-extract>=0.6.0"]\n', "dependencies = []\n"),
            encoding="utf-8",
        )
    _refusal(root, "no internal pins found; the render would be vacuous")


def test_main_render_usage_and_module_guard_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills mutants: dropping the usage refusal, render call or __main__ guard."""
    root = _fresh(tmp_path, pin=">=0.5.0", security_line="0.5")
    assert render_release_pins.main(["--bogus"], root=root) == 2
    assert capsys.readouterr().err == "usage: python -m scripts.render_release_pins [--check]\n"
    assert render_release_pins.main([], root=root) == 0
    assert render_release_pins.check(root) == []
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["scripts.render_release_pins.py", "--bogus"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(REPO_ROOT / "scripts" / "render_release_pins.py"), run_name="__main__")
    assert exited.value.code == 2
    assert capsys.readouterr().err == "usage: python -m scripts.render_release_pins [--check]\n"
