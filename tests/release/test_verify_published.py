"""Verdict rows for the published-roster verifier: one planted input per failure class."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts.release import verify_published as module
from tests.release._scratch_repo import stand_up
from tests.release._verify_door import (
    NOW,
    RUN_URL,
    RUNNER,
    arrange,
    door,
    job,
    result,
    run_entry,
    workspace,
)

CONCLUSION_TAGS = ("crawlutron-v1.0.0", "one-v2.0.0")


def concluded(**kwargs) -> dict[str, object]:
    """Both roster legs at this commit, both concluded successfully."""
    return {"workflow_runs": [run_entry(tag, **kwargs) for tag in CONCLUSION_TAGS]}


def verdict_of(root: Path) -> tuple[int, tuple[str, ...]]:
    """The verdict as ``(code, lines)``, so a row reads the two halves by name."""
    return module.verdict(root)


def test_a_leg_queued_with_no_runner_past_the_threshold_is_named_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2301's cli leg sat fifty minutes with runner_name null and empty steps."""
    runs = {
        "workflow_runs": [
            run_entry("crawlutron-v1.0.0"),
            run_entry("one-v2.0.0", "queued", run_id=7, url=f"{RUN_URL}/7"),
        ]
    }
    execute, commands = door(runs, jobs_by_run={7: [job("Publish one to PyPI"), job("Run CI suite")]})
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_STALLED
    assert code not in {0, module.EXIT_PENDING, module.EXIT_MISSING}
    assert lines == (
        "stalled: one-v2.0.0 queued with no runner for 50 minutes (Publish one to PyPI, Run CI suite)",
    )
    assert [command[0] for command in commands] == ["gh", "gh"]
    assert not any("--dry-run" in command for command in commands)


def test_a_leg_in_progress_with_a_runner_stays_pending_not_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet for a stall: the threshold passed but a runner is serving the leg."""
    runs = {
        "workflow_runs": [
            run_entry("crawlutron-v1.0.0"),
            run_entry("one-v2.0.0", "in_progress", run_id=7),
        ]
    }
    execute, commands = door(runs, jobs_by_run={7: [job("Publish one to PyPI", "in_progress", RUNNER)]})
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_PENDING
    assert lines[0].startswith("still-pending: one-v2.0.0 is in_progress")
    assert not any("--dry-run" in command for command in commands)


def test_a_leg_waiting_on_its_environment_approval_is_pending_not_stalled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approval gate waits for a person, never for a runner, so it is no stall."""
    runs = {"workflow_runs": [run_entry("one-v2.0.0", "waiting", run_id=7)]}
    execute, _ = door(runs, jobs_by_run={7: [job("Publish one to PyPI", "waiting")]})
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_PENDING
    assert "one-v2.0.0 is waiting" in lines[0]


def test_a_leg_younger_than_the_threshold_with_no_runner_is_only_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Quiet for a stall: a run created minutes ago has no runner yet, and that is normal."""
    fresh = "2026-12-15T04:03:58Z"
    runs = {"workflow_runs": [run_entry("one-v2.0.0", "queued", run_id=7, created_at=fresh)]}
    execute, _ = door(runs, jobs_by_run={7: [job("Publish one to PyPI")]})
    arrange(monkeypatch, module, execute)

    code, _lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_PENDING
    assert code != module.EXIT_STALLED


def test_a_package_absent_from_the_index_names_it_and_the_leg_that_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concluded leg that failed never delivered its package: a publication defect."""
    runs = {
        "workflow_runs": [
            run_entry("crawlutron-v1.0.0"),
            run_entry("one-v2.0.0", conclusion="failure", url=f"{RUN_URL}/7"),
        ]
    }
    execute, commands = door(runs, absent=("one==2.0.0",))
    pauses: list[float] = []
    arrange(monkeypatch, module, execute, pauses)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_MISSING
    assert lines == (
        f"missing-from-index: one==2.0.0 (tag one-v2.0.0, run {RUN_URL}/7, its leg concluded failure)",
    )
    assert len(pauses) == module.INDEX_ATTEMPTS - 1
    assert not any(command[1] == "install" and "--dry-run" not in command for command in commands)


def test_a_tag_the_roster_never_dispatched_is_distinguishable_from_a_failed_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No run at this commit names the tag: the tag was never dispatched, and that is said."""
    execute, _ = door({"workflow_runs": [run_entry("crawlutron-v1.0.0")]}, absent=("one==2.0.0",))
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_MISSING
    assert lines == (
        "missing-from-index: one==2.0.0 (no release.yml run at this commit, the tag was never dispatched)",
    )


def test_a_package_its_leg_published_is_propagation_not_a_missing_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The leg concluded success and the index still lacks it: wait, do not blame the roster."""
    runs = {"workflow_runs": [run_entry("crawlutron-v1.0.0"), run_entry("one-v2.0.0", url=f"{RUN_URL}/7")]}
    execute, _ = door(runs, absent=("one==2.0.0",))
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_PROPAGATION
    assert lines == (f"propagation: index has not offered one==2.0.0 yet (tag one-v2.0.0, run {RUN_URL}/7)",)


def test_an_import_that_raises_is_its_own_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Published and installable is not importable; that failure carries its own code."""
    execute, commands = door(concluded(), broken=("one_mod",))
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_IMPORT
    assert lines == ("import-broken: one_mod: ModuleNotFoundError: No module named 'one_mod'",)
    assert any(command[1] == "install" and "--dry-run" not in command for command in commands)


def test_an_install_the_index_cannot_satisfy_is_its_own_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every spec exists and one dependency does not: the graph, not the roster, failed."""
    execute, _ = door(concluded(), install_error="ERROR: No matching distribution found for idna==99")
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_INSTALL
    assert lines == ("install-failed: ERROR: No matching distribution found for idna==99",)


def test_every_package_published_and_importable_is_one_line_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quiet row: components first, the umbrella last, one line per published package."""
    execute, commands = door(concluded())
    arrange(monkeypatch, module, execute)

    code, lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_OK
    assert lines == ("ok: one==2.0.0", "ok: crawlutron==1.0.0")
    installs = [command for command in commands if command[1] == "install" and "--dry-run" not in command]
    assert [command[3:] for command in installs] == [["one==2.0.0", "crawlutron==1.0.0"]]


def test_the_probe_budget_is_bounded_and_never_waits_for_a_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A spec offered on the second probe is quiet, and the window has a fixed ceiling."""
    execute, _ = door(concluded())
    attempts: list[int] = []

    def flaky(command: list[str]) -> subprocess.CompletedProcess[str]:
        if "--dry-run" in command:
            attempts.append(1)
            return result(1 if len(attempts) == 1 else 0)
        return execute(command)

    arrange(monkeypatch, module, flaky)

    assert verdict_of(workspace(tmp_path))[0] == module.EXIT_OK
    assert len(attempts) == 2


def test_the_five_failure_classes_never_share_a_code_or_a_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stalled, never-dispatched, lagging, import-broken and install-broken stay apart."""
    root = workspace(tmp_path)

    def one(reply, **kwargs) -> tuple[int, tuple[str, ...]]:
        execute, _ = door(reply, **kwargs)
        arrange(monkeypatch, module, execute)
        return verdict_of(root)

    verdicts = (
        one(
            {"workflow_runs": [run_entry("one-v2.0.0", "queued", run_id=7)]},
            jobs_by_run={7: [job("Publish one to PyPI")]},
        ),
        one({"workflow_runs": [run_entry("crawlutron-v1.0.0")]}, absent=("one==2.0.0",)),
        one(concluded(), absent=("one==2.0.0",)),
        one(concluded(), broken=("one_mod",)),
        one(concluded(), install_error="ERROR: conflict"),
    )

    assert [code for code, _lines in verdicts] == [
        module.EXIT_STALLED,
        module.EXIT_MISSING,
        module.EXIT_PROPAGATION,
        module.EXIT_IMPORT,
        module.EXIT_INSTALL,
    ]
    starters = [lines[0].split(":", 1)[0] for _code, lines in verdicts]
    assert starters == ["stalled", "missing-from-index", "propagation", "import-broken", "install-failed"]


@pytest.mark.parametrize("missing_field", ["status", "created_at"])
def test_a_run_the_api_describes_oddly_is_pending_not_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, missing_field: str
) -> None:
    """An unreadable run state blocks the verdict instead of passing as concluded or stalled."""
    entry = run_entry("one-v2.0.0", "queued", run_id=7)
    entry.pop(missing_field)
    execute, commands = door({"workflow_runs": [entry]}, jobs_by_run={7: [job("Publish one to PyPI")]})
    arrange(monkeypatch, module, execute)

    code, _lines = verdict_of(workspace(tmp_path))

    assert code == module.EXIT_PENDING
    assert code != module.EXIT_STALLED
    assert commands[0][0] == "gh"


def test_a_reply_from_another_workflow_is_not_a_release_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reading ci.yml's runs as the roster's would report a queue that publishes nothing."""
    entry = run_entry("one-v2.0.0", path=".github/workflows/ci.yml")
    execute, _ = door({"workflow_runs": [entry]})
    arrange(monkeypatch, module, execute)

    with pytest.raises(module.Refusal, match="no release.yml run"):
        verdict_of(workspace(tmp_path))


@pytest.mark.parametrize(
    "reply",
    [result(1, "gh: Not Found (HTTP 404)"), result(0, stdout="not json")],
    ids=["unreadable", "unparseable"],
)
def test_an_unreadable_action_list_refuses_rather_than_calling_packages_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: subprocess.CompletedProcess[str]
) -> None:
    """No roster state means no verdict; exit 2 names the cause instead of blaming an index."""
    monkeypatch.setenv("HEAD_SHA", "a" * 40)
    monkeypatch.setenv("GITHUB_REPOSITORY", "adambarber/crawlutron")
    monkeypatch.setattr(module, "_execute", lambda command: reply)

    with pytest.raises(module.Refusal):
        verdict_of(workspace(tmp_path))


def test_the_roster_comes_from_the_tags_never_a_hand_list(tmp_path: Path) -> None:
    """Both published names are derived from the commit's tags, components first."""
    packages = module.released_packages(workspace(tmp_path))

    assert [module.spec_of(package) for package in packages] == ["one==2.0.0", "crawlutron==1.0.0"]
    assert [package["tag"] for package in packages] == ["one-v2.0.0", "crawlutron-v1.0.0"]


def test_a_commit_with_no_roster_tag_refuses(tmp_path: Path) -> None:
    """An untagged commit has nothing to verify; it is refused, not reported green."""
    with pytest.raises(module.Refusal, match="no roster tag"):
        module.released_packages(stand_up(tmp_path / "untagged"))


def test_main_prints_annotations_and_exits_with_the_verdict_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pass is a notice per package, a failure an error, and a refusal exit 2."""
    root = workspace(tmp_path)
    execute, _ = door(concluded())
    arrange(monkeypatch, module, execute)
    real_verdict = module.verdict
    monkeypatch.setattr(module, "verdict", lambda: real_verdict(root))

    assert module.main() == module.EXIT_OK
    assert capsys.readouterr().out.splitlines() == [
        "::notice::ok: one==2.0.0",
        "::notice::ok: crawlutron==1.0.0",
    ]

    execute, _ = door(concluded(), absent=("one==2.0.0",))
    monkeypatch.setattr(module, "_execute", execute)
    assert module.main() == module.EXIT_PROPAGATION
    assert (
        capsys.readouterr()
        .out.splitlines()[-1]
        .startswith("::warning::propagation: index has not offered one==2.0.0 yet")
    )

    monkeypatch.setattr(module, "verdict", lambda: (_ for _ in ()).throw(module.Refusal("no roster state")))
    assert module.main() == module.EXIT_USAGE
    assert capsys.readouterr().err == "refused: no roster state\n"


def test_a_stalled_leg_is_annotated_as_an_error_never_a_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The annotation level carries the verdict class, so a stall is never a quiet notice."""
    root = workspace(tmp_path)
    runs = {"workflow_runs": [run_entry("one-v2.0.0", "queued", run_id=7)]}
    execute, _ = door(runs, jobs_by_run={7: [job("Publish one to PyPI")]})
    arrange(monkeypatch, module, execute)
    real_verdict = module.verdict
    monkeypatch.setattr(module, "verdict", lambda: real_verdict(root))

    assert module.main() == module.EXIT_STALLED
    assert capsys.readouterr().out.startswith("::error::stalled: one-v2.0.0 queued with no runner")


def test_the_verifier_never_writes_to_a_registry_tag_or_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read-only against the index: no publish, upload, tag or release-creation command."""
    execute, commands = door(concluded(), broken=("one_mod",), install_error="ERROR: boom")
    arrange(monkeypatch, module, execute)

    verdict_of(workspace(tmp_path))

    written = " ".join(" ".join(command) for command in commands)
    for verb in ("publish", "upload", "twine", "git tag", "release create", "docker"):
        assert verb not in written
    assert commands[0][0] == "gh"


def test_the_age_reader_accepts_a_naive_stamp_and_rejects_a_bad_one() -> None:
    """A record without a zone is read as UTC; an unparseable one degrades to unknown."""
    assert module._age_minutes("2026-12-15T03:18:58", NOW) == 50
    assert module._age_minutes("2026-12-15T03:18:58Z", NOW) == 50
    assert module._age_minutes("not a stamp", NOW) is None
