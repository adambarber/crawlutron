"""BuildKit v0.35.2 parser.Parse ground-truth matrix for Dockerfile heredoc classification."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass

import pytest

from scripts.release.dockerfile_heredoc import logical_instructions
from scripts.walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.image_health_model import HeredocScan

_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "image_health_dockerfile_corpus.json"
_REGISTRY = REPO_ROOT / ".github" / "versions.toml"
_BUILDKIT_VERSION = "v0.35.2"
_CORPUS_SIZE = 164


@dataclass(frozen=True)
class CorpusCase:
    """One recorded BuildKit parser.Parse case and its heredoc verdict."""

    case_id: str
    dockerfile: str
    scan: HeredocScan


def _load_document() -> dict[str, object]:
    document = json.loads(read_file_text(_FIXTURE))
    assert isinstance(document, dict)
    return document


def _load_cases() -> tuple[CorpusCase, ...]:
    document = _load_document()
    cases = document["cases"]
    assert isinstance(cases, list)
    loaded: list[CorpusCase] = []
    for entry in cases:
        assert isinstance(entry, dict)
        case_id = entry["id"]
        dockerfile = entry["dockerfile"]
        heredoc = entry["heredoc"]
        assert isinstance(case_id, str)
        assert isinstance(dockerfile, str)
        assert isinstance(heredoc, bool)
        scan = HeredocScan.HEREDOC if heredoc else HeredocScan.QUIET
        loaded.append(CorpusCase(case_id, dockerfile, scan))
    return tuple(loaded)


_CASES = _load_cases()


def test_corpus_fixture_pins_the_buildkit_v0352_revision_and_size() -> None:
    """Kills an unpinned or truncated corpus: metadata equals the version registry."""
    document = _load_document()
    registry = tomllib.loads(read_file_text(_REGISTRY))
    buildkit = registry["buildkit"]
    assert isinstance(buildkit, dict)
    assert buildkit["version"] == _BUILDKIT_VERSION
    assert document["buildkit_version"] == buildkit["version"]
    assert document["tag_object"] == buildkit["tag_object"]
    assert document["commit"] == buildkit["commit"]
    assert document["tree"] == buildkit["tree"]
    assert document["count"] == _CORPUS_SIZE
    assert len(_CASES) == _CORPUS_SIZE
    assert len({case.case_id for case in _CASES}) == _CORPUS_SIZE


@pytest.mark.parametrize("case", _CASES, ids=[case.case_id for case in _CASES])
def test_logical_instructions_matches_buildkit_parser_ground_truth(case: CorpusCase) -> None:
    """Kills whitespace-skip, escape-directive-ignored and the 164-case oracle drift."""
    found = HeredocScan.QUIET
    for instruction in logical_instructions(case.dockerfile):
        if instruction.heredoc is HeredocScan.HEREDOC:
            found = HeredocScan.HEREDOC
            break
    assert found is case.scan
