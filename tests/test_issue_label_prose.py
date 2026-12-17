"""The prose rules: what the words in an issue's text may name, and what they may not."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.labels_classify import missing_fields
from scripts.labels_manifest import Refusal
from tests._labels_fixtures import ALIASES, derive, manifest, plan, refuse

PROSE = {
    "paths": {"packages/rest": "api"},
    "kind": {"defect": [r"\bdefect\b"]},
    "area": {"storage": [r"\bsqlite\b"]},
}


def test_a_declared_prose_word_tags_its_label(tmp_path: Path) -> None:
    """Kills a mutant that validates prose but never consults it when tagging."""
    found, unknown = derive(manifest(tmp_path, prose=PROSE), body="A sqlite page was missing.")
    assert found == {"area:storage"}
    assert unknown == []


def test_a_prose_word_in_a_fence_is_a_mention_not_evidence(tmp_path: Path) -> None:
    """Kills a mutant matching prose against the raw body instead of the stripped text."""
    found, _unknown = derive(manifest(tmp_path, prose=PROSE), body="```\nsqlite\n```")
    assert found == set()


def test_a_path_anchor_matches_the_path_and_its_children(tmp_path: Path) -> None:
    """Kills a mutant that matches only an exact path, or only a trailing-slash form."""
    config = manifest(tmp_path, prose={"paths": {"packages/rest": "api"}})
    assert derive(config, body="packages/rest/src/crawlutron_rest/app.py")[0] == {"area:api"}
    assert derive(config, body="the packages/rest tree")[0] == {"area:api"}


def test_a_path_anchor_never_matches_a_sibling_with_the_same_prefix(tmp_path: Path) -> None:
    """Kills a mutant rendering a bare prefix, so `packages/restful` would tag api."""
    config = manifest(tmp_path, prose={"paths": {"packages/rest": "api"}})
    assert derive(config, body="packages/restful")[0] == set()


def test_prose_never_names_severity(tmp_path: Path) -> None:
    """Kills a mutant that accepts a prose severity, which is a judgment, not a word."""
    with pytest.raises(Refusal, match="severity"):
        refuse(tmp_path, prose={"severity": {"high": [r"\bblocker\b"]}})


def test_prose_naming_a_value_its_family_does_not_own_is_refused(tmp_path: Path) -> None:
    """Kills a mutant that renders a label the allow-list never defines."""
    with pytest.raises(Refusal, match="not a kind: value"):
        refuse(tmp_path, prose={"kind": {"nope": [r"\bx\b"]}})


def test_prose_naming_a_family_that_does_not_exist_is_refused(tmp_path: Path) -> None:
    """Kills a mutant that keys prose by a name no field family owns."""
    with pytest.raises(Refusal, match="no field family"):
        refuse(tmp_path, prose={"mood": {"defect": [r"\bx\b"]}})


def test_a_path_anchor_naming_no_repository_path_is_refused(tmp_path: Path) -> None:
    """Kills a mutant that lets a renamed package keep a dead path anchor."""
    with pytest.raises(Refusal, match="packages/ghost"):
        refuse(tmp_path, prose={"paths": {"packages/ghost": "api"}})


def test_a_prose_pattern_the_engine_rejects_is_refused(tmp_path: Path) -> None:
    """Kills a mutant that stores an uncompilable pattern and crashes at tagging time."""
    with pytest.raises(Refusal, match="not a valid regex"):
        refuse(tmp_path, prose={"kind": {"defect": ["(unclosed"]}})


def test_an_empty_prose_pattern_list_is_refused(tmp_path: Path) -> None:
    """Kills a mutant rendering an empty list, which the action reads as 'always add'."""
    with pytest.raises(Refusal, match="names no pattern"):
        refuse(tmp_path, prose={"kind": {"defect": []}})


def test_a_prose_kind_yields_to_a_title_kind(tmp_path: Path) -> None:
    """Kills a mutant letting a weak prose word conflict away the title's declared kind."""
    config = manifest(tmp_path, prose={"kind": {"security": [r"\bsecurity\b"]}})
    found, unknown = derive(config, title="fix(transport): a chunk", body="a security hole")
    assert found == {"kind:defect", "area:transport"}
    assert unknown == []


def test_two_prose_kinds_are_one_conflict(tmp_path: Path) -> None:
    """Kills a mutant that keeps both kinds when only prose named them."""
    config = manifest(tmp_path, prose={"kind": {"defect": [r"\bdefect\b"], "security": [r"\bsecurity\b"]}})
    found, unknown = derive(config, body="a defect with a security angle")
    assert not any(label.startswith("kind:") for label in found)
    assert any("kind conflict" in token for token in unknown)


def test_a_field_kind_and_a_title_kind_are_one_conflict(tmp_path: Path) -> None:
    """Kills a mutant that lets a body field and a title type both keep a kind."""
    found, unknown = derive(manifest(tmp_path), title="fix(transport): a chunk", body="Kind: security")
    assert not any(label.startswith("kind:") for label in found)
    assert any("kind conflict" in token for token in unknown)


def _ssrf_prose_manifest(tmp_path: Path):
    """A manifest whose only prose rule is the SSRF kind."""
    return manifest(tmp_path, prose={"kind": {"security": [r"\bSSRF\b"]}})


def _frontier_prose_manifest(tmp_path: Path):
    """A manifest whose only prose rule is the frontier area."""
    return manifest(tmp_path, prose={"area": {"orchestration": [r"\bfrontier\b"]}})


def _pbkdf2_prose_manifest(tmp_path: Path):
    """A manifest whose only prose rule is the PBKDF2 auth-keys area."""
    return manifest(tmp_path, prose={"area": {"auth-keys": [r"\bPBKDF2\b"]}})


CARRIED_733 = ("kind:enhancement", "area:release", "severity:medium")
# #733's own sentence, which names SSRF inside a policy discussion.
SSRF_SENTENCE = "Every admission/SSRF invariant keeps biting untouched."


def test_a_carried_kind_suppresses_the_derived_one_and_reports_it(tmp_path: Path) -> None:
    """Kills a mutant planning a second kind beside the one the issue already carries (#733)."""
    config = _ssrf_prose_manifest(tmp_path)
    _number, add, _remove, unknown = plan(config, body=SSRF_SENTENCE, carried=CARRIED_733)
    assert not any(label.startswith("kind:") for label in add)
    assert any("kind conflict" in token for token in unknown)
    assert "kind:enhancement" not in add, "a hand-set label is never duplicated or replaced"


def test_a_carried_kind_equal_to_the_derived_one_is_no_conflict(tmp_path: Path) -> None:
    """Kills a mutant that reports a conflict when the issue already carries the derived kind."""
    config = _ssrf_prose_manifest(tmp_path)
    _number, add, _remove, unknown = plan(config, body=SSRF_SENTENCE, carried=("kind:security",))
    assert not any(label.startswith("kind:") for label in add), "already carried, so nothing to add"
    assert not unknown


def test_a_carried_area_does_not_suppress_another_area(tmp_path: Path) -> None:
    """Kills a mutant applying the carried rule to every family, not only single-valued ones."""
    config = manifest(tmp_path, prose={"area": {"storage": [r"\bsqlite\b"]}})
    _number, add, _remove, _unknown = plan(config, body="sqlite", carried=("area:release",))
    assert "area:storage" in add, "area admits one or more, so a carried area is no conflict"


NEGATED_FRONTIER = "stateless-surface rule NOT violated (auth infra, not caller frontier)."
OUT_OF_SCOPE_PBKDF2 = "The PBKDF2-raise half is OUT OF SCOPE (owner policy)."


def test_a_prose_word_inside_a_negated_sentence_is_quiet(tmp_path: Path) -> None:
    """Kills a mutant matching prose in `not caller frontier` (#1362)."""
    config = _frontier_prose_manifest(tmp_path)
    found, _unknown = derive(config, body=NEGATED_FRONTIER)
    assert "area:orchestration" not in found


def test_a_prose_word_before_an_out_of_scope_clause_is_quiet(tmp_path: Path) -> None:
    """Kills a mutant matching prose before `OUT OF SCOPE` on the same line (#2217)."""
    config = _pbkdf2_prose_manifest(tmp_path)
    found, _unknown = derive(config, body=OUT_OF_SCOPE_PBKDF2)
    assert "area:auth-keys" not in found


def test_an_affirmed_prose_word_still_tags(tmp_path: Path) -> None:
    """Control for both quiet rows: the same word without a negation must tag."""
    config = _pbkdf2_prose_manifest(tmp_path)
    found, _unknown = derive(config, body="The PBKDF2 iterations are 210k.")
    assert found == {"area:auth-keys"}


def test_a_remedy_acknowledges_the_label_the_issue_already_carries(tmp_path: Path) -> None:
    """Kills a mutant telling #733 it has no area while it carries area:release."""
    remedies = missing_fields(
        title="", body="", manifest=manifest(tmp_path), carried=frozenset({"area:release"})
    )
    area = next(remedy for remedy in remedies if remedy.startswith("no area:"))
    assert "area:release" in area, "the remedy names what is already carried"
    assert "area: <" in area, "and still names the choices, so it stays actionable"


def test_a_carried_alias_is_read_as_its_canonical_label(tmp_path: Path) -> None:
    """Kills a mutant comparing derived labels against raw carried aliases."""
    config = manifest(tmp_path, aliases=ALIASES)
    _number, add, remove, unknown = plan(config, body="Severity: medium", carried=("severity-minor",))
    assert "severity:medium" not in add, "the carried severity:low is invisible to a raw comparison"
    assert "severity:low" in add, "the alias still migrates to its canonical label"
    assert "severity-minor" in remove
    assert any("severity conflict" in token for token in unknown)


@pytest.mark.parametrize(
    ("body", "label"),
    [
        ("does nothing for the frontier", "area:orchestration"),
        ("isn\u2019t about the frontier", "area:orchestration"),
    ],
)
def test_a_contraction_or_nothing_is_a_negation(tmp_path: Path, body: str, label: str) -> None:
    """Kills a mutant whose negation list misses `nothing` or a typographic apostrophe."""
    config = _frontier_prose_manifest(tmp_path)
    found, _unknown = derive(config, body=body)
    assert label not in found
