"""The label decisions: which labels an issue earns, what a migration removes, what a sync refuses."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.labels_manifest import (
    Refusal,
    alias_carriers,
    allow,
    families,
    load_config,
    milestone_prefix,
    missing_fields,
    protects,
    sync_plan,
)
from tests._labels_fixtures import ALIASES, derive, manifest, plan, refuse


def test_the_shipped_manifest_is_the_whole_live_vocabulary() -> None:
    """Every label the repo carries is in the allow-list, and every label other tools own is protected."""
    config = load_config()
    must_exist = {
        "autorelease: pending",
        "dependencies",
        "github_actions",
        "python:uv",
        "Picked Up By Opencode Agent",
        "kind:defect",
        "area:transport",
        "severity:high",
        "managed:tagger",
    }
    assert must_exist <= allow(config), "every label the repository carries is in the allow-list"
    assert protects(config, "autorelease: pending")
    assert protects(config, "autorelease: tagged")
    assert protects(config, "dependencies")
    assert protects(config, "github_actions")
    assert protects(config, "python:uv")
    assert not protects(config, "kind:defect")


def test_the_shipped_manifest_retires_the_milestone_family() -> None:
    """Kills a mutant that re-allow-lists a retired label, so a sync recreates the dead family."""
    config = load_config()
    prefix = milestone_prefix(config)
    assert prefix == "milestone:", "the migration reads this prefix, so its value is pinned"
    assert not any(label.startswith(prefix) for label in allow(config)), (
        "the field owns the record now; a label in the allow-list would come back on sync"
    )
    assert not protects(config, f"{prefix}M5 Tests"), "nothing is left to protect"


def test_an_empty_milestone_section_reads_as_absent(tmp_path: Path) -> None:
    """Kills a mutant that refuses `milestone: {}` while `milestone:` null is the default."""
    assert milestone_prefix(manifest(tmp_path, milestone={})) == "milestone:"
    assert milestone_prefix(manifest(tmp_path, milestone=None)) == "milestone:"


def test_a_sync_never_creates_a_label_the_protect_list_owns(tmp_path: Path) -> None:
    """Kills a mutant that recreates a protected label a finished migration deleted."""
    create, _update, _delete = sync_plan({}, manifest(tmp_path), {})
    assert "milestone:M1 Security & isolation" not in create, "a protected name is never created"
    assert "managed:tagger" in create, "the marker is ours, so a sync does create it"


TEMPLATE_BODY = "kind: defect\nseverity: medium\narea: transport\n"


def test_the_three_lines_a_template_ships_reach_their_labels(tmp_path: Path) -> None:
    """Kills a mutant that knows a rendered form section but not the body's own field lines."""
    labelled, unknown = derive(manifest(tmp_path), body=TEMPLATE_BODY)
    assert labelled == {"kind:defect", "severity:medium", "area:transport"}
    assert unknown == [], "every template choice is a label the vocabulary owns"
    assert missing_fields(title="", body=TEMPLATE_BODY, manifest=manifest(tmp_path)) == ()


def test_a_template_body_left_part_blank_is_tagged_and_told_what_is_missing(tmp_path: Path) -> None:
    """Kills a mutant that abandons the whole body, or stays silent, when one field is blank."""
    blank_area = "kind: defect\nseverity: medium\narea: \n"
    config = manifest(tmp_path)
    labelled, unknown = derive(config, body=blank_area)
    assert labelled == {"kind:defect", "severity:medium"}, "a blank field tags nothing, the rest still tags"
    assert unknown == [], "a blank value is not a typo to report"
    remedies = missing_fields(title="", body=blank_area, manifest=config)
    assert len(remedies) == 1, "exactly the blank field gets a remedy"
    assert "no area: field" in remedies[0]
    assert "area: <" in remedies[0], "the remedy names the choices, so it is actionable as written"


def test_a_sync_keeps_a_label_only_the_protect_list_owns(tmp_path: Path) -> None:
    """Kills a mutant whose `protects` returns False, deleting a label kept for a future migration."""
    config = manifest(
        tmp_path, protect={"names": ["kept-for-later"], "prefixes": ["autorelease:", "milestone:"]}
    )
    repo = {"kept-for-later": ("ededed", ""), "autorelease: tagged": ("ededed", "")}
    assert not allow(config) & frozenset(repo), "neither label may be in the allow-list for this row"
    _create, _update, delete = sync_plan(repo, config, {})
    assert delete == frozenset(), "a sync must never delete a label the protect list owns"


@pytest.mark.parametrize("field", sorted(families(load_config())))
def test_the_shipped_manifest_tags_every_structured_heading(field: str) -> None:
    """Kills a mutant whose inline pattern omits a declared family, so no heading for it can tag."""
    config = load_config()
    prefix, values, _synonyms, _single = families(config)[field]
    value = sorted(values)[0]
    heading = field.replace("-", " ").title()
    found, unknown = derive(config, body=f"{heading}: {value}")
    assert found == {f"{prefix}{value}"}, f"`{heading}: {value}` must tag {prefix}{value}"
    assert unknown == []


def test_a_field_line_tags_the_family_value_from_a_synonym(tmp_path: Path) -> None:
    """Kills a mutant dropping the synonym table: `Moderate` would tag nothing."""
    found, _unknown = derive(manifest(tmp_path), body="Severity: Moderate")
    assert found == {"severity:medium"}


def test_a_field_with_no_owned_value_is_reported_and_tags_nothing(tmp_path: Path) -> None:
    """Kills a mutant that invents a label for an unowned token."""
    found, unknown = derive(manifest(tmp_path), body="Severity: blocker")
    assert found == set()
    assert unknown == ["severity blocker"]


def test_two_severities_are_a_conflict_that_tags_nothing(tmp_path: Path) -> None:
    """Kills a mutant ignoring `single`: four severities would be tagged at once."""
    found, unknown = derive(manifest(tmp_path), body="Severity: high, medium")
    assert "severity:high" not in found and "severity:medium" not in found
    assert any("conflict" in token for token in unknown)


def test_a_comma_list_expands_every_value_it_names(tmp_path: Path) -> None:
    """Kills a mutant that stops at the first token of `Area: transport, tests`."""
    found, _unknown = derive(manifest(tmp_path), body="Area: transport, tests")
    assert found == {"area:transport", "area:tests"}


def test_a_conventional_title_types_the_issue_and_its_scope(tmp_path: Path) -> None:
    """Kills a mutant reading the type token but not the scope in parentheses."""
    found, _unknown = derive(manifest(tmp_path), title="fix(transport): a dropped chunk")
    assert found == {"kind:defect", "area:transport"}


def test_a_title_scope_outside_the_vocabulary_is_reported(tmp_path: Path) -> None:
    """Kills a mutant that invents `area:ci` for a scope the repository does not own."""
    found, unknown = derive(manifest(tmp_path), title="fix(ci): a flake")
    assert found == {"kind:defect"}
    assert unknown == ["scope ci"]


def test_a_title_with_no_conventional_prefix_derives_nothing(tmp_path: Path) -> None:
    """Kills a mutant that reads a type out of a title that has none."""
    found, unknown = derive(manifest(tmp_path), title="Loose title with no prefix")
    assert found == set()
    assert unknown == []


def test_a_trailing_comma_in_the_scope_list_is_ignored(tmp_path: Path) -> None:
    """Kills a mutant that tags `area:` from the empty token of `fix(transport,):`."""
    found, unknown = derive(manifest(tmp_path), title="fix(transport,): a chunk")
    assert found == {"kind:defect", "area:transport"}
    assert unknown == []


def test_a_hand_set_label_is_never_in_the_plan_removals(tmp_path: Path) -> None:
    """Kills a mutant that strips labels the tagger did not derive."""
    _number, add, remove, _unknown = plan(manifest(tmp_path), carried=("Picked Up By Opencode Agent",))
    assert not remove
    assert not add, "nothing to write, so no edit call and no marker"


def test_the_marker_rides_any_plan_that_writes(tmp_path: Path) -> None:
    """Kills a mutant writing derived labels without the ownership marker."""
    _number, add, _remove, _unknown = plan(manifest(tmp_path), body="Kind: defect")
    assert add == {"kind:defect", "managed:tagger"}


def test_an_alias_is_migrated_to_its_canonical_label(tmp_path: Path) -> None:
    """Kills a mutant that leaves the old name as well as the canonical one."""
    config = manifest(tmp_path, aliases=ALIASES)
    _number, add, remove, _unknown = plan(config, carried=("severity-minor",))
    assert remove == {"severity-minor"}
    assert add == {"severity:low", "managed:tagger"}


def test_carriers_are_counted_from_the_issue_corpus(tmp_path: Path) -> None:
    """Kills a mutant that counts labels instead of issues carrying them."""
    config = manifest(tmp_path, aliases=ALIASES)
    labelled = [frozenset({"severity-minor"}), frozenset({"severity-minor"}), frozenset()]
    assert alias_carriers(config, labelled) == {"severity-minor": 2}


def test_a_sync_refuses_while_an_alias_still_has_carriers(tmp_path: Path) -> None:
    """Kills a mutant that deletes the old label while issues still carry it."""
    config = manifest(tmp_path, aliases=ALIASES)
    with pytest.raises(Refusal, match="carriers remain"):
        sync_plan({"severity-minor": ("ededed", "")}, config, {"severity-minor": 3})


def test_a_sync_never_deletes_a_protected_label(tmp_path: Path) -> None:
    """Kills a mutant deleting `autorelease:*` (a duplicate release PR) or an unused `milestone:*`."""
    repo = {
        "autorelease: blocked": ("ededed", ""),
        "milestone:M9 Unlisted": ("1D76DB", ""),
        "dependencies": ("0366d6", ""),
        "stray-label": ("ffffff", ""),
    }
    _create, _update, delete = sync_plan(repo, manifest(tmp_path), {})
    assert delete == {"stray-label"}, "only an unprotected name outside the allow-list goes"


def test_a_sync_deletes_a_retired_label_only_at_zero_carriers() -> None:
    """Kills a mutant deleting a retired label an issue still carries, losing the record."""
    config = load_config()
    stale = {"milestone:M5 Tests": ("1D76DB", "")}
    assert sync_plan(stale, config, {})[2] == frozenset(stale), "an emptied retired label is deletable"
    with pytest.raises(Refusal, match="still carried by issues"):
        sync_plan(stale, config, {}, retired_carriers={"milestone:M5 Tests": 1})


def test_a_sync_plans_creates_and_updates_from_the_manifest(tmp_path: Path) -> None:
    """Kills a mutant that compares names alone, never the colour or description."""
    create, update, delete = sync_plan(
        {"kind:defect": ("000000", "a stale description")}, manifest(tmp_path), {}
    )
    assert "kind:defect" in update
    assert "managed:tagger" in create
    assert "managed:tagger" not in delete


REFUSALS: list[tuple[str, dict[str, object], str]] = [
    ("no labels section", {"labels": None}, "labels is not a mapping"),
    (
        "a label entry is not a mapping",
        {"labels": {"kind:defect": "ededed"}},
        "labels.kind:defect is not a mapping",
    ),
    (
        "a label has no colour",
        {"labels": {"kind:defect": {"description": ""}}},
        "labels.kind:defect.color is not a string",
    ),
    ("no field families", {"fields": {}}, "fields is empty"),
    (
        "a family with no allow-list member",
        {
            "fields": {
                "kind": {"prefix": "kind:", "synonyms": {}},
                "mood": {"prefix": "mood:", "synonyms": {}},
            }
        },
        "names no label beginning",
    ),
    (
        "a synonym target that is not a value",
        {"fields": {"kind": {"prefix": "kind:", "synonyms": {"bad": "nope"}}}},
        "not a kind: value",
    ),
    (
        "a title type mapping to an unowned label",
        {"title": {"pattern": "^x", "types": {"fix": "kind:nope"}, "scopes": {}}},
        "which the allow-list does not name",
    ),
    (
        "a title pattern that is not a string",
        {"title": {"pattern": 5, "types": {"fix": "kind:defect"}, "scopes": {}}},
        "title.pattern is not a string",
    ),
    (
        "an alias outside the allow-list",
        {"aliases": {"old-name": "kind:nope"}},
        "which the allow-list does not name",
    ),
    ("an alias of a canonical label", {"aliases": {"severity:low": "kind:defect"}}, "is canonical too"),
    ("a marker outside the allow-list", {"marker": "managed:nobody"}, "so a sync would delete it"),
    (
        "an inline pattern with a hand-typed alternation",
        {"inline": r"(?P<field>kind|area|severity)\s*:\s*(?P<value>[a-z-]+)"},
        "does not name {fields}",
    ),
    (
        "an inline pattern the engine rejects",
        {"inline": r"(?P<field>{fields}"},
        "inline is not a valid regex",
    ),
    (
        "a title scope mapping to an unowned label",
        {"title": {"pattern": "^x", "types": {}, "scopes": {"admit": "area:nope"}}},
        "which the allow-list does not name",
    ),
    (
        "a protected name that is not a list",
        {"protect": {"names": "dependencies", "prefixes": []}},
        "is not a list",
    ),
    ("a milestone section that is not a mapping", {"milestone": []}, "milestone is not a mapping"),
    (
        "a milestone prefix naming no allow-list label",
        {"milestone": {"prefix": "mood:"}},
        "names no label in the allow-list",
    ),
    (
        "a milestone prefix a sync could delete",
        {
            "milestone": {"prefix": "milestone:"},
            "protect": {"names": ["dependencies"], "prefixes": ["autorelease:"]},
        },
        "is not protected",
    ),
]


@pytest.mark.parametrize(("case", "overrides", "message"), REFUSALS, ids=[case for case, _, _ in REFUSALS])
def test_a_manifest_that_could_not_be_applied_safely_is_refused(
    tmp_path: Path, case: str, overrides: dict[str, object], message: str
) -> None:
    """Kills a mutant that drops one validation, letting an unsafe manifest load."""
    with pytest.raises(Refusal, match=re.escape(message)):
        refuse(tmp_path, **overrides)


def test_a_manifest_that_cannot_be_parsed_is_refused(tmp_path: Path) -> None:
    """Kills a mutant letting a YAML error escape as a traceback instead of `refused:`."""
    path = tmp_path / "labels.yml"
    path.write_text("labels: [unclosed", encoding="utf-8")
    with pytest.raises(Refusal, match="could not be read"):
        load_config(path)


def test_a_missing_manifest_is_refused(tmp_path: Path) -> None:
    """Kills a mutant letting an unreadable path escape as an OSError traceback."""
    with pytest.raises(Refusal, match="could not be read"):
        load_config(tmp_path / "absent.yml")


def test_a_label_quoted_in_backticks_is_a_mention_not_a_declaration(tmp_path: Path) -> None:
    """Kills a mutant reading the vocabulary table of an issue that quotes label names."""
    found, unknown = derive(manifest(tmp_path), body="| namespaced | `kind:defect`, `severity:high` | 50 |")
    assert found == set()
    assert unknown == []


def test_a_fenced_block_is_not_a_declaration(tmp_path: Path) -> None:
    """Kills a mutant scanning a pasted transcript as if it were the issue's fields."""
    found, unknown = derive(manifest(tmp_path), body="```text\nKind: defect\nSeverity: high\n```")
    assert found == set()
    assert unknown == []


@pytest.mark.parametrize("name", ["dependencies", "github_actions", "python:uv"])
def test_every_dependabot_label_is_protected_by_name(tmp_path: Path, name: str) -> None:
    """Kills a mutant that protects only the first name in the list."""
    assert protects(manifest(tmp_path), name)


def test_a_protected_name_is_matched_exactly_not_by_prefix(tmp_path: Path) -> None:
    """Kills a mutant that protects `python:uv` as a prefix and so keeps `python:uvx`."""
    config = manifest(tmp_path)
    assert not protects(config, "python:uvx")
    assert not protects(config, "dependencies-bot")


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
