"""``crawlutron up`` in docker mode: binary, daemon, image, build, and pull rows.

Docker absence, daemon unreachability, and image absence are distinct typed
failures; only image absence may pull, and a missing curl is a typed refusal.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from crawlutron.deployment import (
    DockerBinaryMissing,
    DockerDaemonUnreachable,
    ImageMissing,
    NativePortBusy,
    run_up,
)
from crawlutron_cli.__main__ import EXIT_SERVER_OR_TRANSPORT, EXIT_SUCCESS, EXIT_USAGE
from tests.cli._up_harness import ScriptedRun, ScriptedSpawn


def test_daemon_unreachable_error_is_distinct_from_image_absent():
    """The docker failure modes are distinct types, not one message."""
    assert not issubclass(DockerDaemonUnreachable, ImageMissing)
    assert not issubclass(NativePortBusy, ImageMissing)
    assert not issubclass(DockerBinaryMissing, ImageMissing)


def test_a_hung_docker_subprocess_is_a_named_timeout(monkeypatch, capsys):
    """A docker call that never returns is a typed refusal naming command and budget."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")

    def hung(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, float(str(kwargs["timeout"])))

    monkeypatch.setattr("crawlutron.deployment.subprocess.run", hung)
    code = run_up(["--tag", "1.2.3", "--yes"])
    assert code == EXIT_SERVER_OR_TRANSPORT
    stderr = capsys.readouterr().err
    assert "docker info timed out after 600s" in stderr, stderr


def test_daemon_unreachable_never_pulls(capsys):
    """Mutant killed: treating any docker failure as image absence and pulling."""
    run = ScriptedRun({("docker", "info"): 1, ("docker", "image"): 1, ("docker", "pull"): 1})
    code = run_up(["--image", "img", "--tag", "1.2.3", "--yes"], run=run)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert not any(c[1] == "pull" for c in run.calls), "a dead daemon is not an image absence"
    stderr = capsys.readouterr().err
    assert "daemon unreachable" in stderr, stderr


def test_docker_missing_with_build_intent_is_a_typed_binary_error(monkeypatch, capsys):
    """--build means docker: a missing binary refuses; it never falls back to native."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: None)
    spawn = ScriptedSpawn()
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build"], run=ScriptedRun(), spawn=spawn)
    assert code == EXIT_USAGE
    assert spawn.argvs == [], "an explicit docker build never falls back to native"
    assert "docker is not on PATH" in capsys.readouterr().err


def test_build_flag_builds_the_local_image_without_pulling(monkeypatch, capsys, tmp_path):
    """--build runs docker build with the service Dockerfile; pull never runs."""
    (tmp_path / "apps" / "service").mkdir(parents=True)
    (tmp_path / "apps" / "service" / "Dockerfile").write_text("# context\n")
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun()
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
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build"], run=ScriptedRun(), cwd=tmp_path)
    assert code == EXIT_USAGE
    stderr = capsys.readouterr().err
    assert "apps/service/Dockerfile" in stderr, stderr


def test_build_failure_surfaces_the_builder_output(monkeypatch, capsys, tmp_path):
    """A failing docker build names its cause and exits as a transport error."""
    (tmp_path / "apps" / "service").mkdir(parents=True)
    (tmp_path / "apps" / "service" / "Dockerfile").write_text("# context\n")
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun({("docker", "build"): 1})
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build"], run=run, cwd=tmp_path)
    assert code == EXIT_SERVER_OR_TRANSPORT
    assert "docker build failed" in capsys.readouterr().err


def test_latest_tag_is_still_refused_in_docker_mode(monkeypatch, capsys):
    """The auto-deploy guard keeps its door in docker mode."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun()
    code = run_up(["--image", "img", "--tag", "latest"], run=run)
    assert code == EXIT_USAGE
    assert not any(c[0] == "docker" for c in run.calls)


def test_docker_mode_still_requires_a_tag(monkeypatch, capsys):
    """Docker mode without --tag refuses with usage."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--image", "img", "--yes"], run=ScriptedRun())
    assert code == EXIT_USAGE
    assert "--tag" in capsys.readouterr().err


def test_build_and_no_docker_together_refuse(monkeypatch, capsys):
    """--build is a docker operation: pairing it with --no-docker is a usage error."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun()
    spawn = ScriptedSpawn()
    code = run_up(["--build", "--no-docker"], run=run, spawn=spawn)
    assert code == EXIT_USAGE
    assert spawn.argvs == [] and not any(call[0] == "docker" for call in run.calls)
    assert "drop --no-docker" in capsys.readouterr().err


def test_build_and_pull_together_refuse(monkeypatch, capsys):
    """A build followed by a pull would discard the freshly built tag."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    code = run_up(["--image", "img", "--tag", "1.2.3", "--build", "--pull"], run=ScriptedRun())
    assert code == EXIT_USAGE
    assert "mutually exclusive" in capsys.readouterr().err


def test_image_inspect_failing_for_any_other_reason_never_pulls(monkeypatch, capsys):
    """Mutant killed: reading every inspect failure as absence and pulling on a dead daemon."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: f"/bin/{name}")
    run = ScriptedRun(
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
    run = ScriptedRun(
        exits={("docker", "image", "inspect"): 1},
        details={("docker", "image", "inspect"): "Error response from daemon: No such image: img:1.2.3"},
    )
    code = run_up(["--image", "img", "--tag", "1.2.3", "--pull", "--no-wait-for-health"], run=run)
    assert code == EXIT_SUCCESS
    assert any(c[1] == "pull" for c in run.calls), "a genuinely absent image is pullable"


def test_pull_without_a_docker_binary_refuses_instead_of_nativizing(monkeypatch, capsys):
    """--pull is docker intent: a missing binary refuses, it never starts natively."""
    monkeypatch.setattr("crawlutron.deployment.shutil.which", lambda name: None)
    spawn = ScriptedSpawn()
    code = run_up(["--tag", "1.2.3", "--pull"], run=ScriptedRun(), spawn=spawn)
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
