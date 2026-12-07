"""``crawlutron up`` failure modes: binary, daemon, image, and the native door.

Docker absence, daemon unreachability, and image absence are distinct typed
failures; only image absence may pull, and ``--no-docker`` runs the service.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

from crawlutron.deployment import (
    DockerBinaryMissing,
    DockerDaemonUnreachable,
    ImageMissing,
    NativePortBusy,
    run_up,
)
from crawlutron_cli.__main__ import EXIT_SERVER_OR_TRANSPORT, EXIT_SUCCESS, EXIT_USAGE
from tests._clocks import Timeline


class _FakeProc:
    """A spawned-process double carrying only the liveness door run_up reads."""

    def __init__(self, poll: int | None = None, polls: tuple[int | None, ...] | None = None) -> None:
        self._polls = list(polls) if polls is not None else None
        self._poll = poll

    def poll(self) -> int | None:
        if self._polls:
            return self._polls.pop(0)
        return self._poll


class _ScriptedSpawn:
    """Records every spawn argv and answers a fake process handle."""

    def __init__(self, poll: int | None = None, polls: tuple[int | None, ...] | None = None) -> None:
        self.argvs: list[list[str]] = []
        self._poll = poll
        self._polls = polls

    def __call__(self, argv: list[str]) -> _FakeProc:
        self.argvs.append(list(argv))
        return _FakeProc(self._poll, self._polls)


class _ScriptedRun:
    """Scripted docker/curl runner: a prefix exit map plus a curl answer queue.

    ``curl_codes`` answers curl calls in order, repeating the last value, so the
    busy pre-check and the health wait can be staged (refuse, then answer).
    """

    def __init__(
        self,
        exits: Mapping[tuple[str, ...], int] | None = None,
        curl_codes: tuple[int, ...] = (0,),
        details: Mapping[tuple[str, ...], str] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self._exits = dict(exits or {})
        self._details = dict(details or {})
        self._curl_codes = curl_codes
        self._curl_i = 0

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        for prefix, code in self._exits.items():
            if tuple(argv[: len(prefix)]) == prefix:
                return subprocess.CompletedProcess(argv, code, "", self._details.get(prefix, ""))
        if argv[0] == "curl":
            code = self._curl_codes[min(self._curl_i, len(self._curl_codes) - 1)]
            self._curl_i += 1
            return subprocess.CompletedProcess(argv, code, "ok" if code == 0 else "", "")
        return subprocess.CompletedProcess(argv, 0, "container-1", "")


def test_daemon_unreachable_error_is_distinct_from_image_absent():
    """The docker failure modes are distinct types, not one message."""
    assert not issubclass(DockerDaemonUnreachable, ImageMissing)
    assert not issubclass(NativePortBusy, ImageMissing)
    assert not issubclass(DockerBinaryMissing, ImageMissing)


def test_daemon_unreachable_never_pulls(capsys):
    """Mutant killed: treating any docker failure as image absence and pulling."""
    run = _ScriptedRun({("docker", "info"): 1, ("docker", "image"): 1, ("docker", "pull"): 1})
    code = run_up(["--image", "img", "--tag", "1.2.3", "--yes"], run=run)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert not any(c[1] == "pull" for c in run.calls), "a dead daemon is not an image absence"
    stderr = capsys.readouterr().err
    assert "daemon unreachable" in stderr, stderr


def test_docker_missing_with_build_intent_is_a_typed_binary_error(monkeypatch, capsys):
    """--build means docker: a missing binary refuses; it never falls back to native."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: None)
    spawn = _ScriptedSpawn()
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build"], run=_ScriptedRun(), spawn=spawn)
    assert code == EXIT_USAGE
    assert spawn.argvs == [], "an explicit docker build never falls back to native"
    assert "docker is not on PATH" in capsys.readouterr().err


def test_docker_missing_auto_natives_from_the_service_entrypoint(monkeypatch, capsys):
    """Docker absent and no build intent: start natively through crawlutron-service."""
    monkeypatch.setattr(
        "crawlutron.deployment.shutil.which", lambda name: None if name == "docker" else f"/bin/{name}"
    )
    run = _ScriptedRun(curl_codes=(1, 0))
    spawn = _ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--tag", "1.2.3", "--yes"], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    assert len(spawn.argvs) == 1
    argv = spawn.argvs[0]
    assert argv[0] == "/bin/crawlutron-service"
    assert argv[1:5] == ["--host", "127.0.0.1", "--port", "8765"]
    out = capsys.readouterr().out
    assert "starting service natively" in out and "--port 8765" in out, out


def test_no_docker_flag_runs_the_service_natively(monkeypatch, capsys):
    """The explicit --no-docker spelling uses the native door even with docker present."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1, 0))
    spawn = _ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    assert spawn.argvs and spawn.argvs[0][0] == "/bin/crawlutron-service"
    assert not any(c[0] == "docker" for c in run.calls), "--no-docker never touches docker"


def test_no_docker_on_an_occupied_port_is_a_typed_busy_refusal(monkeypatch, capsys):
    """Mutant killed: spawning the native service before the busy pre-check."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun()  # every curl answers 0: something is already healthy
    spawn = _ScriptedSpawn()
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert spawn.argvs == [], "a busy port must refuse before spawning a second service"
    assert "already answers" in capsys.readouterr().err


def test_native_entrypoint_missing_refuses_by_name(monkeypatch, capsys):
    """Mutant killed: spawning a bare ``python -m crawlutron_service`` fallback."""
    monkeypatch.setattr(
        "crawlutron.deployment.shutil.which", lambda name: "/usr/bin/docker" if name == "docker" else None
    )
    code = run_up(["--no-docker"], run=_ScriptedRun(), spawn=_ScriptedSpawn())
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "crawlutron-service is not on PATH" in capsys.readouterr().err


def test_native_process_dying_during_startup_reports_the_exit(monkeypatch, capsys):
    """A spawned service that exits before health aborts the wait at once."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1,))
    spawn = _ScriptedSpawn(poll=1)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker", "--health-timeout", "5"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "exited while waiting for" in stderr and "exit 1" in stderr, stderr
    assert len([c for c in run.calls if c[0] == "curl"]) == 1, "a dead child aborts before a second probe"


def test_no_docker_with_an_explicit_image_refuses(monkeypatch, capsys):
    """--no-docker ignores --image/--tag; the contradiction is a usage error."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--no-docker", "--tag", "1.2.3"], run=_ScriptedRun(), spawn=_ScriptedSpawn())
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "--no-docker" in stderr and "--tag" in stderr, stderr


def test_build_flag_builds_the_local_image_without_pulling(monkeypatch, capsys, tmp_path):
    """--build runs docker build with the service Dockerfile; pull never runs."""
    (tmp_path / "apps" / "service").mkdir(parents=True)
    (tmp_path / "apps" / "service" / "Dockerfile").write_text("# context\n")
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun()
    code = run_up(
        ["--image", "local/img", "--tag", "9.9.9", "--build", "--no-wait-for-health"],
        run=run,
        cwd=tmp_path,
    )
    assert code == EXIT_SUCCESS
    builds = [c for c in run.calls if c[1] == "build"]
    assert builds, "no docker build call recorded"
    assert str(tmp_path / "apps" / "service" / "Dockerfile") in builds[0], builds[0]
    dockerfile = builds[0][builds[0].index("-f") + 1]
    assert Path(dockerfile).is_absolute(), "a relative -f resolves from the wrong cwd"
    assert "local/img:9.9.9" in builds[0], builds[0]
    assert not any(c[1] == "pull" for c in run.calls), "--build never pulls"
    assert any(c[1] == "run" for c in run.calls), "a built image still starts"


def test_build_without_a_repo_context_refuses_typed(monkeypatch, capsys, tmp_path):
    """No apps/service/Dockerfile above the working directory: typed refusal."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build"], run=_ScriptedRun(), cwd=tmp_path)
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "apps/service/Dockerfile" in stderr, stderr


def test_build_failure_surfaces_the_builder_output(monkeypatch, capsys, tmp_path):
    """A failing docker build names its cause and exits as a transport error."""
    (tmp_path / "apps" / "service").mkdir(parents=True)
    (tmp_path / "apps" / "service" / "Dockerfile").write_text("# context\n")
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun({("docker", "build"): 1})
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build"], run=run, cwd=tmp_path)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "docker build failed" in capsys.readouterr().err


def test_latest_tag_is_still_refused_in_docker_mode(monkeypatch, capsys):
    """The auto-deploy guard keeps its door in docker mode."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun()
    code = run_up(["--image", "img", "--tag", "latest"], run=run)
    assert code == EXIT_USAGE
    assert not any(c[0] == "docker" for c in run.calls)


def test_docker_mode_still_requires_a_tag(monkeypatch, capsys):
    """Docker mode without --tag refuses with usage."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--image", "img", "--yes"], run=_ScriptedRun())
    assert code == EXIT_USAGE
    assert "--tag" in capsys.readouterr().err


def test_build_and_no_docker_together_refuse(monkeypatch, capsys):
    """--build is a docker operation: pairing it with --no-docker is a usage error."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun()
    spawn = _ScriptedSpawn()
    code = run_up(["--build", "--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_USAGE
    assert spawn.argvs == [] and not any(call[0] == "docker" for call in run.calls)
    assert "drop --no-docker" in capsys.readouterr().err


def test_native_start_without_waiting_returns_before_the_health_probe(monkeypatch, capsys):
    """--no-wait-for-health on the native door returns success and never curls health."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1,))
    spawn = _ScriptedSpawn()
    code = run_up(["--no-docker", "--no-wait-for-health"], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    assert len(spawn.argvs) == 1
    curls = [call for call in run.calls if call[0] == "curl"]
    assert len(curls) == 1, "only the busy pre-check runs; the health wait is skipped"


def test_native_service_alive_but_unhealthy_reports_the_url(monkeypatch, capsys):
    """A live process that never answers /health is a transport error naming the URL.

    The clock is scripted, so the 30 s budget costs no wall time; the exact probe
    count pins the deadline arithmetic (one busy pre-check, then one per poll).
    """
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1,))
    spawn = _ScriptedSpawn(poll=None)
    timeline = Timeline()
    monkeypatch.setattr("crawlutron.deployment.time.monotonic", timeline)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", timeline.advance)
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "did not become healthy" in capsys.readouterr().err
    curls = [call for call in run.calls if call[0] == "curl"]
    assert len(curls) == 31, "30 s at 1 s polls: one busy pre-check plus 30 health probes"


def test_a_spawn_that_cannot_exec_is_a_typed_start_error(monkeypatch, capsys):
    """An OSError from exec surfaces as a typed start error, never a traceback."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")

    def failing_spawn(argv: list[str]) -> _FakeProc:
        raise OSError("exec format error")

    code = run_up(["--no-docker"], run=_ScriptedRun(curl_codes=(1,)), spawn=failing_spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "cannot start /bin/crawlutron-service" in stderr, stderr
    assert "exec format error" in stderr, stderr


def test_native_start_uses_the_production_detached_spawn(monkeypatch, capsys):
    """No spawn= override: the real door detaches and silences the entrypoint process."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    seen: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> _FakeProc:
        seen["argv"] = argv
        seen.update(kwargs)
        return _FakeProc()

    monkeypatch.setattr("crawlutron.deployment.subprocess.Popen", fake_popen)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker"], run=_ScriptedRun(curl_codes=(1, 0)))
    assert code == EXIT_SUCCESS
    assert seen["argv"] == ["/bin/crawlutron-service", "--host", "127.0.0.1", "--port", "8765"]
    assert seen["start_new_session"] is True
    assert seen["stdout"] is subprocess.DEVNULL and seen["stderr"] is subprocess.DEVNULL


def test_a_native_child_that_dies_after_answering_health_fails_the_start(monkeypatch, capsys):
    """Mutant killed: reporting 'up and healthy' for a process that already exited."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1, 0))
    spawn = _ScriptedSpawn(polls=(None, 1))
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "exited after answering /health" in stderr, stderr


def test_image_inspect_failing_for_any_other_reason_never_pulls(monkeypatch, capsys):
    """Mutant killed: reading every inspect failure as absence and pulling on a dead daemon."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(
        exits={("docker", "image", "inspect"): 1},
        details={
            (
                "docker",
                "image",
                "inspect",
            ): "Cannot connect to the Docker daemon at unix:///var/run/docker.sock"
        },
    )
    code = run_up(["--image", "img", "--tag", "1.2.3", "--pull"], run=run)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert not any(c[1] == "pull" for c in run.calls), "an inspect failure is not an image absence"
    stderr = capsys.readouterr().err
    assert "docker image inspect failed" in stderr and "Cannot connect" in stderr, stderr


def test_a_genuinely_absent_image_still_offers_the_pull(monkeypatch, capsys):
    """Control for the classifier: a real 'No such image' answer still pulls."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(
        exits={("docker", "image", "inspect"): 1},
        details={("docker", "image", "inspect"): "Error response from daemon: No such image: img:1.2.3"},
    )
    code = run_up(["--image", "img", "--tag", "1.2.3", "--pull", "--no-wait-for-health"], run=run)
    assert code == EXIT_SUCCESS
    assert any(c[1] == "pull" for c in run.calls), "a genuinely absent image is pullable"


def test_malformed_base_url_is_a_usage_refusal_naming_a_usable_url(monkeypatch, capsys):
    """Mutant killed: letting a ValueError/typed start error escape as a crash or code 3."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    argv = ["--no-docker", "--base-url", "http://::1:8765"]
    code = run_up(argv, run=_ScriptedRun(), spawn=_ScriptedSpawn())
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "malformed base URL" in stderr and "http://127.0.0.1:8765" in stderr, stderr


def test_a_missing_curl_binary_is_a_typed_transport_refusal(monkeypatch, capsys):
    """Mutant killed: an uncaught FileNotFoundError when curl is absent."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", "curl")

    code = run_up(["--no-docker"], run=run, spawn=_ScriptedSpawn())
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "curl is not on PATH" in capsys.readouterr().err


def test_pull_with_no_docker_refuses(monkeypatch, capsys):
    """--pull is a docker operation, refused rather than silently ignored."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--no-docker", "--pull"], run=_ScriptedRun(), spawn=_ScriptedSpawn())
    assert code == EXIT_USAGE
    assert "--pull is a docker operation" in capsys.readouterr().err


def test_build_and_pull_together_refuse(monkeypatch, capsys):
    """A build followed by a pull would discard the freshly built tag."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build", "--pull"], run=_ScriptedRun())
    assert code == EXIT_USAGE
    assert "mutually exclusive" in capsys.readouterr().err


def test_a_port_less_base_url_probes_the_port_it_publishes(monkeypatch, capsys):
    """Mutant killed: publishing 8765 while probing the URL's implicit port 80."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1, 0))
    spawn = _ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker", "--base-url", "http://127.0.0.1"], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    assert spawn.argvs[0][1:5] == ["--host", "127.0.0.1", "--port", "8765"]
    curls = [c for c in run.calls if c[0] == "curl"]
    assert curls and curls[0][-1] == "http://127.0.0.1:8765/health", curls
    assert "--port 8765" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("base_url", "expected_probe", "expected_host"),
    [
        ("http://[::1]", "http://[::1]:8765/health", "::1"),
        ("http://[::1]:9000", "http://[::1]:9000/health", "::1"),
    ],
)
def test_a_bracketed_ipv6_base_url_keeps_its_brackets(monkeypatch, base_url, expected_probe, expected_host):
    """Mutant killed: rebuilding a parsed IPv6 host without its brackets."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1, 0))
    spawn = _ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker", "--base-url", base_url], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    curls = [call for call in run.calls if call[0] == "curl"]
    assert curls[0][-1] == expected_probe, curls[0]
    published_port = expected_probe.rsplit(":", 1)[1].split("/")[0]
    assert spawn.argvs[0][1:5] == ["--host", expected_host, "--port", published_port]


@pytest.mark.parametrize(
    ("base_url", "expected_probe", "expected_host"),
    [
        ("http://user:secret@[::1]:9000/sub", "http://[::1]:9000/health", "::1"),
        ("http://user:secret@127.0.0.1/sub", "http://127.0.0.1:8765/health", "127.0.0.1"),
    ],
)
def test_a_base_url_credential_or_path_is_never_re_emitted(
    monkeypatch, capsys, base_url, expected_probe, expected_host
):
    """Mutant killed: returning the input verbatim whenever it already carries a port."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1, 0))
    spawn = _ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker", "--base-url", base_url], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    curls = [call for call in run.calls if call[0] == "curl"]
    assert curls[0][-1] == expected_probe, curls[0]
    assert spawn.argvs[0][2] == expected_host
    assert "secret" not in " ".join(" ".join(call) for call in run.calls)


def test_pull_without_a_docker_binary_refuses_instead_of_nativizing(monkeypatch, capsys):
    """--pull is docker intent: a missing binary refuses, it never starts natively."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: None)
    spawn = _ScriptedSpawn()
    code = run_up(["--tag", "1.2.3", "--pull"], run=_ScriptedRun(), spawn=spawn)
    assert code == EXIT_USAGE
    assert spawn.argvs == [], "docker intent must never fall back to the native door"
    assert "docker is not on PATH" in capsys.readouterr().err


def test_docker_mode_missing_curl_is_a_typed_refusal_not_a_traceback(monkeypatch, capsys):
    """Mutant killed: leaving the health wait outside run_up's typed handler."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        if argv[0] == "curl":
            raise FileNotFoundError(2, "No such file or directory", "curl")
        return subprocess.CompletedProcess(argv, 0, "container-1", "")

    code = run_up(["--image", "img", "--tag", "1.2.3", "--yes"], run=run)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "curl is not on PATH" in capsys.readouterr().err


def test_a_non_loopback_native_bind_warns(monkeypatch, capsys):
    """The loopback posture is the default; a wider bind is named on stderr."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    spawn = _ScriptedSpawn()
    code = run_up(
        ["--no-docker", "--base-url", "http://0.0.0.0:9001", "--no-wait-for-health"],
        run=_ScriptedRun(curl_codes=(1,)),
        spawn=spawn,
    )
    assert code == EXIT_SUCCESS
    assert spawn.argvs[0][2] == "0.0.0.0"
    assert "non-loopback" in capsys.readouterr().err
