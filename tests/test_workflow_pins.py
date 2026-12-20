"""Workflow pins and runner labels obey the one version registry."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

import scripts.pin_verify as pv
from scripts import pin_grammar
from tests._ci_contract import PREPARE_ACTION_PATH, SERVICE_ROOT, workflow_files

WORKFLOW_SURFACE = workflow_files(SERVICE_ROOT / ".github" / "workflows")
CI_SURFACE = (*WORKFLOW_SURFACE, PREPARE_ACTION_PATH)


def _surface_texts() -> list[tuple[str, str]]:
    """Each file on the CI surface as (file name, text)."""
    return [(path.name, path.read_text(encoding="utf-8")) for path in CI_SURFACE]


def test_workflow_surface_is_every_file_on_disk() -> None:
    from tests.workflows._model import WORKFLOWS

    files = workflow_files(SERVICE_ROOT / ".github" / "workflows")
    assert len(files) == len(WORKFLOWS), f"{len(files)} files, {len(WORKFLOWS)} parsed"
    assert {path.stem for path in files} == {item.stem for item in WORKFLOWS}


def test_workflow_files_include_the_yaml_extension(tmp_path: Path) -> None:
    directory = tmp_path / "workflows"
    directory.mkdir()
    (directory / "one.yml").write_text("name: One\n", encoding="utf-8")
    (directory / "two.yaml").write_text("name: Two\n", encoding="utf-8")
    assert {path.name for path in workflow_files(directory)} == {"one.yml", "two.yaml"}


def test_no_ubuntu_latest_runner_label() -> None:
    """ubuntu-latest migrates; no job may ride the moving label."""
    for name, text in _surface_texts():
        assert "ubuntu-latest" not in text, f"{name} still uses ubuntu-latest"


def test_every_job_pins_ubuntu_24_04() -> None:
    """Every job names ubuntu-24.04 as a stated fact."""
    for path in WORKFLOW_SURFACE:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert isinstance(document, dict), f"{path.name} is not a workflow mapping"
        jobs = document.get("jobs")
        assert isinstance(jobs, dict), f"{path.name} declares no jobs"
        for name, job in jobs.items():
            assert isinstance(job, dict), f"job {name} in {path.name} is not a mapping"
            if job.get("uses"):
                continue
            assert job.get("runs-on") == "ubuntu-24.04", (
                f"job {name} in {path.name} does not pin ubuntu-24.04"
            )


def test_every_workflow_pin_matches_the_one_registry() -> None:
    """Every uses: ref equals its single sanctioned version and sha."""
    errors = pv.verify_pins()
    assert not errors, "registry drift:\n" + "\n".join(errors)


def test_registry_declares_one_sanctioned_version_per_dependency() -> None:
    """A dependency has exactly one entry; a second version is a design defect."""
    registry = pv.load_registry()
    assert registry, "the registry is empty"
    for dependency, pin in registry.items():
        assert pv.pin_version(pin), f"{dependency} has no version"
        assert pv.is_commit_sha(pv.pin_sha(pin)), f"{dependency} has no commit sha"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("a" * 40, True),
        ("0123456789abcdef" * 2 + "01234567", True),
        ("A" * 40, False),
        ("g" * 40, False),
        ("a" * 39, False),
        ("a" * 41, False),
        ("a" * 40 + "\n", False),
        ("", False),
    ],
    ids=["lower-hex", "all-hex", "upper", "non-hex", "short", "long", "newline", "empty"],
)
def test_is_commit_sha_shape_table(value: str, expected: bool) -> None:
    """Kills mutant: accepting a non-40-lowercase-hex commit sha spelling."""
    assert pin_grammar.is_commit_sha(value) is expected
    assert pv.is_commit_sha(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("4.0.3", (4, 0, 3)),
        ("4", (4,)),
        ("0", (0,)),
        ("v4.0.3", None),
        ("1..2", None),
        (".1", None),
        ("1.", None),
        ("1.2-rc1", None),
        ("1.2\n", None),
        ("", None),
        ("\u0661.\u0662", (1, 2)),
    ],
    ids=[
        "three-parts",
        "one-part",
        "zero",
        "v-prefix-refused",
        "empty-segment",
        "leading-dot",
        "trailing-dot",
        "prerelease",
        "newline",
        "empty",
        "unicode-decimal",
    ],
)
def test_parse_dotted_version_shape_table(value: str, expected: tuple[int, ...] | None) -> None:
    """Kills mutant: regex or split drift accepting signs, pre-releases or empty segments."""
    assert pin_grammar.parse_dotted_version(value) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "      - uses: owner/repo@" + "a" * 40 + " # v1.0.0",
            ("owner/repo@" + "a" * 40, "v1.0.0"),
        ),
        ("uses: a/b@c", ("a/b@c", None)),
        ("- uses: a/b@c #v1", ("a/b@c", "v1")),
        ("uses:\ta/b@c\t#\tv1", ("a/b@c", "v1")),
        ("prefix uses: a/b@c # v1", ("a/b@c", "v1")),
        ("uses: a/b@c#v1", ("a/b@c#v1", None)),
        ("uses: a/b@c # v1\n", ("a/b@c", "v1")),
        ("uses:   ", None),
        ("uses: a/b@c trailing", None),
        ("uses: a/b@c # v1 extra", None),
        ("uses: a/b@c #", None),
        ("no uses line", None),
        ("uses: a@b # v1 # extra", None),
        ("uses: a/b@c\r", ("a/b@c", None)),
    ],
    ids=[
        "workflow-step",
        "ref-only",
        "comment-no-space",
        "tabs",
        "prefixed-search",
        "glued-hash",
        "trailing-newline",
        "empty-tail",
        "trailing-word",
        "comment-extra-word",
        "empty-comment",
        "absent",
        "second-hash",
        "trailing-cr",
    ],
)
def test_parse_uses_line_parity_and_refusal_shape_table(
    line: str, expected: tuple[str, str | None] | None
) -> None:
    """Kills mutant: widening or narrowing the one uses-line grammar."""
    parsed = pin_grammar.parse_uses_line(line)
    if expected is None:
        assert parsed is None
        return
    assert type(parsed) is pin_grammar.UsesRef
    assert (parsed.ref, parsed.comment) == expected


def test_parse_uses_line_skips_an_unparseable_occurrence_for_the_next() -> None:
    """Kills mutant: stopping at the first literal uses: that cannot parse its tail."""
    assert pin_grammar.parse_uses_line("uses: broken trailing uses: a/b@c") == pin_grammar.UsesRef(
        "a/b@c", None
    )


def test_pin_grammar_refusals_and_empty_tag_list_are_exact() -> None:
    """Kills mutants: accepting an unqualified action or returning a tag for no tags."""
    with pytest.raises(ValueError) as raised:
        pin_grammar.dependency_name("unqualified")
    assert str(raised.value) == "unqualified action 'unqualified'"
    assert pin_grammar.latest_stable_tag([]) is None


def test_upstream_peel_to_commit_requires_a_full_sha_and_existing_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills mutant: accepting a non-SHA title or a missing commit object in peel."""
    import scripts.upstream_pins as pin_upstream

    good = "a" * 40
    other = "b" * 40

    def fake_json(endpoint: str) -> object | None:
        tags = {
            "repos/owner/repo/git/ref/tags/vgood": {"object": {"sha": good, "type": "commit"}},
            "repos/owner/repo/git/ref/tags/vbad": {"object": {"sha": "short", "type": "commit"}},
            "repos/owner/repo/git/ref/tags/vmissing": {"object": {"sha": other, "type": "commit"}},
        }
        if endpoint in tags:
            return tags[endpoint]
        if endpoint == f"repos/owner/repo/commits/{good}":
            return {"sha": good}
        return None

    monkeypatch.setattr(pin_upstream, "gh_json", fake_json)
    assert pin_upstream.peel_to_commit("owner/repo", "good") == good
    assert pin_upstream.peel_to_commit("owner/repo", "bad") is None
    assert pin_upstream.peel_to_commit("owner/repo", "missing") is None
