"""The install-graph propagation wait: not-yet-published, broken, and the quiet path."""

from __future__ import annotations

import pathlib
import subprocess

import pytest

from tests.release._install_graph_doubles import NOT_FOUND, result_of, sequenced_run
from tests.release._script_loader import load_script


class TestPropagationWait:
    """The install probe distinguishes index propagation from a genuinely broken artifact."""

    def test_a_not_found_install_resolves_on_a_later_attempt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A not-found report retries inside the window and installs when the index catches up.

        Mutant killed: a door that exits on the first not-found failure instead of retrying.
        """
        module = load_script("install_graph")
        run, commands = sequenced_run(result_of(1, NOT_FOUND), result_of(0))
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry("pip", "clean-venv", "0.6.2")

        installs = [command for command in commands if "install" in command]
        assert len(installs) == 2
        assert not any(command[:2] == ["pip", "download"] for command in commands)

    def test_a_published_member_installs_once_without_entering_the_wait(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The quiet path: every member published means one attempt, no probe and no sleep.

        Mutant killed: disabling the success early-return, which then reads the empty
        report, enters the failure branch and exits 3 on an already-published index.
        """
        module = load_script("install_graph")
        run, commands = sequenced_run(result_of(0))
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry("pip", "crawlutron", "0.6.2")

        assert [command[:2] for command in commands] == [["pip", "install"]]

    def test_the_wait_probes_with_the_probe_environments_pip(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Every pip invocation uses the venv interpreter the caller passed, never PATH's.

        Mutant killed: probing ``pip download`` on the runner's PATH instead of the
        probe venv, which resolves the specs against the wrong index configuration.
        """
        module = load_script("install_graph")
        venv_pip = "/probe/bin/pip"
        window_fail = result_of(1, NOT_FOUND)
        run, commands = sequenced_run(*([window_fail] * module.INSTALL_ATTEMPTS), result_of(0), result_of(0))
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry(venv_pip, "crawlutron", "0.6.2")

        assert commands
        assert {command[0] for command in commands} == {venv_pip, "sleep"}

    def test_an_install_failure_without_a_not_found_report_never_waits(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failure naming no missing distribution fails after one window, never a propagation wait.

        Mutant killed: a door that waits out every failure, masking a broken artifact as slow propagation.
        """
        module = load_script("install_graph")
        run, commands = sequenced_run(result_of(1, "error: connection reset by peer"))
        monkeypatch.setattr(module, "_run", run)

        with pytest.raises(SystemExit) as exit_code:
            module._install_with_retry("pip", "crawlutron", "0.6.2")

        assert exit_code.value.code == 3
        assert not any(command[:2] == ["pip", "download"] for command in commands)
        installs = [command for command in commands if "install" in command]
        assert len(installs) == module.INSTALL_ATTEMPTS
        assert "missing-distribution report" in capsys.readouterr().err

    def test_a_missing_dependency_is_probed_then_installed(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """An exhausted not-found window probes the captured spec, then installs once it is offered.

        Mutant killed: a door that reports never-resolved without probing the named dependency.
        """
        module = load_script("install_graph")
        window_fail = result_of(1, NOT_FOUND)
        run, commands = sequenced_run(*([window_fail] * module.INSTALL_ATTEMPTS), result_of(0), result_of(0))
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry("pip", "crawlutron", "0.6.2")

        probes = [command for command in commands if command[:2] == ["pip", "download"]]
        assert probes and NOT_FOUND.split("for ")[1] in probes[0]
        installs = [command for command in commands if "install" in command]
        assert len(installs) == module.INSTALL_ATTEMPTS + 1
        assert "began offering crawlutron-mcp-sdk>=0.7.0 after 1 probe(s)" in capsys.readouterr().out

    def test_a_spec_the_index_never_offers_reports_the_propagation_verdict(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Probe exhaustion names the absent spec and the propagation class, not a generic failure.

        Mutant killed: a door that reports exhaustion without naming which spec never appeared.
        """
        module = load_script("install_graph")
        run, commands = sequenced_run(result_of(1, NOT_FOUND), result_of(1, NOT_FOUND))
        monkeypatch.setattr(module, "_run", run)

        with pytest.raises(SystemExit) as exit_code:
            module._install_with_retry("pip", "crawlutron", "0.6.2")

        assert exit_code.value.code == 3
        err = capsys.readouterr().err
        assert "crawlutron-mcp-sdk>=0.7.0" in err
        assert "propagation" in err
        assert "timed out" not in err
        probes = [command for command in commands if command[:2] == ["pip", "download"]]
        assert len(probes) == module.DEP_WAIT_PROBES

    def test_a_member_that_appears_then_still_fails_reds_as_broken(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A final window that fails for another reason is broken, never "never offered".

        Mutant killed: classifying the final window's failure as a propagation verdict
        without re-reading the report it just failed with.
        """
        module = load_script("install_graph")
        window_fail = result_of(1, NOT_FOUND)
        broken = result_of(1, "error: [SSL: CERTIFICATE_VERIFY_FAILED]")
        run, _ = sequenced_run(*([window_fail] * module.INSTALL_ATTEMPTS), result_of(0), broken)
        monkeypatch.setattr(module, "_run", run)

        with pytest.raises(SystemExit) as exit_code:
            module._install_with_retry("pip", "crawlutron", "0.6.2")

        assert exit_code.value.code == 3
        err = capsys.readouterr().err
        assert "still failed" in err and "not a propagation delay" in err
        assert "never offered" not in err

    def test_the_wait_counts_the_probes_it_actually_needed(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A third-probe success reports three probes, so the log states what really happened.

        Mutant killed: printing a fixed probe count instead of the loop's attempt index.
        """
        module = load_script("install_graph")
        window_fail = result_of(1, NOT_FOUND)
        run, commands = sequenced_run(
            *([window_fail] * module.INSTALL_ATTEMPTS),
            window_fail,
            window_fail,
            result_of(0),
            result_of(0),
        )
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry("pip", "crawlutron", "0.6.2")

        probes = [command for command in commands if command[:2] == ["pip", "download"]]
        assert len(probes) == 3
        assert "after 3 probe(s)" in capsys.readouterr().out

    def test_the_wait_sleeps_its_declared_probe_interval(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The band row pins the constant; this row pins the argv that spends it.

        Mutant killed: the sleep site inlined as ``str(1)`` keeps every band row green
        while recovery collapses, because only the argv decides the real wait.
        """
        module = load_script("install_graph")
        window_fail = result_of(1, NOT_FOUND)
        run, commands = sequenced_run(
            *([window_fail] * module.INSTALL_ATTEMPTS), window_fail, window_fail, result_of(0), result_of(0)
        )
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry("pip", "crawlutron", "0.6.2")

        sleeps = [command[1] for command in commands if command[0] == "sleep"]
        assert set(sleeps) == {str(module.ATTEMPT_SLEEP_SECONDS), str(module.DEP_WAIT_SLEEP_SECONDS)}
        assert sleeps.count(str(module.DEP_WAIT_SLEEP_SECONDS)) == 2

    def test_a_listed_spec_that_fails_to_fetch_fails_fast(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The same non-not-found probe report twice exits as broken, never into the full wait.

        Mutant killed: a door that treats a broken listed artifact as a propagation delay.
        """
        module = load_script("install_graph")
        window_fail = result_of(1, NOT_FOUND)
        broken = result_of(1, "THESE PACKAGES DO NOT MATCH THE HASHES")
        run, commands = sequenced_run(
            *([window_fail] * module.INSTALL_ATTEMPTS),
            broken,
            broken,
        )
        monkeypatch.setattr(module, "_run", run)

        with pytest.raises(SystemExit) as exit_code:
            module._install_with_retry("pip", "clean-venv", "0.6.2")

        assert exit_code.value.code == 3
        err = capsys.readouterr().err
        assert "not a propagation delay" in err
        assert "crawlutron-mcp-sdk>=0.7.0" in err
        assert "the index listed" not in err, "the report names no listing, so the message must not claim one"
        probes = [command for command in commands if command[:2] == ["pip", "download"]]
        assert len(probes) == 2

    def test_a_transient_probe_failure_keeps_waiting(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """One blip inside the wait is retried, not read as a broken artifact.

        Mutant killed: classifying any non-not-found probe report as broken on its first sight.
        """
        module = load_script("install_graph")
        window_fail = result_of(1, NOT_FOUND)
        run, commands = sequenced_run(
            *([window_fail] * module.INSTALL_ATTEMPTS),
            result_of(1, "error: connection reset by peer"),
            window_fail,
            result_of(0),
            result_of(0),
        )
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry("pip", "crawlutron", "0.6.2")

        probes = [command for command in commands if command[:2] == ["pip", "download"]]
        assert len(probes) == 3
        assert "after 3 probe(s)" in capsys.readouterr().out

    def test_the_probe_cleans_up_its_scratch_downloads(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
    ) -> None:
        """The probe's download target is a private directory it removes on the way out.

        Mutant killed: probing into the shared world-writable temp dir and leaving residue.
        """
        module = load_script("install_graph")
        seen: list[pathlib.Path] = []
        scratch = tmp_path / "probe-dir"

        class _TempfileStub:
            def mkdtemp(self, prefix: str = "") -> str:
                assert prefix == "crawlutron-probe-"
                scratch.mkdir()
                return str(scratch)

        def fake_run(
            command: list[str], capture: bool = True, timeout: float | None = None
        ) -> subprocess.CompletedProcess[str]:
            if command[:2] == ["pip", "download"]:
                seen.append(pathlib.Path(command[command.index("-d") + 1]))
            return result_of(0)

        monkeypatch.setattr(module, "_run", fake_run)
        monkeypatch.setattr(module, "tempfile", _TempfileStub())

        module._wait_for_specs("pip", ("crawlutron-mcp-sdk>=0.7.0",))

        assert seen == [scratch]
        assert not scratch.exists(), "the scratch download dir must be removed"

    def test_not_found_specs_are_parsed_from_both_pip_report_forms(self) -> None:
        """Both not-found shapes yield the deduplicated spec list; stderr without them yields none.

        Mutant killed: a parser that recognizes only the summary form and drops the detail line.
        """
        module = load_script("install_graph")
        stderr = (
            "ERROR: Could not find a version that satisfies the requirement "
            "crawlutron-mcp-sdk>=0.7.0 (from crawlutron) (from versions: none)\n"
            "ERROR: No matching distribution found for crawlutron-mcp-sdk>=0.7.0\n"
            "ERROR: No matching distribution found for crawlutron-sdk>=0.5.0\n"
        )

        assert module._pip_requirement_specs(stderr) == (
            "crawlutron-mcp-sdk>=0.7.0",
            "crawlutron-sdk>=0.5.0",
        )
        assert module._pip_requirement_specs("error: connection reset by peer") == ()


class TestWaitOrder:
    """The wait's shape in time: which command precedes which, asserted on argv, never a duration."""

    def test_the_wait_sleeps_before_each_re_probe_and_only_then(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The recorded order alternates probe, sleep, probe — never two probes back-to-back.

        Mutant killed: the dep sleep moved to the loop tail, where the not-found
        ``continue`` bypasses it and every retry re-asks the index immediately.
        """
        module = load_script("install_graph")
        window_fail = result_of(1, NOT_FOUND)
        run, commands = sequenced_run(
            *([window_fail] * module.INSTALL_ATTEMPTS), window_fail, window_fail, result_of(0), result_of(0)
        )
        monkeypatch.setattr(module, "_run", run)

        module._install_with_retry("pip", "crawlutron", "0.6.2")

        probes = [index for index, command in enumerate(commands) if command[:2] == ["pip", "download"]]
        order = [
            "probe" if command[:2] == ["pip", "download"] else "sleep"
            for command in commands[min(probes) : max(probes) + 1]
        ]
        assert order == ["probe", "sleep", "probe", "sleep", "probe"]
