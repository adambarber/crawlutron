"""Docker lifecycle: ``crawlutron up`` publishes the base-url-derived host port and
bounds each curl /health attempt with ``--max-time``. Hermetic: scripted
subprocess, no Docker daemon or network.
"""

from __future__ import annotations

import io
import subprocess
import tomllib
from dataclasses import dataclass

import pytest

from crawlutron.deployment import DEFAULT_IMAGE, run_up
from crawlutron_cli.__main__ import (
    EXIT_SERVER_OR_TRANSPORT,
    EXIT_SUCCESS,
    EXIT_USAGE,
)
from crawlutron_cli.__main__ import (
    run_up as cli_run_up,
)
from tests._clocks import Timeline
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files


@dataclass(frozen=True)
class _Outcome:
    """One command family's scripted answer: exit code and captured streams."""

    returncode: int = 0
    stdout: str = ""
    stderr: str = ""


class _ClosedStdin:
    """A stdin that cannot be read: reading it raises instead of returning a line."""

    def readline(self) -> str:
        raise ValueError("I/O operation on closed file")


class _ScriptedRun:
    """Scripted subprocess runner that records every call and answers like docker.

    ``info`` and ``image inspect`` answer by presence; ``pull``, ``run`` and ``curl`` are
    stated per test, and the recorded argv is read back.
    """

    def __init__(
        self,
        *,
        image_present: bool = True,
        pull: _Outcome | None = None,
        run: _Outcome | None = None,
        curl: _Outcome | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self.image_present = image_present
        self.pull = _Outcome() if pull is None else pull
        self.run = _Outcome(stdout="container-1") if run is None else run
        self.curl = _Outcome(stdout="ok") if curl is None else curl

    def __call__(
        self,
        argv: list[str],
        capture_output: bool = True,
        text: bool = True,
        check: bool = False,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """Answer one family; the signature is exactly what the deployment door passes.

        ``capture_output``/``text``/``timeout``/``check`` are modelled by construction --
        captured text, no process, and the production caller's ``check=False``.
        """
        assert capture_output and text, "the scripted runner only answers captured text runs"
        assert timeout is None or timeout > 0, "a subprocess timeout is always positive"
        assert check is False, "the deployment door never asks the runner to raise"
        self.calls.append(list(argv))
        return self._answer_for(argv)

    def _answer_for(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        """The scripted answer for one command family, decided by its argv."""
        if argv[1:2] == ["info"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:3] == ["image", "inspect"]:
            if self.image_present:
                return subprocess.CompletedProcess(argv, 0, "", "")
            return subprocess.CompletedProcess(
                argv, 1, "", f"Error response from daemon: No such image: {argv[-1]}"
            )
        if argv[1:2] == ["pull"]:
            return subprocess.CompletedProcess(argv, self.pull.returncode, self.pull.stdout, self.pull.stderr)
        if argv[0] == "curl":
            return subprocess.CompletedProcess(argv, self.curl.returncode, self.curl.stdout, self.curl.stderr)
        return subprocess.CompletedProcess(argv, self.run.returncode, self.run.stdout, self.run.stderr)


def _docker_run_script(image_present: bool = True) -> _ScriptedRun:
    return _ScriptedRun(image_present=image_present)


def _run_call(run: _ScriptedRun) -> list[str]:
    """The one recorded ``docker run`` argv: a second start is a failure, not a pick."""
    run_calls = [c for c in run.calls if c[0] == "docker" and len(c) > 1 and c[1] == "run"]
    assert len(run_calls) == 1, f"expected exactly one docker run, got {run_calls}"
    return run_calls[0]


def _curl_call(run: _ScriptedRun) -> list[str]:
    """The first recorded ``curl`` argv."""
    curl_calls = [c for c in run.calls if c[0] == "curl"]
    assert curl_calls, "no curl call recorded"
    return curl_calls[0]


def _flag_value(argv: list[str], flag: str) -> str:
    """The value immediately after ``flag`` in a recorded argv."""
    return argv[argv.index(flag) + 1]


def _pin_deployment_time(monkeypatch) -> None:
    """Freeze the deployment clock and make sleep advance it."""
    timeline = Timeline()
    monkeypatch.setattr("crawlutron.deployment.time.monotonic", timeline)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", timeline.advance)


def _pin_docker(monkeypatch) -> None:
    """Make the docker binary appear present so run_up reaches the URL door."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda *_args, **_kwargs: "/usr/bin/docker")


def _up(run, args: list[str]) -> int:
    """Run ``crawl up`` with the scripted docker runner."""
    return run_up(args, run=run)


def _up_ok(run, args: list[str]) -> None:
    """Run ``crawl up`` and assert it exits successfully."""
    code = _up(run, args)
    assert code == EXIT_SUCCESS


def test_run_up_image_present_starts_container_and_waits_for_health():
    run = _docker_run_script()
    _up_ok(run, ["--image", "packages/core/crawlutron/crawlutron", "--tag", "1.2.3", "--yes"])
    assert any(c[1:3] == ["image", "inspect"] for c in run.calls)
    assert any(c[1] == "run" for c in run.calls)
    assert any(c[0] == "curl" for c in run.calls)


@pytest.mark.parametrize("stdin", [io.StringIO("n\n"), _ClosedStdin()], ids=["declined", "closed"])
def test_a_declined_pull_prompt_refuses_without_pulling(monkeypatch, stdin):
    """Mutant killed: pulling (or crashing) when the prompt says no or cannot be read."""
    monkeypatch.setattr("crawlutron.deployment.sys.stdin", stdin)
    run = _docker_run_script(image_present=False)
    code = _up(run, ["--image", "packages/core/crawlutron/crawlutron", "--tag", "1.2.3"])
    assert code == EXIT_USAGE
    assert not any(c[1] == "pull" for c in run.calls)


def test_run_up_missing_image_with_yes_pulls_and_starts():
    run = _docker_run_script(image_present=False)
    _up_ok(run, ["--image", "packages/core/crawlutron/crawlutron", "--tag", "1.2.3", "--yes"])
    assert any(c[1] == "pull" for c in run.calls)
    assert any(c[1] == "run" for c in run.calls)


def test_run_up_refuses_latest_tag():
    run = _docker_run_script()
    code = _up(run, ["--image", "packages/core/crawlutron/crawlutron", "--tag", "latest"])
    assert code == EXIT_USAGE
    assert not any(c[1] == "pull" for c in run.calls)
    assert not any(c[1] == "run" for c in run.calls)


def test_run_up_no_wait_for_health_starts_without_curl():
    run = _docker_run_script()
    code = _up(
        run,
        ["--image", "packages/core/crawlutron/crawlutron", "--tag", "1.2.3", "--yes", "--no-wait-for-health"],
    )
    assert code == EXIT_SUCCESS
    assert any(c[1] == "run" for c in run.calls)
    assert not any(c[0] == "curl" for c in run.calls)


@pytest.mark.parametrize(
    ("args_extra", "expected_publish"),
    [
        ([], "127.0.0.1:8765:8765"),
        (["--base-url", "http://127.0.0.1:9999"], "127.0.0.1:9999:8765"),
    ],
    ids=["default-base-url", "base-url-derived-host-port"],
)
def test_run_up_publishes_the_base_url_host_port(args_extra, expected_publish):
    """Mutant killed: a hardcoded host port, or a publish that ignores --base-url."""
    run = _docker_run_script()
    _up_ok(run, ["--image", "img", "--tag", "1.2.3", "--yes", *args_extra])
    assert _flag_value(_run_call(run), "-p") == expected_publish


def test_run_up_curl_attempt_carries_bounded_max_time(monkeypatch):
    """Each curl /health attempt carries --max-time bounded by the remaining budget."""
    run = _docker_run_script()
    _pin_deployment_time(monkeypatch)
    _up_ok(run, ["--image", "img", "--tag", "1.2.3", "--yes", "--health-timeout", "0.05"])
    max_time = _flag_value(_curl_call(run), "--max-time")
    assert max_time == "0.05", f"the whole remaining budget, exactly: {max_time}"


def test_run_up_curl_max_time_is_the_remaining_budget_not_the_default(monkeypatch):
    """--max-time is the health budget, so it is exactly the budget at the first probe."""
    run = _docker_run_script()
    _pin_deployment_time(monkeypatch)
    _up_ok(run, ["--image", "img", "--tag", "1.2.3", "--yes", "--health-timeout", "0.5"])
    max_time = float(_flag_value(_curl_call(run), "--max-time"))
    assert max_time == 0.5, f"--max-time must be the remaining budget, not a default: {max_time}"


def test_run_up_unbracketed_ipv6_refuses(monkeypatch, capsys):
    """An unbracketed IPv6 literal is a usage refusal naming a usable base URL."""
    _pin_docker(monkeypatch)
    code = run_up(["--image", "img", "--tag", "1.2.3", "--yes", "--base-url", "http://::1:8765"])
    assert code == EXIT_USAGE
    assert "malformed base URL" in capsys.readouterr().err


def test_run_up_malformed_base_url_masks_query_secret_and_userinfo(monkeypatch, capsys):
    """Mutant killed: a malformed base URL error leaking its query secret and userinfo."""
    _pin_docker(monkeypatch)
    code = run_up(
        ["--image", "img", "--tag", "1.2.3", "--yes", "--base-url", "http://u:pw@127.0.0.1:bad/?token=abc"]
    )
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert stderr == (
        "crawlutron up: malformed base URL 'http://127.0.0.1:bad/?token=[REDACTED]': "
        "Port could not be cast to integer value as 'bad'; "
        "pass a URL like http://127.0.0.1:8765\n"
    )


def test_run_up_publishes_the_container_on_an_any_address_bind():
    """The image binds loopback by default; a published port needs 0.0.0.0 inside."""
    run = _docker_run_script()
    _up_ok(run, ["--image", "img", "--tag", "1.2.3", "--yes"])
    assert _flag_value(_run_call(run), "-e") == "CRAWLUTRON_HOST=0.0.0.0"


def test_the_default_image_is_the_published_registry_path():
    """crawlutron/crawlutron does not exist on Docker Hub; the default must resolve."""
    assert DEFAULT_IMAGE == "ghcr.io/adambarber/crawlutron"


def test_the_quickstart_docker_run_publishes_a_reachable_port():
    """The image binds loopback by default, so the documented run must override it."""
    path = REPO_ROOT / "README.md"
    text = discovered_files(path.parent, path.name, include_content=True)[path]
    line = next(row for row in text.splitlines() if row.startswith("docker run"))
    assert "-p 8765:8765" in line, line
    assert "-e CRAWLUTRON_HOST=0.0.0.0" in line, line


def test_run_up_reports_why_the_image_could_not_be_pulled(capsys):
    """The operator sees the pull cause, not only 'did not become healthy'."""
    run = _ScriptedRun(image_present=False, pull=_Outcome(1, "", "manifest unknown"))
    code = run_up(["--image", "ghcr.io/adambarber/nope", "--tag", "1.2.3", "--yes"], run=run)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "pull failed for ghcr.io/adambarber/nope:1.2.3" in stderr
    assert "manifest unknown" in stderr
    assert "did not become healthy" not in stderr


def test_run_up_without_docker_or_the_native_entrypoint_refuses_by_name(monkeypatch, capsys):
    """No docker and no crawlutron-service: name both remedies, never a traceback."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda *_args, **_kwargs: None)
    assert run_up(["--image", "img", "--tag", "1.2.3", "--yes"]) == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "starting natively" in stderr
    assert "install the crawlutron-api package" in stderr and "install Docker" in stderr


def test_run_up_reports_a_failed_docker_run(monkeypatch, capsys):
    """A failing ``docker run`` names its cause and exits as a transport error."""
    run = _ScriptedRun(run=_Outcome(1, "", "port is already allocated"))
    monkeypatch.setattr("crawlutron.deployment.subprocess.run", run)
    code = run_up(["--image", "img", "--tag", "1.2.3", "--yes"])
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "docker run failed" in stderr
    assert "port is already allocated" in stderr


def test_run_up_uses_default_runner_when_run_not_given(monkeypatch):
    """run_up() with no run= argument exercises _default_run."""
    run = _ScriptedRun()
    monkeypatch.setattr("crawlutron.deployment.subprocess.run", run)
    code = run_up(["--image", "img", "--tag", "1.2.3", "--yes", "--no-wait-for-health"])
    assert code == EXIT_SUCCESS
    assert run.calls


def test_run_up_never_becomes_healthy(monkeypatch):
    """A service that never turns healthy exits with a transport error after the deadline."""
    run = _ScriptedRun(curl=_Outcome(1, "", ""))
    _pin_deployment_time(monkeypatch)
    monkeypatch.setattr("crawlutron.deployment.subprocess.run", run)
    code = run_up(["--image", "img", "--tag", "1.2.3", "--yes", "--health-timeout", "0.05"])
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert len([c for c in run.calls if c[0] == "curl"]) == 1, (
        "a 0.05 s budget with 1 s polls gets exactly one probe, never zero"
    )


def test_cli_up_delegates_to_deployment_helper():
    """``crawlutron up`` / ``crawlutron service up`` delegate to the one deployment helper."""
    assert cli_run_up is run_up


def test_mcp_wheel_ships_no_docker_lifecycle_script():
    """The Docker launcher is the CLI's ``crawlutron up``; the MCP wheel must not ship a second."""
    texts = discovered_files(
        REPO_ROOT / "packages" / "mcp",
        "pyproject.toml",
        include_content=True,
    )
    data = tomllib.loads(texts[REPO_ROOT / "packages" / "mcp" / "pyproject.toml"])
    scripts = data["project"].get("scripts", {})
    assert "crawlutron-mcp-up" not in scripts
    assert "crawlutron.deployment:run_up" not in scripts.values()


def test_cli_console_script_declares_main():
    """The CLI app wheel ships ``crawlutron`` -> crawlutron_cli.__main__:main."""
    texts = discovered_files(
        REPO_ROOT / "apps" / "cli",
        "pyproject.toml",
        include_content=True,
    )
    data = tomllib.loads(texts[REPO_ROOT / "apps" / "cli" / "pyproject.toml"])
    scripts = data["project"]["scripts"]
    assert scripts["crawlutron"] == "crawlutron_cli.__main__:main"


def test_cli_does_not_redeclare_default_base_url():
    """http://127.0.0.1:8765 is declared once (deployment.py); preflight.py imports it."""
    path = REPO_ROOT / "apps" / "cli" / "src" / "crawlutron_cli" / "preflight.py"
    sources = discovered_files(path.parent, path.name, include_content=True)
    source = sources[path]
    assert "DEFAULT_BASE_URL = " not in source, "preflight.py must not redeclare DEFAULT_BASE_URL"
    assert "from crawlutron.deployment import DEFAULT_BASE_URL" in source
