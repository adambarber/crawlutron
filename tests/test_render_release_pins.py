"""The release render owns SECURITY.md, every internal pin and shared metadata (#2016, #2395)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from scripts import render_release_pins
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import file_bytes

_WORKFLOW = REPO_ROOT / ".github/workflows/release-please.yml"

_CLASSIFIERS = (
    "Development Status :: 4 - Beta",
    "Programming Language :: Python :: 3.12",
)
_URLS = (
    ("Homepage", "https://example.invalid/sample"),
    ("Issues", "https://example.invalid/sample/issues"),
)
_CLASSIFIER_BLOCK = (
    "classifiers = [\n"
    '    "Development Status :: 4 - Beta",\n'
    '    "Programming Language :: Python :: 3.12",\n'
    "]\n"
)
_URLS_BLOCK = (
    "[project.urls]\n"
    'Homepage = "https://example.invalid/sample"\n'
    'Issues = "https://example.invalid/sample/issues"\n'
)


def _root_manifest(
    pin: str, *, classifiers_block: str = _CLASSIFIER_BLOCK, urls_block: str = _URLS_BLOCK
) -> str:
    """The root workspace manifest with the shared metadata blocks under test."""
    return (
        '[project]\nname = "crawlutron"\nversion = "0.6.0"\n'
        f"{classifiers_block}"
        f'dependencies = ["sample-core{pin}", "sample-extract{pin}"]\n'
        f"{urls_block}"
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n'
    )


def _write_tree(root: Path, *, pin: str, security_line: str) -> None:
    """A coherent release tree whose pins and table are still at the previous version."""
    (root / "packages/core").mkdir(parents=True, exist_ok=True)
    (root / "packages/extract").mkdir(parents=True, exist_ok=True)
    (root / ".release-please-manifest.json").write_text(
        json.dumps({".": "0.6.0", "packages/core": "0.6.0", "packages/extract": "0.6.0"}),
        encoding="utf-8",
    )
    packages = {
        path: {"package-name": name}
        for path, name in (
            (".", "crawlutron"),
            ("packages/core", "sample-core"),
            ("packages/extract", "sample-extract"),
        )
    }
    (root / "release-please-config.json").write_text(json.dumps({"packages": packages}), encoding="utf-8")
    (root / "pyproject.toml").write_text(_root_manifest(pin), encoding="utf-8")
    (root / "packages/core/pyproject.toml").write_text(
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{_CLASSIFIER_BLOCK}"
        f'dependencies = ["sample-extract{pin}"]\n'
        f"{_URLS_BLOCK}",
        encoding="utf-8",
    )
    (root / "packages/extract/pyproject.toml").write_text(
        '[project]\nname = "sample-extract"\nversion = "0.6.0"\n'
        f"{_CLASSIFIER_BLOCK}"
        "dependencies = []\n"
        f"{_URLS_BLOCK}",
        encoding="utf-8",
    )
    (root / "SECURITY.md").write_text(
        "# Security Policy\n\n<!-- SUPPORTED_VERSIONS:BEGIN -->\n"
        "| Version | Supported     |\n|---------|---------------|\n"
        f"| {security_line}.x   | Yes (current) |\n| < {security_line}   | No            |\n"
        "<!-- SUPPORTED_VERSIONS:END -->\n",
        encoding="utf-8",
    )


def _project(path: Path) -> dict[str, object]:
    """One manifest's parsed [project] table."""
    project = tomllib.loads(read_file_text(path))["project"]
    assert isinstance(project, dict)
    return {str(key): value for key, value in project.items()}


def _member_text_without_metadata() -> str:
    return '[project]\nname = "sample-extract"\nversion = "0.6.0"\ndependencies = []\n'


def _written(root: Path) -> set[str]:
    """The repo-relative paths whose rendered bytes differ in this tree."""
    return {path.relative_to(root).as_posix() for path in render_release_pins.render(root)}


def _assert_matches_root(path: Path, root_project: dict[str, object]) -> None:
    """A member manifest carries the root classifiers and urls after rendering."""
    rendered = _project(path)
    assert rendered["classifiers"] == root_project["classifiers"]
    assert rendered["urls"] == root_project["urls"]


def test_check_names_every_stale_file_and_render_clears_it(tmp_path: Path) -> None:
    """A bumped manifest reddens check on pins and table; render returns quiet."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    stale = {path.relative_to(tmp_path).as_posix() for path in render_release_pins.check(tmp_path)}
    assert stale == {"pyproject.toml", "packages/core/pyproject.toml", "SECURITY.md"}
    written = {path.relative_to(tmp_path).as_posix() for path in render_release_pins.render(tmp_path)}
    assert written == stale
    assert render_release_pins.check(tmp_path) == []
    root_manifest = read_file_text(tmp_path / "pyproject.toml")
    assert '"sample-core>=0.6.0"' in root_manifest
    assert '"sample-extract>=0.6.0"' in root_manifest
    security = read_file_text(tmp_path / "SECURITY.md")
    assert "| 0.6.x   | Yes (current) |" in security
    assert "| < 0.6   | No            |" in security


def test_render_never_bumps_a_declared_member_version(tmp_path: Path) -> None:
    """release-please owns project.version; the render rewrites pins only."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    render_release_pins.render(tmp_path)
    member = read_file_text(tmp_path / "packages/core/pyproject.toml")
    assert 'version = "0.6.0"' in member
    assert '"sample-extract>=0.6.0"' in member


def test_an_unrenderable_internal_pin_is_refused_loudly(tmp_path: Path) -> None:
    """A ~= internal pin cannot be rendered; check raises instead of going quiet."""
    _write_tree(tmp_path, pin="~=0.5.0", security_line="0.6")
    with pytest.raises(ValueError, match="not a >=/== pin"):
        render_release_pins.check(tmp_path)


def _plant_member(root: Path, path: str, name: str, version: str, pin: str) -> None:
    """One package directory with a manifest and one internal pin."""
    (root / path).mkdir(parents=True, exist_ok=True)
    (root / path / "pyproject.toml").write_text(
        f'[project]\nname = "{name}"\nversion = "{version}"\ndependencies = ["sample-core{pin}"]\n',
        encoding="utf-8",
    )


def _register_member(root: Path, path: str, name: str) -> None:
    """Add one path to the manifest and config, leaving the workspace glob alone."""
    manifest = json.loads(read_file_text(root / ".release-please-manifest.json"))
    manifest[path] = "0.6.0"
    (root / ".release-please-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    config = json.loads(read_file_text(root / "release-please-config.json"))
    config["packages"][path] = {"package-name": name}
    (root / "release-please-config.json").write_text(json.dumps(config), encoding="utf-8")


def test_a_package_dir_the_workspace_does_not_declare_is_never_rendered(tmp_path: Path) -> None:
    """Kills the mutant that walks the manifest keys: it renders `apps/ghost`, unowned."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    _plant_member(tmp_path, "apps/ghost", "sample-ghost", "0.6.0", ">=0.5.0")
    _register_member(tmp_path, "apps/ghost", "sample-ghost")
    with pytest.raises(ValueError, match="workspace members"):
        render_release_pins.check(tmp_path)


def test_a_workspace_member_missing_from_the_manifest_is_refused_not_skipped(tmp_path: Path) -> None:
    """Kills the mutant that iterates the manifest: a new glob member is silently skipped."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    _plant_member(tmp_path, "packages/probe", "sample-probe", "0.6.0", ">=0.5.0")
    with pytest.raises(ValueError, match="workspace members"):
        render_release_pins.check(tmp_path)


def test_a_config_missing_a_workspace_member_is_refused_loudly(tmp_path: Path) -> None:
    """Kills the mutant that trusts the config: a member it omits would never be rendered."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    config = json.loads(read_file_text(tmp_path / "release-please-config.json"))
    del config["packages"]["packages/extract"]
    (tmp_path / "release-please-config.json").write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="release-please-config.json does not name"):
        render_release_pins.check(tmp_path)


def test_an_undeclared_workspace_member_is_reported_before_any_file_is_touched(tmp_path: Path) -> None:
    """Kills the mutant that renders first and refuses later: nothing is written."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    _plant_member(tmp_path, "packages/probe", "sample-probe", "0.6.0", ">=0.5.0")
    before = read_file_text(tmp_path / "pyproject.toml")
    with pytest.raises(ValueError, match="workspace members"):
        render_release_pins.render(tmp_path)
    assert read_file_text(tmp_path / "pyproject.toml") == before


def test_missing_member_metadata_is_rendered_from_the_root(tmp_path: Path) -> None:
    """Kills mutant: skipping metadata render for a member that lacks the fields."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    member = tmp_path / "packages/extract/pyproject.toml"
    member.write_text(_member_text_without_metadata(), encoding="utf-8")
    before = read_file_text(member)
    root_project = _project(tmp_path / "pyproject.toml")
    other_before = read_file_text(tmp_path / "packages/core/pyproject.toml")
    assert {path.relative_to(tmp_path).as_posix() for path in render_release_pins.check(tmp_path)} == {
        "packages/extract/pyproject.toml"
    }
    assert _written(tmp_path) == {"packages/extract/pyproject.toml"}
    after = read_file_text(member)
    assert after != before
    _assert_matches_root(member, root_project)
    assert read_file_text(tmp_path / "packages/core/pyproject.toml") == other_before
    assert render_release_pins.check(tmp_path) == []


def test_inserting_missing_metadata_preserves_member_comments_and_layout(tmp_path: Path) -> None:
    """Kills mutant: dropping comments while inserting absent metadata blocks."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    member = tmp_path / "packages/core/pyproject.toml"
    member.write_text(
        '[project]\n# keep project comment\nname = "sample-core"\nversion = "0.6.0"\n'
        'dependencies = ["sample-extract>=0.6.0"]\n\n'
        "[tool.hatch.build.targets.wheel]\n# keep tool comment\n"
        'packages = ["src/crawlutron"]\n',
        encoding="utf-8",
    )
    render_release_pins.render(tmp_path)
    text = read_file_text(member)
    assert text.startswith(
        "[project]\n"
        + _CLASSIFIER_BLOCK
        + '# keep project comment\nname = "sample-core"\nversion = "0.6.0"\n'
        + 'dependencies = ["sample-extract>=0.6.0"]\n\n'
    )
    assert "[tool.hatch.build.targets.wheel]\n# keep tool comment\n" in text
    assert text.endswith(_URLS_BLOCK)


def test_divergent_metadata_is_replaced_in_place_and_comments_survive(tmp_path: Path) -> None:
    """Kills mutant: rewriting a whole manifest from tomllib, dropping comments and order."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    member = tmp_path / "packages/core/pyproject.toml"
    member.write_text(
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        "# keep classifier note\n"
        "classifiers = [\n"
        '    "Old ] :: [ Classifier",\n'
        "]\n"
        'dependencies = ["sample-extract>=0.6.0"]\n'
        "# keep tail note\n\n"
        "[project.urls]\n"
        'Homepage = "https://old.invalid"\n\n'
        "[project.scripts]\n"
        "# keep tooling note\n"
        'sample = "sample:main"\n',
        encoding="utf-8",
    )
    before = read_file_text(member)
    root_project = _project(tmp_path / "pyproject.toml")
    assert _written(tmp_path) == {"packages/core/pyproject.toml"}
    text = read_file_text(member)
    assert text != before
    for kept in (
        "# keep classifier note",
        "# keep tail note",
        "# keep tooling note",
        'name = "sample-core"',
        'version = "0.6.0"',
        'dependencies = ["sample-extract>=0.6.0"]',
        '[project.scripts]\n# keep tooling note\nsample = "sample:main"',
    ):
        assert kept in text
    assert "Old ] :: [ Classifier" not in text
    assert "https://old.invalid" not in text
    assert text.index("# keep classifier note") < text.index("classifiers = [")
    assert text.index("classifiers = [") < text.index("dependencies =")
    assert text.index("[project.urls]") < text.index("[project.scripts]")
    _assert_matches_root(member, root_project)
    assert _project(member)["scripts"] == {"sample": "sample:main"}
    assert render_release_pins.check(tmp_path) == []


def test_a_new_glob_member_receives_the_root_metadata(tmp_path: Path) -> None:
    """Kills mutant: a hand list of members missing a newly globbed member."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    _plant_member(tmp_path, "packages/probe", "sample-probe", "0.6.0", ">=0.6.0")
    _register_member(tmp_path, "packages/probe", "sample-probe")
    probe = tmp_path / "packages/probe/pyproject.toml"
    root_project = _project(tmp_path / "pyproject.toml")
    assert _written(tmp_path) == {"packages/probe/pyproject.toml"}
    _assert_matches_root(probe, root_project)
    assert render_release_pins.check(tmp_path) == []


@pytest.mark.parametrize(
    ("classifiers_block", "urls_block", "needle"),
    [
        ("", _URLS_BLOCK, "project.classifiers"),
        ("classifiers = []\n", _URLS_BLOCK, "project.classifiers"),
        ('classifiers = "Beta"\n', _URLS_BLOCK, "project.classifiers"),
        ("classifiers = [1]\n", _URLS_BLOCK, "project.classifiers"),
        ('classifiers = [""]\n', _URLS_BLOCK, "project.classifiers"),
        (_CLASSIFIER_BLOCK, "", "project.urls"),
        (_CLASSIFIER_BLOCK, "[project.urls]\n", "project.urls"),
        (_CLASSIFIER_BLOCK, "[project.urls]\nHomepage = 1\n", "project.urls"),
        (_CLASSIFIER_BLOCK, '[project.urls]\nHomepage = ""\n', "project.urls"),
        (_CLASSIFIER_BLOCK, '[project.urls]\n"" = "https://example.invalid"\n', "project.urls"),
    ],
    ids=[
        "classifiers-missing",
        "classifiers-empty",
        "classifiers-scalar",
        "classifiers-int-item",
        "classifiers-empty-item",
        "urls-missing-table",
        "urls-empty-table",
        "urls-int-value",
        "urls-empty-value",
        "urls-empty-key",
    ],
)
def test_invalid_root_metadata_fails_loud_naming_the_root_field(
    tmp_path: Path, classifiers_block: str, urls_block: str, needle: str
) -> None:
    """Kills mutant: accepting absent, empty or wrongly typed root metadata."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    (tmp_path / "pyproject.toml").write_text(
        _root_manifest(">=0.6.0", classifiers_block=classifiers_block, urls_block=urls_block),
        encoding="utf-8",
    )
    member = tmp_path / "packages/extract/pyproject.toml"
    member.write_text(_member_text_without_metadata(), encoding="utf-8")
    before = read_file_text(member)
    with pytest.raises(ValueError) as check_error:
        render_release_pins.check(tmp_path)
    assert needle in str(check_error.value)
    with pytest.raises(ValueError) as render_error:
        render_release_pins.render(tmp_path)
    assert needle in str(render_error.value)
    assert read_file_text(member) == before


def test_rendering_the_same_tree_twice_is_idempotent(tmp_path: Path) -> None:
    """Kills mutant: a second render returning stale paths or rewriting member bytes."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    core = tmp_path / "packages/core/pyproject.toml"
    extract = tmp_path / "packages/extract/pyproject.toml"
    core.write_text(_member_text_without_metadata(), encoding="utf-8")
    extract.write_text(_member_text_without_metadata(), encoding="utf-8")
    before = {path: read_file_text(path) for path in (core, extract)}
    written = _written(tmp_path)
    assert written == {"packages/core/pyproject.toml", "packages/extract/pyproject.toml"}
    after = {path: read_file_text(path) for path in (core, extract)}
    assert all(after[path] != before[path] for path in after)
    assert render_release_pins.render(tmp_path) == []
    assert {path: read_file_text(path) for path in (core, extract)} == after
    assert render_release_pins.check(tmp_path) == []


def test_root_manifest_bytes_stay_identical_when_members_render(tmp_path: Path) -> None:
    """Kills mutant: rendering or canonicalising metadata back into the root manifest."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    root_manifest = tmp_path / "pyproject.toml"
    root_manifest.write_text(
        '[project]\nname = "crawlutron"\nversion = "0.6.0"\nkeywords = ["sample"]\n'
        'classifiers = ["Development Status :: 4 - Beta", "Programming Language :: Python :: 3.12"]\n'
        'dependencies = ["sample-core>=0.6.0", "sample-extract>=0.6.0"]\n\n'
        "[project.urls]\n# keep this root comment\n"
        'Homepage = "https://example.invalid/sample"\n'
        'Issues = "https://example.invalid/sample/issues"\n\n'
        '[tool.uv.workspace]\nmembers = ["packages/*"]\n',
        encoding="utf-8",
    )
    core = tmp_path / "packages/core/pyproject.toml"
    core.write_text(_member_text_without_metadata(), encoding="utf-8")
    before = file_bytes(root_manifest)
    written = {path.relative_to(tmp_path).as_posix() for path in render_release_pins.render(tmp_path)}
    assert written == {"packages/core/pyproject.toml"}
    assert file_bytes(root_manifest) == before
    root_text = read_file_text(root_manifest)
    assert "# keep this root comment" in root_text
    assert (
        'classifiers = ["Development Status :: 4 - Beta", "Programming Language :: Python :: 3.12"]'
        in root_text
    )
    assert render_release_pins.check(tmp_path) == []


def test_walker_ignores_metadata_spellings_inside_strings_and_arrays(tmp_path: Path) -> None:
    """Kills mutant: a line walker treating brackets or headers inside strings/arrays as real."""
    _write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    member = tmp_path / "packages/core/pyproject.toml"
    member.write_text(
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        'description = """\n[project.urls]\nclassifiers = ["Fake"]\n]\n"""\n'
        'keywords = [\n    "[project]",\n    "]# not a comment",\n]\n'
        'dependencies = ["sample-extract>=0.6.0"]\n',
        encoding="utf-8",
    )
    root_project = _project(tmp_path / "pyproject.toml")
    render_release_pins.render(tmp_path)
    text = read_file_text(member)
    rendered = _project(member)
    _assert_matches_root(member, root_project)
    assert rendered["description"] == '[project.urls]\nclassifiers = ["Fake"]\n]\n'
    assert rendered["keywords"] == ["[project]", "]# not a comment"]
    assert "\n[project.urls]\nHomepage =" in text
    assert render_release_pins.check(tmp_path) == []


def test_check_prints_the_drift_verdict_and_a_crash_never_prints_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A crash and drift both exit 1: only the verdict string separates them."""
    _write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    monkeypatch.setattr(render_release_pins, "_REPO_ROOT", tmp_path)
    assert render_release_pins.main(["--check"]) == 1
    drift = capsys.readouterr().out
    assert render_release_pins.DRIFT_VERDICT in drift
    assert "packages/core/pyproject.toml" in drift
    render_release_pins.render(tmp_path)
    capsys.readouterr()
    assert render_release_pins.main(["--check"]) == 0
    assert render_release_pins.DRIFT_VERDICT not in capsys.readouterr().out
    _write_tree(tmp_path, pin="~=0.5.0", security_line="0.6")
    capsys.readouterr()
    with pytest.raises(ValueError, match="not a >=/== pin"):
        render_release_pins.main(["--check"])
    assert render_release_pins.DRIFT_VERDICT not in capsys.readouterr().out


def test_the_live_tree_is_already_coherent() -> None:
    """On-branch bytes match the render, so the release PR starts from quiet."""
    assert render_release_pins.check(REPO_ROOT) == []


def test_the_release_workflow_renders_before_it_relocks() -> None:
    """The uv-lock refresh runs the render first, on the release PR branch."""
    runs = read_file_text(_WORKFLOW)
    assert "python3 -m scripts.render_release_pins" in runs
    assert runs.index("scripts.render_release_pins") < runs.index("uv lock")
