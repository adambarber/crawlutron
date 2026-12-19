"""Guard the redaction barrier pack and the wiring forms measured to fake a green."""

from __future__ import annotations

import pathlib

import pytest
import yaml

from tests._walk_primitives import discovered_files, read_file_text
from tests.chokepoint_paths import REPO_ROOT

PACK_ROOT = REPO_ROOT / ".github" / "codeql" / "extensions" / "crawlutron-python"
PACK_MANIFEST = PACK_ROOT / "qlpack.yml"
DOOR_PATH = REPO_ROOT / "packages" / "safe-url" / "src" / "safe_url" / "url_redaction.py"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "codeql.yml"
REQUIRED_KIND = "log-injection"

# Red inputs: another language pack, another kind, an absent symbol, an empty glob,
# and any workflow wiring of a flag form measured to zero the query's findings.
VACUOUS_FLAG_FORMS = ("--model-packs", "--additional-packs", "CODEQL_ACTION_EXTRA_OPTIONS")


def _manifest() -> dict[str, object]:
    document: object = yaml.safe_load(read_file_text(PACK_MANIFEST))
    assert isinstance(document, dict), "qlpack.yml must be a mapping"
    return {str(key): value for key, value in document.items()}


def test_the_pack_targets_the_python_model_pack() -> None:
    manifest = _manifest()
    targets = manifest.get("extensionTargets")
    assert isinstance(targets, dict), "qlpack.yml must declare extensionTargets"
    assert list(targets) == ["codeql/python-all"], f"targets must be codeql/python-all, got {list(targets)}"
    assert manifest.get("library") is True, "a model-only pack must be a library"


def _model_files() -> tuple[pathlib.Path, ...]:
    manifest = _manifest()
    globs = manifest.get("dataExtensions")
    assert isinstance(globs, list) and globs, "qlpack.yml must declare dataExtensions"
    found: list[pathlib.Path] = []
    for pattern in globs:
        assert isinstance(pattern, str), "dataExtensions entries must be strings"
        found.extend(discovered_files(PACK_ROOT, pattern))
    return tuple(found)


def test_every_declared_model_glob_matches_a_file() -> None:
    assert _model_files(), "the declared dataExtensions glob matched no model file"


def _barrier_rows(path: pathlib.Path) -> list[list[str]]:
    """One model document's rows, each validated as a log-injection barrier row.

    Split out so a PLANTED document can prove the reader rejects a wrong kind, rather than
    the live pack merely agreeing with a constant (#1995 review: the kind needs a control).
    """
    document: object = yaml.safe_load(read_file_text(path))
    assert isinstance(document, dict), f"{path} must be a mapping"
    rows: list[list[str]] = []
    for extension in document.get("extensions", []):
        adds_to = extension["addsTo"]
        assert adds_to["pack"] == "codeql/python-all", f"{path} adds to {adds_to['pack']}"
        assert adds_to["extensible"] == "barrierModel", f"{path} must extend barrierModel"
        for row in extension["data"]:
            assert len(row) == 3, f"row {row} must be exactly three fields"
            assert row[2] == REQUIRED_KIND, f"row {row} must be kind {REQUIRED_KIND}"
            rows.append(row)
    return rows


def _rows() -> list[list[str]]:
    rows: list[list[str]] = []
    for path in _model_files():
        rows.extend(_barrier_rows(path))
    return rows


def _planted_model(path: pathlib.Path, *, kind: str, extensible: str = "barrierModel") -> pathlib.Path:
    """A model document with a chosen kind, so the reader's rejection can be observed."""
    document = {
        "extensions": [
            {
                "addsTo": {"pack": "codeql/python-all", "extensible": extensible},
                "data": [["safe_url", "Member[redact_url].ReturnValue", kind]],
            }
        ]
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_a_planted_row_of_the_right_kind_is_accepted(tmp_path: pathlib.Path) -> None:
    """The control: a well-formed planted row reads back, so a red below means refusal."""
    planted = _planted_model(tmp_path / "right.model.yml", kind=REQUIRED_KIND)
    assert _barrier_rows(planted) == [["safe_url", "Member[redact_url].ReturnValue", REQUIRED_KIND]]


def test_a_planted_row_of_another_kind_is_refused(tmp_path: pathlib.Path) -> None:
    """A model row of any other kind models nothing about log injection, so it must red."""
    planted = _planted_model(tmp_path / "wrong.model.yml", kind="taint")
    with pytest.raises(AssertionError, match="must be kind"):
        _barrier_rows(planted)


def test_a_planted_pack_that_is_not_a_barrier_model_is_refused(tmp_path: pathlib.Path) -> None:
    """Wrong extensible: a row that is not a barrier is a wire, and the pack would lie."""
    planted = _planted_model(tmp_path / "wired.model.yml", kind=REQUIRED_KIND, extensible="taintModel")
    with pytest.raises(AssertionError, match="barrierModel"):
        _barrier_rows(planted)


def test_every_row_is_a_log_injection_barrier() -> None:
    rows = _rows()
    assert rows, "the pack declares no barrier rows"
    for row in rows:
        assert row[2] == REQUIRED_KIND, f"row {row} must be kind {REQUIRED_KIND}"


def test_the_pack_models_both_text_doors_as_barriers() -> None:
    """Kills mutant: dropping a door lets CodeQL trace its output into the log sink."""
    members = {row[1] for row in _rows()}
    assert members == {
        "Member[url_redaction].Member[redact_urls_in_text].ReturnValue",
        "Member[url_redaction].Member[mask_urls_for_display].ReturnValue",
    }


def test_every_row_names_a_symbol_the_door_defines() -> None:
    door = read_file_text(DOOR_PATH)
    for row in _rows():
        members = [part for part in row[1].split(".") if part.startswith("Member[")]
        assert members, f"row {row} must name a member path"
        name = members[-1].removeprefix("Member[").removesuffix("]")
        assert f"def {name}(" in door, f"row {row} names {name}, absent from {DOOR_PATH}"
        modules = [part for part in row[1].split(".") if not part.startswith("Member[")]
        assert modules == ["ReturnValue"], f"row {row} must end at a ReturnValue"
        assert row[0] == DOOR_PATH.parent.name, f"row {row} names {row[0]}, not the door package"


def test_the_workflow_avoids_the_forms_that_zero_the_query() -> None:
    text = read_file_text(WORKFLOW_PATH)
    for form in VACUOUS_FLAG_FORMS:
        assert form not in text, f"codeql.yml must not use {form}; it zeroes log-injection findings"


def test_the_workflow_does_not_point_packs_at_a_repository_path() -> None:
    document: object = yaml.safe_load(read_file_text(WORKFLOW_PATH))
    assert isinstance(document, dict), "codeql.yml must be a mapping"
    for job in document["jobs"].values():
        for step in job.get("steps", []):
            for spec in str(step.get("with", {}).get("packs", "")).split(","):
                assert not spec.strip().startswith((".", "..")), (
                    f"a local pack path is silently ignored: {spec}"
                )
