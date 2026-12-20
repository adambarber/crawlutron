"""BuildKit v0.35.2 parser.Parse ground-truth matrix for Dockerfile heredoc classification.

The external anchor is the upstream moby/buildkit v0.35.2 parser.Parse corpus recorded in
the fixture; its tag object, commit and tree come from the governed registry pin.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import pytest

import scripts.pin_verify as pin_verify
from scripts import buildkit_pin
from scripts.release.dockerfile_heredoc import logical_instructions
from scripts.walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.image_health_model import HeredocScan

_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "image_health_dockerfile_corpus.json"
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
    """External anchor: BuildKit v0.35.2 Parse; metadata equals load_buildkit_pin()."""
    document = _load_document()
    pin = pin_verify.load_buildkit_pin()
    assert buildkit_pin.pin_version(pin) == _BUILDKIT_VERSION
    assert document["buildkit_version"] == buildkit_pin.pin_version(pin)
    assert document["tag_object"] == buildkit_pin.pin_tag_object(pin)
    assert document["commit"] == buildkit_pin.pin_commit(pin)
    assert document["tree"] == buildkit_pin.pin_tree(pin)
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
