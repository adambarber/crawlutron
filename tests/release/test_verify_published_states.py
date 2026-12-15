"""One classifier, every world it can name, measured through the production verdict (#2301).

Two legs identical but for the parseability of ``created_at`` once took different codes, and
three exit-4 worlds matched no clause of the runbook: each row here names its own world.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.release import verify_published as module
from tests.release._verify_door import CREATED, NOW, RUNNER, door, job, result, run_entry
from tests.release._verify_rows import judged, pending_reply, pending_word, running_jobs

#: A stamp the API cannot be asked to produce: the leg's age is unknown, never zero.
MANGLED_STAMP = "not a stamp"
#: The stamp of a leg created minutes before the frozen clock: still inside its 45 minutes.
YOUNG_STAMP = "2026-12-15T04:05:58Z"


def _one_leg(*, status: str = "queued", created_at: str = CREATED, run_id: int = 7) -> dict[str, object]:
    """The reply shape these rows share: the umbrella concluded, one component leg at run 7."""
    leg = run_entry("one-v2.0.0", status, run_id=run_id, created_at=created_at)
    return {"workflow_runs": [run_entry("crawlutron-v1.0.0"), leg]}


def test_a_leg_whose_stamp_the_api_mangled_is_pending_and_never_a_stall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The leg the API could not date is named unreadable-stamp: an unknown age proves nothing late."""
    code, line = pending_word(_one_leg(created_at=MANGLED_STAMP), {7: [job("one")]}, tmp_path, monkeypatch)

    assert code == module.EXIT_PENDING
    assert code != module.EXIT_STALLED
    assert line.startswith("still-pending: unreadable-stamp: one-v2.0.0 is queued")
    assert "its created_at cannot be read, so its age is unknown" in line


def test_a_leg_whose_status_the_api_omitted_is_pending_and_never_a_stall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No status is no evidence: the old reader printed exit 4 for a world it could not explain."""
    leg = run_entry("one-v2.0.0", "queued", run_id=7)
    leg.pop("status")
    reply = {"workflow_runs": [run_entry("crawlutron-v1.0.0"), leg]}
    code, line = pending_word(reply, {7: [job("one")]}, tmp_path, monkeypatch)

    assert code == module.EXIT_PENDING
    assert line.startswith("still-pending: unknown-status: one-v2.0.0 is")
    assert "a status this verifier does not know" in line


def test_a_leg_with_no_job_record_is_pending_and_never_a_stall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty job list was skipped silently by the stall check and unexplainable in the pending line."""
    code, line = pending_word(pending_reply(status="queued"), {}, tmp_path, monkeypatch)

    assert code == module.EXIT_PENDING
    assert code != module.EXIT_STALLED
    assert line.startswith("still-pending: unreadable-jobs: one-v2.0.0 is queued")
    assert "the job list is empty, so no queue can be read from it" in line


def test_a_tag_never_dispatched_is_missing_with_the_reason_the_runbook_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The exit-3 world docs/RELEASE.md now names: no release.yml run at this commit, never dispatched."""
    execute, _ = door({"workflow_runs": [run_entry("crawlutron-v1.0.0")]}, absent=("one==2.0.0",))
    code, lines = judged(tmp_path, monkeypatch, execute)

    assert code == module.EXIT_MISSING
    assert lines == (
        "missing-from-index: one==2.0.0 (no release.yml run at this commit, the tag was never dispatched)",
    )


def test_two_legs_identical_but_for_their_stamp_differ_by_a_named_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The defect this arc ends: two codes for two legs whose only difference was a parseable stamp.

    The difference itself stays -- a dated leg past its threshold with no runner IS stalled, and
    an undated one cannot be called late -- but each code now carries the word that separates them.
    """
    dated, _ = door(_one_leg(), jobs_by_run={7: [job("one")]})
    undated, _ = door(_one_leg(created_at=MANGLED_STAMP), jobs_by_run={7: [job("one")]})
    dated_code, dated_lines = judged(tmp_path / "dated", monkeypatch, dated)
    undated_code, undated_lines = judged(tmp_path / "undated", monkeypatch, undated)

    assert (dated_code, dated_lines[0].startswith("stalled:")) == (module.EXIT_STALLED, True)
    assert (undated_code, undated_lines[0].startswith("still-pending: unreadable-stamp:")) == (
        module.EXIT_PENDING,
        True,
    )


#: One shape per word, so the closed vocabulary is also a reachable one: ``(word, run, jobs)``.
def _normalized(status: str = "completed", *, created_at: str = CREATED) -> dict[str, str]:
    """The record the classifier reads: the module's own normalization of one API reply."""
    return module.parse_runs(
        {"workflow_runs": [run_entry("one-v2.0.0", status, run_id=7, created_at=created_at)]}
    )[0]


SHAPES: tuple[tuple[str, dict[str, str], tuple[dict[str, str], ...]], ...] = (
    ("done", _normalized(), ()),
    ("running", _normalized("in_progress"), (job("one", "in_progress", RUNNER),)),
    ("approval", _normalized("waiting"), (job("one", "waiting"),)),
    ("young", _normalized("queued", created_at=YOUNG_STAMP), (job("one"),)),
    ("stalled", _normalized("queued"), (job("one"),)),
    ("unreadable-stamp", _normalized("queued", created_at=MANGLED_STAMP), (job("one"),)),
    ("unreadable-jobs", _normalized("queued"), ()),
    ("unknown-status", _normalized("unknown"), (job("one"),)),
)


def test_every_word_the_classifier_can_return_has_a_shape_that_returns_it() -> None:
    """A closed vocabulary is only closed if it is also reachable: one shape per word, no orphan."""
    words = tuple(module.leg_state(run, jobs, NOW) for word, run, jobs in SHAPES)

    assert words == tuple(word for word, _run, _jobs in SHAPES)
    assert set(words) == set(module.LEG_STATES)


def test_one_roster_read_decides_the_stall_and_the_printed_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A leg that requeues between reads must still be judged once: one read, one sentence."""
    serving = [job("one", "in_progress", RUNNER)]
    requeued = [job("one", "queued")]
    replies = [json.dumps({"jobs": serving})] * 47 + [json.dumps({"jobs": requeued})]
    paths: list[str] = []

    def execute(command: list[str]) -> subprocess.CompletedProcess[str]:
        paths.append(command[2])
        if "/jobs" in command[2]:
            return result(0, stdout=replies.pop(0))
        return result(0, stdout=json.dumps(_one_leg()))

    code, lines = judged(tmp_path, monkeypatch, execute)

    read_paths = [path for path in paths if "/jobs" in path]
    assert code == module.EXIT_PENDING, lines
    assert len(read_paths) == module.LEG_WAIT_READS
    assert lines == (
        "still-pending: running: one-v2.0.0 is queued at "
        "https://github.com/adambarber/crawlutron/actions/runs/49450857960, "
        "a runner is assigned to one",
    )


def test_a_stalled_leg_has_no_pending_line_only_its_stall_line() -> None:
    """The exit-4 vocabulary is closed: the stalled shape renders at exit 7 and nowhere in it."""
    assert "stalled" not in module.PENDING_REASONS
    assert set(module.PENDING_REASONS) == set(module.LEG_STATES) - {"done", "stalled"}
    run = module.parse_runs([run_entry("one-v2.0.0", "queued", run_id=7)])[0]
    leg = (run, (job("one"),), "stalled", 50.0)

    assert module.stalled_lines((leg,)) == ("stalled: one-v2.0.0 queued with no runner for 50 minutes (one)",)
    assert module.pending_lines((leg,)) == ()
    with pytest.raises(module.Refusal, match="has no pending reason line"):
        module._pending_clause(run, (job("one"),), "stalled")


def test_a_pending_line_names_the_word_the_classifier_returned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The line's second field is the vocabulary word, which is what docs/RELEASE.md names."""
    execute, _ = door(pending_reply(status="in_progress"), jobs_by_run=running_jobs())
    _code, lines = judged(tmp_path, monkeypatch, execute)

    assert lines[0].split(": ")[1] == "running"
