"""The milestone migration: which label maps to which milestone, and what `--apply` writes."""

from __future__ import annotations

import json
import runpy
import subprocess
import sys
from collections.abc import Sequence

import pytest

import scripts.labels_milestones as milestones_module
from scripts.labels import GhError
from scripts.labels_manifest import Refusal, allow, load_config, milestone_prefix
from scripts.labels_milestones import counts, main, mapping, resolve, rows
from tests._labels_fixtures import Stub
from tests.chokepoint_paths import REPO_ROOT

#: The nine milestone titles the API served on 2026-12-13; a fixture, not a live read.
LIVE_TITLES = [
    (1, "M1 Security & isolation"),
    (2, "M2 Correctness & reliability"),
    (3, "M3 Concrete types everywhere"),
    (4, "M4 Invariants & gates"),
    (5, "M5 Tests: adversarial, public-interface, lean"),
    (6, "M6 Docs, brand, open-source readiness"),
    (7, "M7 Release engineering"),
    (8, "v1.0 Open-source release"),
    (9, "M8 Collapse: one declaration per concept"),
]

#: The labels the migration retired: kept so a stale label still settles.
LIVE_LABELS = {
    "milestone:M1 Security & isolation": 1,
    "milestone:M2 Correctness & reliability": 2,
    "milestone:M5 Tests": 5,
    "milestone:M7 Release engineering": 7,
}

PREFIX = "milestone:"

TITLE = "M1 Security & isolation"
CARRIER = [{"number": 7, "labels": [{"name": f"{PREFIX}{TITLE}"}], "milestone": None}]


def test_every_retired_milestone_label_maps_onto_a_live_milestone_title() -> None:
    """Kills a resolver that drops the prefix branch, leaving `M5 Tests` without a milestone."""
    config = load_config()
    prefix = milestone_prefix(config)
    matches, problems = mapping(sorted(LIVE_LABELS), prefix, LIVE_TITLES)
    assert problems == (), f"every retired milestone label must settle: {problems}"
    assert {label: number for label, number, _how in matches} == LIVE_LABELS
    assert not any(label.startswith(prefix) for label in allow(config)), (
        "the family is retired: the allow-list must not carry it, or a sync would recreate it"
    )


def test_a_label_that_names_a_title_prefix_maps_to_that_one_milestone() -> None:
    """Kills a mutant that only accepts an exact title equality, so `M5 Tests` maps to nothing."""
    match, candidates = resolve("milestone:M5 Tests", PREFIX, LIVE_TITLES)
    assert match == ("milestone:M5 Tests", 5, "prefix")
    assert candidates == ()


def test_two_milestones_continuing_one_stem_are_reported_not_guessed() -> None:
    """Kills a mutant that takes the first loose candidate and quietly writes the wrong field."""
    match, candidates = resolve("milestone:M5", PREFIX, [(5, "M5: Tests"), (6, "M5: Docs")])
    assert match is None, "a label two milestones could claim is reported, never written"
    assert candidates == (5, 6)


def test_one_issue_naming_two_milestone_labels_is_refused() -> None:
    """Kills a mutant that lets set iteration pick the winner of two contradictory labels."""
    mapped = {"milestone:M1 Security & isolation": 1, "milestone:M2 Correctness & reliability": 2}
    corpus = [(7, frozenset(mapped), None)]
    with pytest.raises(Refusal, match="names 2 milestones"):
        rows(corpus, mapped)


def test_the_dry_run_is_the_default_and_writes_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills a mutant whose bare invocation applies: a reviewed plan is the default."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones=[[{"number": 1, "title": TITLE}]])
    stub.pages = [CARRIER]
    assert main([], runner=stub) == 0
    assert stub.patches == []
    assert [argv for argv in stub.calls if argv[:2] == ["label", "delete"]] == []
    assert f"#7 +milestone #1 {TITLE}" in capsys.readouterr().out


def test_a_label_no_milestone_title_settles_is_refused_before_any_write(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Kills a mutant that maps an unknown label to the nearest milestone and writes it."""
    stub = Stub(labels=[{"name": "milestone:M9 Unlisted"}], milestones=[[{"number": 1, "title": TITLE}]])
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == [] and stub.writes == [], "an unmappable label writes nothing"
    assert "matches no single milestone" in capsys.readouterr().out


def test_a_milestone_listing_that_is_not_a_page_list_is_refused() -> None:
    """Kills a mutant iterating a scalar milestone payload, crashing instead of refusing."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones={"not": "a list"})
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == []


def test_an_issue_field_that_disagrees_with_its_label_is_refused() -> None:
    """Kills a mutant that overwrites a field a human already set, losing that decision."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones=[[{"number": 1, "title": TITLE}]])
    stub.pages = [[{"number": 7, "labels": [{"name": f"{PREFIX}{TITLE}"}], "milestone": {"number": 3}}]]
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == [] and stub.writes == []


def test_the_shared_door_retries_a_transient_failure() -> None:
    """Kills a mutant that re-implements the call and retries no rate limit."""
    stub = Stub(
        labels=[{"name": f"{PREFIX}{TITLE}"}],
        milestones=[[{"number": 1, "title": TITLE}]],
        failures=["You have exceeded a secondary rate limit"],
    )
    assert main([], runner=stub) == 0
    assert len([argv for argv in stub.calls if argv[:2] == ["label", "list"]]) == 2


def test_both_modes_at_once_is_a_usage_error() -> None:
    """Kills a mutant that silently prefers the write when `--dry-run` was also given."""
    with pytest.raises(SystemExit) as caught:
        main(["--apply", "--dry-run"], runner=Stub())
    assert caught.value.code == 2


def test_no_milestone_label_live_is_a_no_op(capsys: pytest.CaptureFixture[str]) -> None:
    """Kills a mutant that reads the issue corpus before noticing there is nothing to migrate."""
    stub = Stub(labels=[{"name": "kind:defect"}])
    assert main(["--apply"], runner=stub) == 0
    assert stub.calls == [["label", "list", "--limit", "500", "--json", "name,color,description"]]
    assert "nothing to migrate" in capsys.readouterr().out


def test_a_milestone_page_that_is_not_a_list_is_refused() -> None:
    """Kills a mutant iterating a scalar page, crashing instead of refusing a shape it cannot trust."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones=[[{"number": 1, "title": TITLE}], 5])
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == []


def test_a_milestone_entry_without_a_number_is_refused() -> None:
    """Kills a mutant keying a milestone on a title alone, mapping every label to `None`."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones=[[{"title": TITLE}]])
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == []


def test_an_issue_page_that_is_not_a_list_is_refused() -> None:
    """Kills a mutant trusting a carrier census it never shape-checked."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones=[[{"number": 1, "title": TITLE}]])
    stub.pages = [5]
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == []


def test_the_issue_listing_that_is_not_a_page_list_is_refused() -> None:
    """Kills a mutant iterating one flat listing as if it were pages of one."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones=[[{"number": 1, "title": TITLE}]])
    stub.pages = 5
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == []


def test_the_module_entry_point_runs_main(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a mutant that defines the entry point but never runs it."""
    monkeypatch.setattr(sys, "argv", ["labels_milestones", "--help"])
    module = milestones_module.__file__
    assert module is not None
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(module, run_name="__main__")
    assert caught.value.code == 0


def test_an_issue_entry_that_is_not_an_object_is_refused() -> None:
    """Kills a mutant reading a bare number as an issue and writing its milestone."""
    stub = Stub(labels=[{"name": f"{PREFIX}{TITLE}"}], milestones=[[{"number": 1, "title": TITLE}]])
    stub.pages = [[7]]
    assert main(["--apply"], runner=stub) == 2
    assert stub.patches == []


def test_the_script_runs_as_the_workflow_invokes_it() -> None:
    """Kills a mutant whose entry point only works inside pytest's import path."""
    done = subprocess.run(
        [sys.executable, "-m", "scripts.labels_milestones", "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0
    assert "usage: labels_milestones" in done.stdout


def test_counts_tallies_issues_not_labels() -> None:
    """Kills a mutant that counts one issue twice, or a label count instead of a carrier count."""
    corpus = [
        (7, frozenset({"milestone:M1 Security & isolation", "milestone:M2 Correctness & reliability"}), None),
        (8, frozenset({"milestone:M1 Security & isolation"}), None),
    ]
    assert counts(corpus) == {
        "milestone:M1 Security & isolation": 2,
        "milestone:M2 Correctness & reliability": 1,
    }


class Repo:
    """A stateful `gh` double: a PATCH moves the field, a label edit moves the carrier."""

    def __init__(
        self,
        labels: Sequence[str],
        titles: Sequence[tuple[int, str]],
        issues: Sequence[tuple[int, frozenset[str], int | None]],
        *,
        removal: bool = True,
    ) -> None:
        self.label_objects = [{"name": name} for name in labels]
        self.titles = list(titles)
        self.carried = {number: set(names) for number, names, _field in issues}
        self.fields = {number: field for number, _names, field in issues}
        self.removal = removal
        self.calls: list[list[str]] = []

    def field_of(self, number: int) -> int | None:
        """The milestone number the double now holds for one issue."""
        return self.fields[number]

    def first_call(self, *prefix: str) -> int:
        """The call index of the first call matching ``prefix``."""
        return next(index for index, argv in enumerate(self.calls) if tuple(argv[: len(prefix)]) == prefix)

    def calls_with(self, *prefix: str) -> list[list[str]]:
        """Every recorded call matching ``prefix``."""
        return [argv for argv in self.calls if tuple(argv[: len(prefix)]) == prefix]

    def _corpus(self) -> str:
        """The issue listing the migration reads back after writing."""
        rows = [
            {
                "number": number,
                "labels": [{"name": name} for name in sorted(self.carried[number])],
                "milestone": None if self.fields[number] is None else {"number": self.fields[number]},
            }
            for number in sorted(self.carried)
        ]
        return json.dumps([rows])

    def __call__(self, argv: Sequence[str]) -> str:
        self.calls.append(list(argv))
        if argv[:2] == ["label", "list"]:
            return json.dumps(self.label_objects)
        if argv[:2] == ["label", "delete"]:
            self.label_objects = [entry for entry in self.label_objects if entry["name"] != argv[2]]
            return ""
        if argv[:2] == ["issue", "edit"]:
            if self.removal:
                self.carried[int(argv[2])] -= {name for name in argv[4].split(",")}
            return ""
        if argv[0] == "api" and "PATCH" in argv:
            self.fields[int(argv[3].rsplit("/", 1)[-1])] = int(argv[5].split("=", 1)[1])
            return "{}"
        if argv[0] == "api" and any("milestones" in part for part in argv):
            return json.dumps([[{"number": number, "title": title} for number, title in self.titles]])
        if argv[0] == "api":
            return self._corpus()
        raise GhError(f"unexpected call: {argv}")


def test_apply_sets_the_field_then_drops_the_label_then_deletes_it() -> None:
    """Kills a mutant that deletes the label before the field is written, losing the record."""
    repo = Repo([f"{PREFIX}{TITLE}"], [(1, TITLE)], [(7, frozenset({f"{PREFIX}{TITLE}"}), None)])
    assert main(["--apply"], runner=repo) == 0
    assert repo.field_of(7) == 1, "the field is the record the label used to be"
    assert repo.first_call("api", "-X") < repo.first_call("issue", "edit")
    assert repo.first_call("issue", "edit") < repo.first_call("label", "delete")
    assert repo.label_objects == [], "the emptied label is deleted last"


def test_apply_refuses_the_delete_while_a_carrier_still_reads() -> None:
    """Kills a mutant that deletes on the pre-write census instead of a fresh zero-carrier read."""
    repo = Repo(
        [f"{PREFIX}{TITLE}"], [(1, TITLE)], [(7, frozenset({f"{PREFIX}{TITLE}"}), None)], removal=False
    )
    assert main(["--apply"], runner=repo) == 2
    assert repo.field_of(7) == 1, "the field write stands; only the delete is gated"
    assert repo.calls_with("label", "delete") == []


def test_an_already_fielded_carrier_only_loses_its_label() -> None:
    """Kills a mutant that rewrites a field the migration already set on a rerun."""
    repo = Repo([f"{PREFIX}{TITLE}"], [(1, TITLE)], [(7, frozenset({f"{PREFIX}{TITLE}"}), 1)])
    assert main(["--apply"], runner=repo) == 0
    assert repo.calls_with("api", "-X") == [], "an already-fielded issue needs no field write"
    assert repo.label_objects == []
