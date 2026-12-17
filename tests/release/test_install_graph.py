"""Tests for scripts/release/install_graph.py."""

from __future__ import annotations

import ast
import inspect
import pathlib
import subprocess
from types import ModuleType

import pytest

from tests._workflow_documents import jobs, workflow_document
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files
from tests.release._fake_run import FakeRun
from tests.release._install_graph_doubles import NOT_FOUND, result_of, sequenced_run
from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner
from utils.paths import member_import_names, uv_workspace_members

WORKFLOWS = REPO_ROOT / ".github/workflows"
_run_script = _make_script_runner("install_graph.py")

#: #2123: the job concluded "never resolved" at 21:50:20Z and the artifact appeared
#: at 22:02:56Z, so a wait starting at the give-up instant must outlast this gap.
INCIDENT_RECOVERY_SECONDS = 756
#: #2123: the earliest member publish was 21:38:36Z, the job's first attempt never
#: earlier than 21:45:30Z (29 sleeps before 21:50:20Z), so 22:02:56Z - 21:45:30Z.
INCIDENT_FIRST_ATTEMPT_SECONDS = 1046
#: Headroom inside the job timeout for runner setup and command overhead beyond the
#: bounded sleeps and every per-call deadline the failure path declares.
_JOB_OVERHEAD_RESERVE_SECONDS = 300


def _bounded_run_call_sites(module: ModuleType) -> list[ast.Call]:
    """Every ``_run`` call in install_graph that is not a sleep, as AST call nodes."""
    tree = ast.parse(inspect.getsource(module))
    nodes = [candidate for candidate in ast.walk(tree) if isinstance(candidate, ast.Call)]
    bounded: list[ast.Call] = []
    for node in nodes:
        if not (isinstance(node.func, ast.Name) and node.func.id == "_run"):
            continue
        command = node.args[0] if node.args else None
        is_sleep = (
            isinstance(command, ast.List)
            and bool(command.elts)
            and isinstance(command.elts[0], ast.Constant)
            and command.elts[0].value == "sleep"
        )
        if not is_sleep:
            bounded.append(node)
    assert bounded, "install_graph declares no bounded _run call site"
    return bounded


def _install_graph_workflows() -> tuple[str, ...]:
    """Every tracked workflow declaring an install-graph job, derived from the tree."""
    found: list[str] = []
    for path in discovered_files(WORKFLOWS, "*.yml"):
        if "install-graph" in jobs(workflow_document(path)):
            found.append(path.name)
    assert found, "no tracked workflow declares an install-graph job"
    return tuple(sorted(found))


def _install_graph_timeout(document: dict[object, object], workflow: str) -> int:
    """The install-graph job's timeout, refused by name when the job or the value is missing."""
    job = jobs(document).get("install-graph")
    assert isinstance(job, dict), f"{workflow} declares no install-graph job"
    timeout_minutes = job.get("timeout-minutes")
    assert isinstance(timeout_minutes, int), f"{workflow}'s install-graph job declares no timeout-minutes"
    return timeout_minutes


def _stand_up_workspace(root: pathlib.Path, *import_names: str) -> pathlib.Path:
    """A scratch UV workspace whose members each ship exactly one import package."""
    for index, name in enumerate(import_names):
        member = root / "packages" / f"member{index}"
        package = member / "src" / name
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
        (member / "pyproject.toml").write_text(
            f'[project]\nname = "dist{index}"\nversion = "0.1.0"\n'
            f'[tool.hatch.build.targets.wheel]\npackages = ["src/{name}"]\n',
            encoding="utf-8",
        )
    (root / "pyproject.toml").write_text('[tool.uv.workspace]\nmembers = ["packages/*"]\n', encoding="utf-8")
    return root


def _declared_member_dirs(base: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """Member dirs the root manifest's globs name, matched as pure paths."""
    declared = uv_workspace_members(base) or ()
    return tuple(
        sorted(
            path.parent
            for path in discovered_files(base, "**/pyproject.toml")
            if any(
                pathlib.PurePosixPath(path.parent.relative_to(base).as_posix()).match(pattern)
                for pattern in declared
            )
        )
    )


def _shipped_src_packages(base: pathlib.Path) -> tuple[str, ...]:
    """Import names as a filesystem fact: each member's ``src/*/__init__.py`` dirs."""
    names = sorted(
        {
            package.parent.name
            for member in _declared_member_dirs(base)
            for package in discovered_files(member, "src/*/__init__.py")
        }
    )
    assert names, f"no importable src packages under {base}"
    return tuple(names)


class TestInstallGraph:
    """Tests for the install_graph.py entrypoint."""

    def test_missing_name_version_is_error(self) -> None:
        """Missing NAME or VERSION → exit 2."""
        result = _run_script({})
        assert result.returncode == 2
        assert "NAME environment variable is required" in result.stderr

    def test_venv_creation_failure_is_exit_2(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A venv that cannot be created exits 2 and reports why, as behaviour.

        Mutant killed: a creation failure falling through to the install exits 3 on the
        install report instead of 2, and this row reads only the exit code and message.
        """
        module = load_script("install_graph")
        run, commands = sequenced_run(result_of(1, "no ensurepip available"))
        monkeypatch.setattr(module, "_run", run)

        with pytest.raises(SystemExit) as exit_code:
            module._create_venv(tmp_path / "probe")

        assert exit_code.value.code == 2
        assert "Venv creation failed: no ensurepip available" in capsys.readouterr().err
        assert commands == [[module.sys.executable, "-m", "venv", str(tmp_path / "probe")]]

    def test_the_propagation_budget_covers_the_incident_that_motivated_it(self) -> None:
        """The declared sleeps must outlast #2123's 756s gap and the 1046s first-attempt span.

        Mutant killed: DEP_WAIT_PROBES=2, DEP_WAIT_SLEEP_SECONDS=1, INSTALL_ATTEMPTS=1 — each
        shrinks a bound this row reads, and no constant is constrained on one side only.
        """
        module = load_script("install_graph")
        window_sleeps = (module.INSTALL_ATTEMPTS - 1) * module.ATTEMPT_SLEEP_SECONDS
        wait_sleeps = (module.DEP_WAIT_PROBES - 1) * module.DEP_WAIT_SLEEP_SECONDS

        assert wait_sleeps + window_sleeps > INCIDENT_RECOVERY_SECONDS
        assert window_sleeps * 2 + wait_sleeps >= INCIDENT_FIRST_ATTEMPT_SECONDS

    def test_the_window_reads_the_constants_not_inline_literals(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A patched budget changes the argv; an inlined 30/10 or a hardcoded retry count would ignore it.

        Mutant killed: the window reverting to ``range(2)`` or a bare "10" sleep with
        INSTALL_ATTEMPTS patched to 4, whose 3 sleeps an inlined 2 cannot produce.
        """
        module = load_script("install_graph")
        monkeypatch.setattr(module, "INSTALL_ATTEMPTS", 4)
        monkeypatch.setattr(module, "ATTEMPT_SLEEP_SECONDS", 7)
        run, commands = sequenced_run(*([result_of(1, NOT_FOUND)] * 4))
        monkeypatch.setattr(module, "_run", run)

        module._install_window("pip", "crawlutron", "0.6.2")

        installs = [command for command in commands if "install" in command]
        sleeps = [command for command in commands if command[:2] == ["sleep", "7"]]
        assert len(installs) == 4
        assert len(sleeps) == 3

    def test_a_pip_check_failure_exits_4_with_a_single_line_report(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """pip check runs, and a mismatch exits 4 with the report on one line.

        Mutant killed: printing raw stderr keeps the newline GitHub truncates at.
        """
        module = load_script("install_graph")
        run, commands = sequenced_run(result_of(1, "req-a broken\nreq-b broken"))
        monkeypatch.setattr(module, "_run", run)

        with pytest.raises(SystemExit) as exit_code:
            module._pip_check("pip")

        assert exit_code.value.code == 4
        assert commands == [["pip", "check"]]
        assert capsys.readouterr().err.strip() == "pip check failed: req-a broken | req-b broken"

    def test_the_probe_venv_is_removed_even_when_the_install_fails(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        """main() removes the venv it created, on the failure path too.

        Mutant killed: a main() without the finally leaves the probe venv on the runner.
        """
        module = load_script("install_graph")
        probe_dir = tmp_path / "crawlutron-probe-left-behind"
        probe_dir.mkdir()
        (probe_dir / "bin").mkdir()
        monkeypatch.setattr(module, "_validate_env", lambda: ("crawlutron", "0.6.2"))
        monkeypatch.setattr(module.tempfile, "mkdtemp", lambda **_: str(probe_dir))
        monkeypatch.setattr(module, "_create_venv", lambda _: ("pip", "python"))

        def refuse(*_args, **_kwargs):
            raise SystemExit(3)

        monkeypatch.setattr(module, "_install_with_retry", refuse)

        with pytest.raises(SystemExit):
            module.main()

        assert not probe_dir.exists()

    @pytest.mark.parametrize("workflow", _install_graph_workflows())
    def test_the_job_timeout_covers_every_bounded_call_and_sleep(self, workflow: str) -> None:
        """The worst failure path's bounded calls, sleeps and reserve fit the job timeout.

        Mutant killed: dropping the per-attempt bound or moving any count, sleep or timeout past
        the declared job timeout reds here, and dropping timeout= at any bounded call site reds.
        """
        module = load_script("install_graph")
        timeout_minutes = _install_graph_timeout(workflow_document(WORKFLOWS / workflow), workflow)
        sleeps = (module.INSTALL_ATTEMPTS - 1) * module.ATTEMPT_SLEEP_SECONDS * 2 + (
            module.DEP_WAIT_PROBES - 1
        ) * module.DEP_WAIT_SLEEP_SECONDS
        bounded_calls = (
            module.INSTALL_ATTEMPTS * 2 + module.DEP_WAIT_PROBES + 2 + len(member_import_names(REPO_ROOT))
        )
        assert module.INSTALL_CALL_TIMEOUT_SECONDS > 0
        worst_case = sleeps + bounded_calls * module.INSTALL_CALL_TIMEOUT_SECONDS
        assert worst_case + _JOB_OVERHEAD_RESERVE_SECONDS < timeout_minutes * 60
        call_sites = _bounded_run_call_sites(module)
        assert len(call_sites) == 5
        for call in call_sites:
            kwarg = next((keyword for keyword in call.keywords if keyword.arg == "timeout"), None)
            assert kwarg is not None, f"install_graph.py:{call.lineno} bounded _run call omits timeout="
            assert isinstance(kwarg.value, ast.Name) and kwarg.value.id == "INSTALL_CALL_TIMEOUT_SECONDS", (
                f"install_graph.py:{call.lineno} bounded _run call must pass the declared timeout constant"
            )

    def test_the_install_attempt_passes_the_declared_timeout_to_the_door(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each install attempt hands its deadline to the shared door; dropping it reds here.

        Mutant killed: an install call reverting to the unbounded door instead of passing its bound.
        """
        module = load_script("install_graph")
        fake = FakeRun(returncode=1, stderr=NOT_FOUND)
        monkeypatch.setattr(module, "_run", fake)

        result = module._install_attempt(["pip", "install", "crawlutron==0.6.2"], "crawlutron", "0.6.2")

        assert result.returncode == 1
        assert fake.timeouts == [module.INSTALL_CALL_TIMEOUT_SECONDS]

    def test_a_stalled_install_is_reported_naming_the_spec_and_the_window_continues(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One stalled attempt names the spec and spends the next attempt inside the window.

        Mutant killed: ending the window on the first timeout or reporting it without the spec.
        """
        module = load_script("install_graph")
        installs = 0
        timeouts: list[object] = []

        def fake_subprocess_run(command, **kwargs):
            nonlocal installs
            deadline = kwargs.get("timeout")
            if command[0] == "sleep":
                return subprocess.CompletedProcess(command, 0, "", "")
            timeouts.append(deadline)
            installs += 1
            if installs == 1:
                raise subprocess.TimeoutExpired(
                    command, deadline if isinstance(deadline, (int, float)) else 0.0
                )
            return subprocess.CompletedProcess(command, 0, "", "")

        monkeypatch.setattr(subprocess, "run", fake_subprocess_run)
        monkeypatch.setattr(module, "INSTALL_ATTEMPTS", 3)

        module._install_with_retry("/probe/bin/pip", "crawlutron", "0.6.2")

        err = capsys.readouterr().err
        assert installs == 2
        assert "crawlutron==0.6.2" in err
        assert "timed out" in err
        assert timeouts == [module.INSTALL_CALL_TIMEOUT_SECONDS] * 2

    def test_a_window_that_only_times_out_reports_a_timeout_not_broken_or_propagation(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An exhausted all-timeout window names the spec and timeout class, never a missing spec.

        Mutant killed: the timeout result falling into the broken-artifact message or the wait.
        """
        module = load_script("install_graph")
        commands: list[list[str]] = []

        def fake_subprocess_run(command, **kwargs):
            commands.append(list(command))
            if command[0] == "sleep":
                return subprocess.CompletedProcess(command, 0, "", "")
            deadline = kwargs.get("timeout")
            raise subprocess.TimeoutExpired(command, deadline if isinstance(deadline, (int, float)) else 0.0)

        monkeypatch.setattr(subprocess, "run", fake_subprocess_run)
        monkeypatch.setattr(module, "INSTALL_ATTEMPTS", 2)

        with pytest.raises(SystemExit) as exit_code:
            module._install_with_retry("/probe/bin/pip", "crawlutron", "0.6.2")

        assert exit_code.value.code == 3
        err = capsys.readouterr().err
        error_lines = [line for line in err.splitlines() if line.startswith("::error::")]
        assert len(error_lines) == 1
        expected_prefix = (
            f"::error::crawlutron==0.6.2 install timed out after 2 attempts of "
            f"{module.INSTALL_CALL_TIMEOUT_SECONDS}s each"
        )
        assert error_lines[0].startswith(expected_prefix)
        assert "missing-distribution report" not in err
        assert not any(command[:2] == ["/probe/bin/pip", "download"] for command in commands)
        assert len([command for command in commands if "install" in command]) == 2


class TestImportMembersDerivation:
    """The probe's import roster is derived from the workspace manifests, never a literal."""

    def test_the_probe_imports_the_manifest_derived_member_names(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The live roster: one import per derived package, in the door's own order."""
        module = load_script("install_graph")
        run = FakeRun()
        monkeypatch.setattr(module, "_run", run)

        module._import_members("probe-python")

        expected = [["probe-python", "-c", f"import {name}"] for name in member_import_names(REPO_ROOT)]
        assert run.commands == expected

    def test_the_live_roster_imports_every_shipped_src_package(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """An independent fact: every importable src package on disk is probed."""
        module = load_script("install_graph")
        run = FakeRun()
        monkeypatch.setattr(module, "_run", run)

        module._import_members("probe-python")

        imported = {command[2].removeprefix("import ") for command in run.commands}
        shipped = set(_shipped_src_packages(REPO_ROOT))
        assert shipped - imported == set(), f"probe skipped shipped packages: {sorted(shipped - imported)}"
        extra = sorted(imported - shipped)
        assert imported - shipped == set(), f"probe imports packages absent from disk: {extra}"

    def test_the_disk_roster_names_a_member_its_wheel_list_omits(self, tmp_path: pathlib.Path) -> None:
        """Independence decoy: emptying a wheel list drops it from the door's roster, not from disk."""
        base = _stand_up_workspace(tmp_path, "alpha_pkg", "beta_pkg")
        (base / "packages" / "member1" / "pyproject.toml").write_text(
            '[project]\nname = "dist1"\nversion = "0.1.0"\n', encoding="utf-8"
        )

        assert member_import_names(base) == ("alpha_pkg",)
        assert _shipped_src_packages(base) == ("alpha_pkg", "beta_pkg")

    def test_the_disk_roster_skips_src_dirs_that_are_not_packages(self, tmp_path: pathlib.Path) -> None:
        """A ``src`` dir without ``__init__.py`` is not importable and is never demanded."""
        base = _stand_up_workspace(tmp_path, "real_pkg")
        (base / "packages" / "member0" / "src" / "not_a_package").mkdir()

        assert _shipped_src_packages(base) == ("real_pkg",)

    def test_the_disk_roster_finds_a_member_below_the_declared_glob(self, tmp_path: pathlib.Path) -> None:
        """Member discovery crosses the whole glob, not one directory level."""
        base = _stand_up_workspace(tmp_path, "real_pkg")

        assert _declared_member_dirs(base) == (base / "packages" / "member0",)
        assert _shipped_src_packages(base) == ("real_pkg",)

    def test_the_disk_roster_ignores_a_package_nested_below_a_src_package(
        self, tmp_path: pathlib.Path
    ) -> None:
        """A ``src/*/`` match stays inside one segment: a submodule is not an import root."""
        base = _stand_up_workspace(tmp_path, "outer")
        inner = base / "packages" / "member0" / "src" / "outer" / "inner"
        inner.mkdir()
        (inner / "__init__.py").write_text("", encoding="utf-8")

        assert _shipped_src_packages(base) == ("outer",)

    def test_the_disk_roster_ignores_a_project_outside_the_declared_globs(
        self, tmp_path: pathlib.Path
    ) -> None:
        """Only members the root manifest's globs name are walked, never a vendored project."""
        base = _stand_up_workspace(tmp_path, "real_pkg")
        vendored = base / "vendor" / "tool"
        (vendored / "src" / "ghost_pkg").mkdir(parents=True)
        (vendored / "src" / "ghost_pkg" / "__init__.py").write_text("", encoding="utf-8")
        (vendored / "pyproject.toml").write_text('[project]\nname = "ghost"\n', encoding="utf-8")

        assert _declared_member_dirs(base) == (base / "packages" / "member0",)
        assert _shipped_src_packages(base) == ("real_pkg",)

    def test_the_disk_roster_refuses_a_workspace_with_no_packages(self, tmp_path: pathlib.Path) -> None:
        """An empty roster raises rather than passing vacuously."""
        base = _stand_up_workspace(tmp_path)

        with pytest.raises(AssertionError, match="no importable src packages"):
            _shipped_src_packages(base)

    def test_imports_exactly_the_derived_roster(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Every member a scratch manifest ships (incl. a planted twelfth) is imported, in order."""
        base = _stand_up_workspace(tmp_path, "alpha_pkg", "beta_pkg", "twelfth_pkg")
        fake = FakeRun()
        module = load_script("install_graph")
        monkeypatch.setattr(module, "_run", fake)

        module._import_members("probe-python", base=base)

        assert fake.commands == [
            ["probe-python", "-c", f"import {name}"] for name in member_import_names(base)
        ]

    def test_names_the_member_that_failed_to_import(
        self, tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A failed import names the exact member and exits 4, stopping at the first failure."""
        base = _stand_up_workspace(tmp_path, "alpha_pkg", "beta_pkg", "gamma_pkg")
        module = load_script("install_graph")
        roster = list(member_import_names(base))
        failing = roster[1]
        seen: list[str] = []

        def selective_run(command, *, capture=True, check=False, env=None, input=None, timeout=None):
            name = command[2].removeprefix("import ")
            seen.append(name)
            code = 4 if name == failing else 0
            return subprocess.CompletedProcess(command, code, "", f"boom {name}" if code else "")

        monkeypatch.setattr(module, "_run", selective_run)

        with pytest.raises(SystemExit) as excinfo:
            module._import_members("probe-python", base=base)

        assert excinfo.value.code == 4
        assert seen == [roster[0], failing]
        assert f"Import failed for {failing}" in capsys.readouterr().err
