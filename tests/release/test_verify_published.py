"""Verdict rows for the published-roster verifier: one planted input per failure class."""

from __future__ import annotations

import ast
import inspect
import subprocess
from pathlib import Path

import pytest

from scripts.release import verify_published as module
from tests.release._scratch_repo import stand_up
from tests.release._verify_door import (
    GITHUB_REPOSITORY,
    NOW,
    RUN_URL,
    arrange,
    door,
    job,
    result,
    run_entry,
    workspace,
)
from tests.release._verify_rows import (
    absent,
    absent_specs,
    concluded,
    judged,
    main_over,
    observed,
    pending_reply,
)


def test_a_package_absent_from_the_index_names_it_and_the_leg_that_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concluded leg that failed never delivered its package: a publication defect."""
    execute, commands = door(pending_reply(status="completed", conclusion="failure"), absent=absent_specs())
    (code, lines), pauses = observed(tmp_path, monkeypatch, execute)

    assert (code, lines) == (
        module.EXIT_MISSING,
        (f"missing-from-index: one==2.0.0 (tag one-v2.0.0, run {RUN_URL}, its leg concluded failure)",),
    )
    assert len(pauses) == module.INDEX_ATTEMPTS - 1
    assert not any(command[1] == "install" and "--dry-run" not in command for command in commands)


def test_a_re_run_of_one_tag_is_judged_by_its_newest_run_not_the_failed_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two runs for one tag: an older failure must not turn a fresh success into a missing package."""
    older = run_entry(
        "one-v2.0.0", conclusion="failure", created_at="2026-12-15T03:00:00Z", url=f"{RUN_URL}/1"
    )
    newer = run_entry(
        "one-v2.0.0", conclusion="success", created_at="2026-12-15T03:30:00Z", url=f"{RUN_URL}/2"
    )
    code, lines = absent(
        tmp_path, monkeypatch, {"workflow_runs": [older, newer, run_entry("crawlutron-v1.0.0")]}
    )

    assert (code, lines) == (
        module.EXIT_PROPAGATION,
        (f"propagation: index has not offered one==2.0.0 yet (tag one-v2.0.0, run {RUN_URL}/2)",),
    )


def test_a_tag_the_roster_never_dispatched_is_distinguishable_from_a_failed_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No run at this commit names the tag: the tag was never dispatched, and that is said."""
    code, lines = absent(tmp_path, monkeypatch, {"workflow_runs": [run_entry("crawlutron-v1.0.0")]})

    assert (code, lines) == (
        module.EXIT_MISSING,
        ("missing-from-index: one==2.0.0 (no release.yml run at this commit, the tag was never dispatched)",),
    )


def test_a_package_its_leg_published_is_propagation_not_a_missing_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The leg concluded success and the index still lacks it: wait, do not blame the roster."""
    code, lines = absent(tmp_path, monkeypatch, pending_reply(status="completed"))

    assert (code, lines) == (
        module.EXIT_PROPAGATION,
        (f"propagation: index has not offered one==2.0.0 yet (tag one-v2.0.0, run {RUN_URL})",),
    )


def test_an_import_that_raises_is_its_own_verdict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Published and installable is not importable; the line names the exception, not the traceback."""
    execute, commands = door(concluded(), broken=("one_mod",))
    code, lines = judged(tmp_path, monkeypatch, execute)

    assert (code, lines) == (
        module.EXIT_IMPORT,
        ("import-broken: one_mod: ModuleNotFoundError: No module named 'one_mod'",),
    )
    assert any(command[1] == "install" and "--dry-run" not in command for command in commands)


def test_an_install_the_index_cannot_satisfy_is_its_own_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every spec exists and one dependency does not: the graph, not the roster, failed."""
    execute, _ = door(concluded(), install_error="ERROR: No matching distribution found for idna==99")
    code, lines = judged(tmp_path, monkeypatch, execute)

    assert (code, lines) == (
        module.EXIT_INSTALL,
        ("install-failed: ERROR: No matching distribution found for idna==99",),
    )


def test_every_package_published_and_importable_is_one_line_each(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The quiet row: components first, the umbrella last, one line per published package."""
    execute, commands = door(concluded())
    code, lines = judged(tmp_path, monkeypatch, execute)

    assert (code, lines) == (module.EXIT_OK, ("ok: one==2.0.0", "ok: crawlutron==1.0.0"))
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

    assert module.verdict(workspace(tmp_path))[0] == module.EXIT_OK
    assert len(attempts) == 2


def test_the_five_failure_classes_never_share_a_code_or_a_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stalled, never-dispatched, lagging, import-broken and install-broken stay apart."""
    root = workspace(tmp_path)

    def one(reply, **kwargs) -> tuple[int, tuple[str, ...]]:
        execute, _ = door(reply, **kwargs)
        arrange(monkeypatch, module, execute)
        return module.verdict(root)

    verdicts = (
        one(pending_reply(status="queued"), jobs_by_run={7: [job("Publish one to PyPI")]}),
        one({"workflow_runs": [run_entry("crawlutron-v1.0.0")]}, absent=absent_specs()),
        one(concluded(), absent=absent_specs()),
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
    code, _lines = judged(tmp_path, monkeypatch, execute)

    assert code == module.EXIT_PENDING
    assert code != module.EXIT_STALLED
    assert commands[0][0] == "gh"


@pytest.mark.parametrize("name", ["ci.yml", "pre-release.yml"])
def test_a_reply_from_another_workflow_is_not_a_release_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Reading ci.yml's or pre-release.yml's runs as the roster's would report a queue publishing nothing."""
    execute, _ = door({"workflow_runs": [run_entry("one-v2.0.0", path=f".github/workflows/{name}")]})

    with pytest.raises(module.Refusal, match="no release.yml run"):
        judged(tmp_path, monkeypatch, execute)


def test_a_run_record_with_no_workflow_path_refuses_rather_than_guessing() -> None:
    """An empty path names no workflow; guessing its owner turns a queue wait into a missing package."""
    entry = run_entry("one-v2.0.0")
    entry["path"] = ""

    with pytest.raises(module.Refusal, match="carries no path"):
        module.parse_runs({"workflow_runs": [entry]})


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
    monkeypatch.setenv("GITHUB_REPOSITORY", GITHUB_REPOSITORY)
    monkeypatch.setattr(module, "_execute", lambda command: reply)

    with pytest.raises(module.Refusal):
        module.verdict(workspace(tmp_path))


def test_the_roster_comes_from_the_tags_never_a_hand_list(tmp_path: Path) -> None:
    """Both published names are derived from the commit's tags, components first."""
    packages = module.released_packages(workspace(tmp_path))

    assert [module.spec_of(package) for package in packages] == ["one==2.0.0", "crawlutron==1.0.0"]
    assert [package["tag"] for package in packages] == ["one-v2.0.0", "crawlutron-v1.0.0"]


def test_a_commit_with_no_roster_tag_refuses(tmp_path: Path) -> None:
    """An untagged commit has nothing to verify; it is refused, not reported green."""
    with pytest.raises(module.Refusal, match="no roster tag"):
        module.released_packages(stand_up(tmp_path / "untagged"))


def test_an_empty_member_roster_refuses_at_the_boundary_instead_of_a_traceback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """utils.paths raises AssertionError for an empty roster: it must leave as ``refused:``, exit 2."""
    monkeypatch.setattr(
        module,
        "member_import_names",
        lambda root: (_ for _ in ()).throw(AssertionError("members declare no import names")),
    )

    with pytest.raises(module.Refusal, match="ships no importable package"):
        module.import_names(Path("/nowhere"))


def test_a_missing_head_sha_refuses_with_the_suites_exit_two_spelling(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The shared helper exits 2 while printing ERROR:; this verifier owes the suite's ``refused:``."""
    monkeypatch.delenv("HEAD_SHA", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY", GITHUB_REPOSITORY)

    assert module.main() == module.EXIT_USAGE
    assert capsys.readouterr().err.startswith(f"{module.REFUSED_MARKER}: HEAD_SHA")


def test_main_prints_annotations_and_exits_with_the_verdict_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A pass is a notice per package, a failure a warning, and a refusal exit 2."""
    execute, _ = door(concluded())
    main_over(tmp_path, monkeypatch, execute)

    assert module.main() == module.EXIT_OK
    assert capsys.readouterr().out.splitlines() == [
        "::notice::ok: one==2.0.0",
        "::notice::ok: crawlutron==1.0.0",
    ]

    execute, _ = door(concluded(), absent=absent_specs())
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
    execute, _ = door(pending_reply(status="queued"), jobs_by_run={7: [job("Publish one to PyPI")]})
    main_over(tmp_path, monkeypatch, execute)

    assert module.main() == module.EXIT_STALLED
    assert capsys.readouterr().out.startswith("::error::stalled: one-v2.0.0 queued with no runner")


def test_the_verifier_never_writes_to_a_registry_tag_or_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read-only against the index: no publish, upload, tag or release-creation command."""
    execute, commands = door(concluded(), broken=("one_mod",), install_error="ERROR: boom")
    judged(tmp_path, monkeypatch, execute)

    written = " ".join(" ".join(command) for command in commands)
    for verb in ("publish", "upload", "twine", "git tag", "release create", "docker"):
        assert verb not in written
    assert commands[0][0] == "gh"


#: The modules that can spawn a process: every ``subprocess`` member does, and these are the
#: spawn family of the other two (``os`` and ``asyncio`` also expose helpers that spawn nothing).
_OS_SPAWN = frozenset(
    {"system", "popen", "spawnv", "spawnl", "spawnvp", "spawnlp", "execv", "execvp", "execve", "posix_spawn"}
)
_ASYNCIO_SPAWN = frozenset({"create_subprocess_exec", "create_subprocess_shell"})


def _command_member(node: ast.expr) -> str | None:
    """The ``subprocess``/``os``/``asyncio`` member an attribute callee names, if it names one."""
    if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
        return None
    module, member = node.value.id, node.attr
    if (
        module == "subprocess"
        or (module == "os" and member in _OS_SPAWN)
        or (module == "asyncio" and member in _ASYNCIO_SPAWN)
    ):
        return f"{module}.{member}"
    return None


def _assigned(node: ast.AST) -> tuple[list[ast.expr], ast.expr | None]:
    """The targets and value an assignment statement carries, or nothing for any other node."""
    if isinstance(node, ast.Assign):
        return list(node.targets), node.value
    if isinstance(node, ast.AnnAssign):
        return [node.target], node.value
    return [], None


def _bound_members(tree: ast.Module) -> dict[str, str]:
    """``runner = subprocess.run`` binds a command member to a name a name-matching scan cannot see."""
    found: dict[str, str] = {}
    for node in ast.walk(tree):
        targets, value = _assigned(node)
        if value is None or len(targets) != 1 or not isinstance(targets[0], ast.Name):
            continue
        member = _command_member(value)
        if member is None and isinstance(value, ast.Name) and value.id == "_run":
            member = "_run"
        if member:
            found[targets[0].id] = member
    return found


def _named_member(func: ast.expr, bound: dict[str, str]) -> str | None:
    """The command a callee names through a bare name: the shared runner, or a binding of one."""
    if not isinstance(func, ast.Name):
        return None
    return "_run" if func.id == "_run" else bound.get(func.id)


def _command_calls(source: str) -> list[str]:
    """Every command-running call outside ``_execute``: resolved by callable, never by name.

    A bare ``os.system``, an ``asyncio`` subprocess creator and a member bound to a local name
    are all named; a local function whose name merely sounds like a door is not.
    """
    tree = ast.parse(source)
    doors = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "_execute"]
    inside = {id(inner) for door in doors for inner in ast.walk(door)}
    bound = _bound_members(tree)

    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and id(node) not in inside:
            member = _command_member(node.func) or _named_member(node.func, bound)
            if member:
                found.append(member)
    return found


def test_the_only_way_a_command_runs_is_inside_the_one_execute_door() -> None:
    """A second door is invisible to the read-only row: assert the shape of the whole module."""
    source = inspect.getsource(module)
    calls = _command_calls(source)

    assert "def _execute(" in source, "the module declares no _execute door, so this gate guards nothing"
    assert calls == [], f"{module.__file__} runs commands outside _execute: {calls}"


@pytest.mark.parametrize(
    ("body", "named"),
    [
        ("return subprocess.run(command)", "subprocess.run"),
        ("return _run(command)", "_run"),
        ("return os.system(command)", "os.system"),
        ("return asyncio.create_subprocess_exec(command)", "asyncio.create_subprocess_exec"),
        ("runner = subprocess.run\n    return runner(command)", "subprocess.run"),
    ],
    ids=["raw-subprocess", "shared-runner", "os-system", "asyncio-subprocess", "bound-member"],
)
def test_the_one_door_row_bites_a_second_door(body: str, named: str) -> None:
    """A planted second door must be named, or the row above is green for the wrong reason."""
    planted = f'"""planted."""\n\n\ndef leak(command):\n    {body}\n'

    assert _command_calls(planted) == [named]


def test_the_one_door_row_stays_quiet_about_a_local_helper() -> None:
    """A local function whose name sounds like a door is not one: the check resolves, never matches."""
    planted = (
        "def _run_all(command):\n    return command\n\n\ndef leak(command):\n    return _run_all(command)\n"
    )
    assert _command_calls(planted) == []


#: The verdict table typed out by hand: a swap inside ``VERDICTS`` reds this and the sorted row,
#: which two ``sorted(...)`` comparisons cannot see because both orders are sorted away.
PINNED_VERDICTS: tuple[tuple[int, str], ...] = (
    (0, "ok"),
    (2, "refused"),
    (3, "missing-from-index"),
    (4, "still-pending"),
    (5, "import-broken"),
    (6, "install-failed"),
    (7, "stalled"),
    (8, "propagation"),
)


def test_the_verdict_table_covers_every_exit_code_and_every_marker() -> None:
    """A verdict added to one half and not the table would go undocumented: pin both directions."""
    codes = sorted(value for name, value in vars(module).items() if name.startswith("EXIT_"))
    markers = sorted(value for name, value in vars(module).items() if name.endswith("_MARKER"))

    assert sorted(dict(module.VERDICTS)) == codes
    assert sorted(dict(module.VERDICTS).values()) == markers


def test_the_verdict_table_matches_the_hand_written_table_entry_by_entry() -> None:
    """Eight rows typed out beside the sorted checks: one swap of two codes or two words reds here."""
    assert module.VERDICTS == PINNED_VERDICTS


def test_the_three_industrial_verdicts_stay_pinned_to_their_own_words() -> None:
    """A swap between 3/7/8 is invisible to rows comparing our own constants: pin the literals."""
    assert {(3, "missing-from-index"), (7, "stalled"), (8, "propagation")} <= set(module.VERDICTS)


def test_a_run_created_with_fractional_seconds_outranks_the_whole_second_beside_it() -> None:
    """A re-run created later is the owner even when its stamp sorts below as text."""
    older, newer = module.parse_runs(
        {
            "workflow_runs": [
                run_entry("one-v2.0.0", run_id=3, created_at="2026-12-15T04:00:00Z"),
                run_entry("one-v2.0.0", run_id=8, created_at="2026-12-15T04:00:00.500000Z"),
            ]
        }
    )

    owner = module.owning_run("one-v2.0.0", (older, newer))
    reversed_owner = module.owning_run("one-v2.0.0", (newer, older))

    assert owner is not None and reversed_owner is not None
    assert (owner["id"], reversed_owner["id"]) == ("8", "8")


def test_the_age_reader_accepts_a_naive_stamp_and_rejects_a_bad_one() -> None:
    """A record without a zone is read as UTC; an unparseable one degrades to unknown."""
    assert module._age_minutes("2026-12-15T03:18:58", NOW) == 50
    assert module._age_minutes("2026-12-15T03:18:58Z", NOW) == 50
    assert module._age_minutes("not a stamp", NOW) is None
