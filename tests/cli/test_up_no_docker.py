"""``crawlutron up`` failure modes: binary, daemon, image, and the native door.

Docker absence, daemon unreachability, and image absence are distinct typed
failures; only image absence may pull, and ``--no-docker`` runs the service.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping

from crawlutron.deployment import (
    DockerBinaryMissing,
    DockerDaemonUnreachable,
    ImageMissing,
    NativePortBusy,
    run_up,
)
from crawlutron_cli.__main__ import EXIT_SERVER_OR_TRANSPORT, EXIT_SUCCESS, EXIT_USAGE


class _FakeProc:
    """A spawned-process double carrying only the liveness door run_up reads."""

    def __init__(self, poll: int | None = None) -> None:
        self._poll = poll

    def poll(self) -> int | None:
        return self._poll


class _ScriptedSpawn:
    """Records every spawn argv and answers a fake process handle."""

    def __init__(self, poll: int | None = None) -> None:
        self.argvs: list[list[str]] = []
        self._poll = poll

    def __call__(self, argv: list[str]) -> _FakeProc:
        self.argvs.append(list(argv))
        return _FakeProc(self._poll)


class _ScriptedRun:
    """Scripted docker/curl runner: a prefix exit map plus a curl answer queue.

    ``curl_codes`` answers curl calls in order, repeating the last value, so the
    busy pre-check and the health wait can be staged (refuse, then answer).
    """

    def __init__(
        self,
        exits: Mapping[tuple[str, ...], int] | None = None,
        curl_codes: tuple[int, ...] = (0,),
    ) -> None:
        self.calls: list[list[str]] = []
        self._exits = dict(exits or {})
        self._curl_codes = curl_codes
        self._curl_i = 0

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        for prefix, code in self._exits.items():
            if tuple(argv[: len(prefix)]) == prefix:
                return subprocess.CompletedProcess(argv, code, "", "")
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
    """A spawned service that exits before health reports its exit code."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1,))
    spawn = _ScriptedSpawn(poll=1)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "exited during startup" in stderr, stderr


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
    assert "apps/service/Dockerfile" in builds[0], builds[0]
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
    """A live process that never answers /health is a transport error naming the URL."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = _ScriptedRun(curl_codes=(1,))
    spawn = _ScriptedSpawn(poll=None)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *a, **k: None)
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "did not become healthy" in capsys.readouterr().err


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
