"""``crawlutron up`` on the native door: spawn, health wait, and base-URL rows.

Docker absence falls back to the native door; ``--no-docker`` asks for it
explicitly; the base URL is normalised to the origin this CLI probes and binds.
"""

from __future__ import annotations

import subprocess

import pytest

from crawlutron.deployment import run_up
from crawlutron_cli.__main__ import EXIT_SERVER_OR_TRANSPORT, EXIT_SUCCESS, EXIT_USAGE
from tests._clocks import Timeline
from tests.cli._up_harness import FakeProc, ScriptedRun, ScriptedSpawn


def test_docker_missing_auto_natives_from_the_service_entrypoint(monkeypatch, capsys):
    """Docker absent and no build intent: start natively through crawlutron-service."""
    monkeypatch.setattr(
        "crawlutron.deployment.shutil.which", lambda name: None if name == "docker" else f"/bin/{name}"
    )
    run = ScriptedRun(curl_codes=(1, 0))
    spawn = ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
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
    run = ScriptedRun(curl_codes=(1, 0))
    spawn = ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    assert spawn.argvs and spawn.argvs[0][0] == "/bin/crawlutron-service"
    assert not any(c[0] == "docker" for c in run.calls), "--no-docker never touches docker"


def test_no_docker_on_an_occupied_port_is_a_typed_busy_refusal(monkeypatch, capsys):
    """Mutant killed: spawning the native service before the busy pre-check."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun()  # every curl answers 0: something is already healthy
    spawn = ScriptedSpawn()
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert spawn.argvs == [], "a busy port must refuse before spawning a second service"
    assert "already answers" in capsys.readouterr().err


def test_native_entrypoint_missing_refuses_by_name(monkeypatch, capsys):
    """Mutant killed: spawning a bare ``python -m crawlutron_service`` fallback."""
    monkeypatch.setattr(
        "crawlutron.deployment.shutil.which", lambda name: "/usr/bin/docker" if name == "docker" else None
    )
    code = run_up(["--no-docker"], run=ScriptedRun(), spawn=ScriptedSpawn())
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "crawlutron-service is not on PATH" in capsys.readouterr().err


def test_native_process_dying_during_startup_reports_the_exit(monkeypatch, capsys):
    """A spawned service that exits before health aborts the wait at once."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun(curl_codes=(1,))
    spawn = ScriptedSpawn(poll=1)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    code = run_up(["--no-docker", "--health-timeout", "5"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "exited while waiting for" in stderr and "exit 1" in stderr, stderr
    assert len([c for c in run.calls if c[0] == "curl"]) == 1, "a dead child aborts before a second probe"


def test_no_docker_with_an_explicit_image_refuses(monkeypatch, capsys):
    """--no-docker ignores --image/--tag; the contradiction is a usage error."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--no-docker", "--tag", "1.2.3"], run=ScriptedRun(), spawn=ScriptedSpawn())
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "--no-docker" in stderr and "--tag" in stderr, stderr


def test_native_start_without_waiting_returns_before_the_health_probe(monkeypatch, capsys):
    """--no-wait-for-health on the native door returns success and never curls health."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun(curl_codes=(1,))
    spawn = ScriptedSpawn()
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
    run = ScriptedRun(curl_codes=(1,))
    spawn = ScriptedSpawn(poll=None)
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

    def failing_spawn(argv: list[str]) -> FakeProc:
        raise OSError("exec format error")

    code = run_up(["--no-docker"], run=ScriptedRun(curl_codes=(1,)), spawn=failing_spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "cannot start /bin/crawlutron-service" in stderr, stderr
    assert "exec format error" in stderr, stderr


def test_native_start_uses_the_production_detached_spawn(monkeypatch, capsys):
    """No spawn= override: the real door detaches and silences the entrypoint process."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    seen: dict[str, object] = {}

    def fake_popen(argv: list[str], **kwargs: object) -> FakeProc:
        seen["argv"] = argv
        seen.update(kwargs)
        return FakeProc()

    monkeypatch.setattr("crawlutron.deployment.subprocess.Popen", fake_popen)
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    code = run_up(["--no-docker"], run=ScriptedRun(curl_codes=(1, 0)))
    assert code == EXIT_SUCCESS
    assert seen["argv"] == ["/bin/crawlutron-service", "--host", "127.0.0.1", "--port", "8765"]
    assert seen["start_new_session"] is True
    assert seen["stdout"] is subprocess.DEVNULL and seen["stderr"] is subprocess.DEVNULL


def test_a_native_child_that_dies_after_answering_health_fails_the_start(monkeypatch, capsys):
    """Mutant killed: reporting 'up and healthy' for a process that already exited."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun(curl_codes=(1, 0))
    spawn = ScriptedSpawn(polls=(None, 1))
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    code = run_up(["--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "exited after answering /health" in stderr, stderr


@pytest.mark.parametrize("base_url", ["http://::1:8765", "http://user:secret@127.0.0.1:bad"])
def test_malformed_base_url_is_a_usage_refusal_naming_a_usable_url(monkeypatch, capsys, base_url):
    """Mutant killed: letting a ValueError/typed start error escape as a crash or code 3."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--no-docker", "--base-url", base_url], run=ScriptedRun(), spawn=ScriptedSpawn())
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "malformed base URL" in stderr and "http://127.0.0.1:8765" in stderr, stderr
    assert "secret" not in stderr, "the refusal must never echo a credential"


def test_a_scheme_less_base_url_never_echoes_userinfo(monkeypatch, capsys):
    """A leading '//' authority is stripped too, not only a scheme-bearing URL."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    argv = ["--no-docker", "--base-url", "//user:secret@host:abc"]
    code = run_up(argv, run=ScriptedRun(), spawn=ScriptedSpawn())
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "secret" not in stderr, stderr
    assert "//host:abc" in stderr, stderr


def test_a_missing_curl_binary_is_a_typed_transport_refusal(monkeypatch, capsys):
    """Mutant killed: an uncaught FileNotFoundError when curl is absent."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", "curl")

    code = run_up(["--no-docker"], run=run, spawn=ScriptedSpawn())
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "curl is not on PATH" in capsys.readouterr().err


def test_pull_with_no_docker_refuses(monkeypatch, capsys):
    """--pull is a docker operation, refused rather than silently ignored."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--no-docker", "--pull"], run=ScriptedRun(), spawn=ScriptedSpawn())
    assert code == EXIT_USAGE
    assert "--pull is a docker operation" in capsys.readouterr().err


def test_a_port_less_base_url_probes_the_port_it_publishes(monkeypatch, capsys):
    """Mutant killed: publishing 8765 while probing the URL's implicit port 80."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun(curl_codes=(1, 0))
    spawn = ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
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
    run = ScriptedRun(curl_codes=(1, 0))
    spawn = ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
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
    run = ScriptedRun(curl_codes=(1, 0))
    spawn = ScriptedSpawn()
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    code = run_up(["--no-docker", "--base-url", base_url], run=run, spawn=spawn)
    assert code == EXIT_SUCCESS
    curls = [call for call in run.calls if call[0] == "curl"]
    assert curls[0][-1] == expected_probe, curls[0]
    assert spawn.argvs[0][2] == expected_host
    assert "secret" not in " ".join(" ".join(call) for call in run.calls)


@pytest.mark.parametrize(
    ("base_url", "host", "warns"),
    [
        ("http://0.0.0.0:9001", "0.0.0.0", True),
        ("http://127.0.0.2:9001", "127.0.0.2", False),
    ],
)
def test_a_non_loopback_native_bind_warns(monkeypatch, capsys, base_url, host, warns):
    """The loopback posture is the default; a wider bind is named on stderr."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    spawn = ScriptedSpawn()
    code = run_up(
        ["--no-docker", "--base-url", base_url, "--no-wait-for-health"],
        run=ScriptedRun(curl_codes=(1,)),
        spawn=spawn,
    )
    assert code == EXIT_SUCCESS
    assert spawn.argvs[0][2] == host
    stderr = capsys.readouterr().err
    if warns:
        assert "non-loopback" in stderr and host in stderr, stderr
    else:
        assert stderr == "", f"127.0.0.0/8 is loopback: {stderr}"


def test_a_failed_health_wait_terminates_the_native_child(monkeypatch, capsys):
    """An unconfirmed start must not leave the detached child holding the port."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    spawn = ScriptedSpawn()
    code = run_up(
        ["--no-docker", "--health-timeout", "0.01"], run=ScriptedRun(curl_codes=(1, 1)), spawn=spawn
    )
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert spawn.procs[0].terminated == 1, "a child that never answered /health must be terminated"
    assert "did not become healthy" in capsys.readouterr().err


def test_a_confirmed_start_leaves_the_native_child_running(monkeypatch, capsys):
    """Control: the healthy detached service is the product, so it is never terminated."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    spawn = ScriptedSpawn()
    code = run_up(["--no-docker"], run=ScriptedRun(curl_codes=(1, 0)), spawn=spawn)
    assert code == EXIT_SUCCESS
    assert spawn.procs[0].terminated == 0
    assert "service up and healthy" in capsys.readouterr().out


def test_a_native_child_that_exits_before_health_confirm_is_terminated(monkeypatch, capsys):
    """The exited child is still cleaned up, and its exit code is reported."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    monkeypatch.setattr("crawlutron.deployment.time.sleep", lambda *_args, **_kwargs: None)
    spawn = ScriptedSpawn(polls=(None, 7))
    run = ScriptedRun(curl_codes=(1, 1))
    code = run_up(["--no-docker", "--health-timeout", "0.01"], run=run, spawn=spawn)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert spawn.procs[0].terminated == 1
