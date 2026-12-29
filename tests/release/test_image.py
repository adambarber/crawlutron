"""Tests for scripts/release/image.py."""

from __future__ import annotations

import ast
import os
import subprocess
from pathlib import Path

import pytest

from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files
from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner

SCRIPT = REPO_ROOT / "scripts" / "release" / "image.py"
_run_script = _make_script_runner("image.py")


def _refusing_docker_path(tmp_path: Path) -> str:
    """A PATH whose docker refuses immediately, so no test reaches a real daemon."""
    stub = tmp_path / "docker"
    stub.write_text("#!/bin/sh\nexit 1\n")
    stub.chmod(0o755)
    return f"{tmp_path}{os.pathsep}{os.environ['PATH']}"


class TestImage:
    """Tests for the image.py entrypoint."""

    def test_noop_when_native_version_empty(self) -> None:
        """Empty NATIVE_VERSION -> no-op, exit 0."""
        result = _run_script({"NATIVE_VERSION": "", "GITHUB_REPOSITORY_OWNER": "test-owner"})
        assert result.returncode == 0
        assert "root not released; image entrypoint no-op" in result.stdout

    def test_missing_repository_owner_is_error(self) -> None:
        """Missing GITHUB_REPOSITORY_OWNER -> exit 2."""
        result = _run_script({"NATIVE_VERSION": "0.5.2"})
        assert result.returncode == 2
        assert "GITHUB_REPOSITORY_OWNER environment variable is required" in result.stderr

    def test_missing_github_actor_token_is_error(self) -> None:
        """Missing GITHUB_ACTOR or GITHUB_TOKEN -> exit 2."""
        result = _run_script(
            {
                "NATIVE_VERSION": "0.5.2",
                "GITHUB_REPOSITORY_OWNER": "test-owner",
                "DOCKERHUB_USERNAME": "hub-user",
                "DOCKERHUB_TOKEN": "hub-token",
            }
        )
        assert result.returncode == 2
        assert "GITHUB_ACTOR environment variable is required" in result.stderr

    def test_missing_docker_hub_credentials_is_error(self) -> None:
        """A release that cannot authenticate to Docker Hub exits 2, never half-publishes."""
        result = _run_script(
            {
                "NATIVE_VERSION": "0.5.2",
                "GITHUB_REPOSITORY_OWNER": "test-owner",
                "GITHUB_ACTOR": "the-actor",
                "GITHUB_TOKEN": "gh-token",
            },
        )
        assert result.returncode == 2
        assert "DOCKERHUB_USERNAME environment variable is required" in result.stderr

    def test_ambient_pull_request_event_does_not_reach_the_script(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """A host runner's GITHUB_EVENT_NAME cannot skip the login this test needs."""
        monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
        result = _run_script(
            {
                "NATIVE_VERSION": "0.5.2",
                "GITHUB_REPOSITORY_OWNER": "test-owner",
                "DOCKERHUB_USERNAME": "hub-user",
                "DOCKERHUB_TOKEN": "hub-token",
                "PATH": _refusing_docker_path(tmp_path),
            }
        )
        assert result.returncode == 2
        assert "GITHUB_ACTOR environment variable is required" in result.stderr

    def test_pull_request_event_passed_explicitly_needs_no_actor_or_token(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """An explicit PR event logs in nowhere and never demands an actor or token."""
        image = load_script("image")
        monkeypatch.setenv("NATIVE_VERSION", "0.5.2")
        monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "test-owner")
        monkeypatch.setenv("DOCKERHUB_USERNAME", "hub-user")
        monkeypatch.setenv("DOCKERHUB_TOKEN", "hub-token")
        monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
        monkeypatch.delenv("GITHUB_ACTOR", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.setattr(image, "_assert_checkout_matches_tag", lambda *_: None)
        monkeypatch.setattr(image, "_run", FakeRun(returncode=1, stderr="refused by test double"))

        with pytest.raises(SystemExit) as refusal:
            image.main()

        assert refusal.value.code == 3
        captured = capsys.readouterr()
        assert "pull_request event: no registry login" in captured.out
        assert "GITHUB_ACTOR environment variable is required" not in captured.err
        assert "Docker build failed" in captured.err

    def test_version_with_plus_sign_uses_dash_in_image_tag(self) -> None:
        """A local-version plus becomes a dash in the OCI tag."""
        from tests.release._script_loader import load_script

        image = load_script("image")
        assert image._image_tag("0.5.2+DEV", "owner") == ("ghcr.io/owner/crawlutron:0.5.2-dev")

    def test_check_baked_proxy_probe_compiles_and_has_port_assignment(self) -> None:
        """
        The probe string passed to _exec_python_probe in _check_baked_proxy must be valid
        Python that assigns the port and connects to the listener.
        This catches the comment-swallows-next-statement bug.
        """
        from tests.release._script_loader import load_script

        image = load_script("image_smoke")

        # Extract the probe by importing the module and getting the function's source
        import inspect

        probe_source = inspect.getsource(image._check_baked_proxy)

        # The probe is a string assigned to a variable named 'probe'
        # Find the probe string in the source
        probe_tree = ast.parse(probe_source)
        probe_str = None
        for node in ast.walk(probe_tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "probe":
                        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                            probe_str = node.value.value
                            break

        assert probe_str is not None, "_check_baked_proxy must assign a string to 'probe'"

        # Verify the probe compiles
        compile(probe_str, "<probe>", "exec")

        # Verify the probe has the port assignment and socket connection
        # (not swallowed by a comment)
        assert "port = int(url.split(':')[-1])" in probe_str, "Probe must assign port from URL"
        assert "socket.create_connection" in probe_str, "Probe must connect to the listener"
        # No external example.com dependency
        forbidden = "example.com"
        assert forbidden not in probe_str, "Probe must not depend on external DNS"


class TestDockerLoginTokenStdin:
    """docker login takes the GitHub token on stdin only — never on argv."""

    def test_login_only_authenticates_and_stops(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Kills the validate-then-login mutant: a login step has no version to check."""
        image, run = self._login_module(monkeypatch, "gh-token", "the-actor")
        monkeypatch.delenv("NATIVE_VERSION", raising=False)
        monkeypatch.setattr(image.sys, "argv", ["image", "--login-only"])

        assert image.main() == 0
        assert run.commands, "a login step must spawn at least one login"
        assert all(argv[0] == "docker" and argv[1] == "login" for argv in run.commands)
        assert capsys.readouterr().out == ""

    def _login_module(
        self,
        monkeypatch: pytest.MonkeyPatch,
        token: str,
        actor: str,
        hub_token: str | None = None,
        hub_user: str = "hub-user",
    ):
        image = load_script("image")
        run = FakeRun()
        monkeypatch.setattr(image, "_run", run)
        if hub_token is None:
            hub_token = "hub-credential"
        env_values = {
            "GITHUB_ACTOR": actor,
            "GITHUB_TOKEN": token,
            "DOCKERHUB_USERNAME": hub_user,
            "DOCKERHUB_TOKEN": hub_token,
        }
        monkeypatch.setattr(image, "_require_env", lambda var: env_values.get(var, ""))
        monkeypatch.setenv("DOCKERHUB_USERNAME", hub_user)
        monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
        return image, run

    def test_login_argv_has_no_token_and_no_p_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """argv is exactly docker login --password-stdin -u <actor>; token absent."""
        image, run = self._login_module(monkeypatch, "ghp_supersecret123", "the-actor")
        image._docker_login("owner")
        argv = run.commands[0]
        assert argv == ["docker", "login", "ghcr.io", "--password-stdin", "-u", "the-actor"]
        assert "-p" not in argv
        assert "ghp_supersecret123" not in " ".join(argv)

    def test_login_stdin_carries_token_exactly_once(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The GitHub token is fed to stdin exactly once and argv does not carry it."""
        image, run = self._login_module(monkeypatch, "ghp_supersecret123", "the-actor")
        image._docker_login("owner")
        assert run.inputs.count("ghp_supersecret123") == 1
        assert len(run.inputs) == len(image._registries("owner"))

    def test_empty_token_fed_via_stdin_argv_clean(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Empty token still uses --password-stdin; argv carries nothing secret."""
        image, run = self._login_module(monkeypatch, "", "the-actor")
        image._docker_login("owner")
        assert run.inputs[0] == ""
        assert run.commands[0] == [
            "docker",
            "login",
            "ghcr.io",
            "--password-stdin",
            "-u",
            "the-actor",
        ]

    def test_whitespace_token_fed_exactly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Whitespace-only token is passed through stdin byte-for-byte."""
        image, run = self._login_module(monkeypatch, " \t\n", "the-actor")
        image._docker_login("owner")
        assert run.inputs[0] == " \t\n"

    def test_special_character_token_stdin_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Shell metacharacters and spaces in the token stay on stdin, off argv."""
        image, run = self._login_module(monkeypatch, 'a b"c$`( )', "the-actor")
        image._docker_login("owner")
        assert run.inputs[0] == 'a b"c$`( )'
        assert "-p" not in run.commands[0]
        assert 'a b"c$`( )' not in " ".join(run.commands[0])

    def test_token_never_surfaces_in_sinks(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Token is absent from argv, stdout, stderr, and env of the spawn."""
        image, run = self._login_module(monkeypatch, "ghp_supersecret123", "the-actor")
        token = "ghp_supersecret123"
        image._docker_login("owner")
        argv_flat = " ".join(run.commands[0])
        assert token not in argv_flat
        assert token not in run.result.stdout
        assert token not in run.result.stderr
        for env in run.environments:
            assert env is None or token not in str(env.values())

    def test_failed_login_error_does_not_leak_token(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A failed login prints docker's stderr only; the token stays off the error."""
        image, run = self._login_module(monkeypatch, "ghp_secret", "the-actor")
        run.result = subprocess.CompletedProcess([], 1, "", "denied by daemon")
        with pytest.raises(SystemExit) as refusal:
            image._docker_login("owner")
        assert refusal.value.code == 3
        err = capsys.readouterr().err
        assert "ghp_secret" not in err
        assert "denied by daemon" in err

    def test_login_covers_both_registries_with_tokens_on_stdin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Both registries log in; each token arrives on stdin and neither is on argv."""
        image, run = self._login_module(monkeypatch, "gh-token", "the-actor", "hub-token", "hub-user")
        image._docker_login("owner")
        assert [command[2] for command in run.commands] == ["ghcr.io", "docker.io"]
        assert run.commands[1] == [
            "docker",
            "login",
            "docker.io",
            "--password-stdin",
            "-u",
            "hub-user",
        ]
        assert run.inputs == ["gh-token", "hub-token"]
        assert "hub-token" not in " ".join(run.commands[1])

    def test_login_is_skipped_on_a_pull_request_event(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A pull request gets no secrets, so it logs in nowhere and prints why."""
        image, run = self._login_module(monkeypatch, "gh-token", "the-actor")
        monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
        image._docker_login("owner")
        assert run.commands == []
        assert "pull_request" in capsys.readouterr().out

    def test_login_covers_every_registry_in_the_list(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Adding a registry to _registries logs in to it with no login-code edit."""
        image, run = self._login_module(monkeypatch, "tok", "the-actor")
        shipped = image._registries
        second = ("registry.example", "team", "GITHUB_ACTOR", "GITHUB_TOKEN")
        monkeypatch.setattr(image, "_registries", lambda owner: (second,))
        image._docker_login("owner")
        assert [command[2] for command in run.commands] == ["registry.example"]
        assert run.inputs == ["tok"]
        assert "tok" not in " ".join(run.commands[0])
        assert shipped("owner")[0][0] == "ghcr.io"

    def test_only_one_docker_login_spawn_site(self) -> None:
        """scripts/release/ spawns docker login in exactly one place: the shared door."""
        release_dir = REPO_ROOT / "scripts" / "release"
        files = discovered_files(release_dir, "*.py", include_content=True)
        login_files: list[Path] = [
            path for path, text in files.items() if '"docker"' in text and '"login"' in text
        ]
        assert len(login_files) == 1, (
            f"expected exactly one file spawning docker login, found: {[f.name for f in login_files]}"
        )
        assert login_files[0].name == "_common.py"
        text = files[login_files[0]]
        assert "--password-stdin" in text
        # The docker login call itself never carries -p paired with a token:
        # scope the check to the registry_login function body.
        start = text.index("def registry_login(")
        end = text.index("\n\n\ndef ", start)
        body = text[start:end]
        assert '"-p"' not in body and "'-p'" not in body


class TestImageTags:
    """_image_tags: stable X.Y.Z moves :latest; prerelease/local never do."""

    def test_stable_semver_returns_version_and_latest_refs(self) -> None:
        """0.5.2 -> version ref plus :latest."""
        image = load_script("image")
        assert image._image_tags("0.5.2", "owner") == (
            "ghcr.io/owner/crawlutron:0.5.2",
            "ghcr.io/owner/crawlutron:latest",
        )

    def test_prerelease_returns_version_ref_only(self) -> None:
        """0.5.2-rc1 -> version ref only; it must never move :latest."""
        image = load_script("image")
        assert image._image_tags("0.5.2-rc1", "owner") == ("ghcr.io/owner/crawlutron:0.5.2-rc1",)

    def test_local_version_returns_version_ref_only(self) -> None:
        """0.5.2+DEV -> version ref only; a local segment never moves :latest."""
        image = load_script("image")
        assert image._image_tags("0.5.2+DEV", "owner") == ("ghcr.io/owner/crawlutron:0.5.2-dev",)

    def test_docker_hub_is_a_second_published_registry(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """With Docker Hub credentials the same tags are published there too."""
        image = load_script("image")
        monkeypatch.setenv("DOCKERHUB_USERNAME", "adambarber135")
        assert image._image_tags("0.5.2", "owner") == (
            "ghcr.io/owner/crawlutron:0.5.2",
            "ghcr.io/owner/crawlutron:latest",
            "docker.io/adambarber135/crawlutron:0.5.2",
            "docker.io/adambarber135/crawlutron:latest",
        )

    def test_image_tag_delegates_to_first_returned_tag(self) -> None:
        """_image_tag stays the public door, yielding the first tag of _image_tags."""
        image = load_script("image")
        assert image._image_tag("0.5.2", "owner") == image._image_tags("0.5.2", "owner")[0]
        assert image._image_tag("0.5.2-rc1", "owner") == image._image_tags("0.5.2-rc1", "owner")[0]

    def test_every_registry_in_the_registry_list_is_tagged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """One derivation: whatever _registries lists is exactly what _image_tags tags."""
        image = load_script("image")
        third = ("registry.example", "team", "U", "T")
        monkeypatch.setattr(image, "_registries", lambda owner: (third,))
        assert image._image_tags("0.5.2", "owner") == (
            "registry.example/team/crawlutron:0.5.2",
            "registry.example/team/crawlutron:latest",
        )


class TestStableSemverPolicy:
    """_is_stable_semver: only a bare X.Y.Z may move :latest."""

    @pytest.mark.parametrize("version", ["0.5.2", "10.0.0", "1.2.3"])
    def test_stable_releases_are_latest_eligible(self, version: str) -> None:
        assert load_script("image")._is_stable_semver(version) is True

    @pytest.mark.parametrize(
        "version",
        ["0.5.2-rc1", "0.5.2-rc.1", "0.5.2+DEV", "0.5.2-alpha+build", "0.5", "not-a-version"],
    )
    def test_prerelease_local_and_non_semver_are_not_latest_eligible(self, version: str) -> None:
        assert load_script("image")._is_stable_semver(version) is False

    @pytest.mark.parametrize("version", ["0.5.2", "0.5.2-rc1", "0.5.2+DEV"])
    def test_a_latest_ref_exists_exactly_when_the_version_is_stable(self, version: str) -> None:
        """Both sides: stable publishes one :latest per registry, prerelease publishes none."""
        image = load_script("image")
        latest_refs = [tag for tag in image._image_tags(version, "owner") if tag.endswith(":latest")]
        assert len(latest_refs) == int(image._is_stable_semver(version))


class TestPushImage:
    """_push_image: a non-zero push or digest lookup exits 4, naming the failure on stderr."""

    def test_failed_push_exits_four_naming_the_failure(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """docker push returning non-zero -> SystemExit(4), stderr names the push failure."""
        image = load_script("image")
        run = FakeRun(returncode=1, stderr="denied by daemon: repository does not exist")
        monkeypatch.setattr(image, "_run", run)
        with pytest.raises(SystemExit) as refusal:
            image._push_image("ghcr.io/owner/crawlutron:0.5.2")
        assert refusal.value.code == 4
        err = capsys.readouterr().err
        assert "Docker push failed" in err
        assert "denied by daemon" in err
        assert run.commands[0] == ["docker", "push", "ghcr.io/owner/crawlutron:0.5.2"]

    def test_failed_digest_lookup_exits_four_naming_the_failure(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """digest lookup returning non-zero -> SystemExit(4), stderr names the lookup failure."""
        image = load_script("image")
        calls: list[list[str]] = []

        def runner(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            calls.append(list(command))
            return subprocess.CompletedProcess([], 1, "", "manifest unknown: not found")

        monkeypatch.setattr(image, "_run", runner)
        with pytest.raises(SystemExit) as refusal:
            image._index_digest("ghcr.io/owner/crawlutron:0.5.2")
        assert refusal.value.code == 4
        err = capsys.readouterr().err
        assert "Attestation digest lookup failed" in err
        assert "manifest unknown" in err
        assert calls[0][1:3] == ["buildx", "imagetools"]


class TestPublishManifest:
    """_publish_manifest: create/push failures exit 4, naming the ref and docker stderr."""

    def test_manifest_create_failure_exits_four_naming_failure(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        image = load_script("image")
        run = FakeRun(returncode=1, stderr="manifest unknown")
        monkeypatch.setattr(image, "_run", run)

        with pytest.raises(SystemExit) as refusal:
            image._publish_manifest(
                "ghcr.io/owner/crawlutron:0.5.2", ["ghcr.io/owner/crawlutron:0.5.2-amd64"]
            )

        assert refusal.value.code == 4
        err = capsys.readouterr().err
        assert "Manifest create failed for ghcr.io/owner/crawlutron:0.5.2" in err
        assert "manifest unknown" in err
        assert run.commands[0][:3] == ["docker", "manifest", "create"]


class TestManifestDocument:
    """_manifest_document: inspection failure exits 4, naming the subject and stderr."""

    def test_inspection_failure_exits_four_naming_subject(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        image = load_script("image")
        run = FakeRun(returncode=1, stderr="no such manifest")
        monkeypatch.setattr(image, "_run", run)

        with pytest.raises(SystemExit) as refusal:
            image._manifest_document("ghcr.io/owner/crawlutron:0.5.2-amd64", subject="Local image manifest")

        assert refusal.value.code == 4
        err = capsys.readouterr().err
        assert "Local image manifest inspection failed" in err
        assert "no such manifest" in err
        assert run.commands[0][1:3] == ["buildx", "imagetools"]


class _Done:
    returncode = 0


def test_main_builds_and_smokes_every_declared_platform(tmp_path, monkeypatch) -> None:
    """main() builds and smokes one local tag per platform, then publishes every tag."""
    image = load_script("image")
    monkeypatch.setenv("NATIVE_VERSION", "0.5.2")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "owner")
    monkeypatch.setenv("DOCKERHUB_USERNAME", "adambarber135")
    monkeypatch.setenv("DOCKERHUB_TOKEN", "hub-credential")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github_output"))

    built: list[tuple[str, str]] = []
    smoked: list[str] = []
    sbommed: list[tuple[str, str]] = []
    published: list[tuple[str, ...]] = []

    tags = image._image_tags("0.5.2", "owner")

    monkeypatch.setattr(image, "_assert_checkout_matches_tag", lambda *_: None)
    monkeypatch.setattr(image, "_docker_login", lambda *_: None)
    monkeypatch.setattr(image, "_build_image", lambda ref, platform: built.append((ref, platform)))
    monkeypatch.setattr(image, "_smoke_image", lambda name, ref, version: smoked.append(ref))
    monkeypatch.setattr(image, "_generate_sbom", lambda ref, path: sbommed.append((ref, str(path))))

    def record_publish(references: tuple[str, ...], _local: dict[str, str]) -> dict[str, str]:
        published.append(references)
        return dict.fromkeys(references, "sha256:x")

    monkeypatch.setattr(image, "_publish", record_publish)
    monkeypatch.setattr(image, "_export_outputs", lambda *args: None)
    monkeypatch.setattr(image, "_run", lambda *args, **kwargs: _Done())

    assert image.main() == 0
    assert built == [(image._local_image("0.5.2", platform), platform) for platform in image.PLATFORMS]
    assert smoked == [image._local_image("0.5.2", platform) for platform in image.PLATFORMS]
    assert sbommed == [
        (image._local_image("0.5.2", platform), str(image.sbom_path(platform)))
        for platform in image.PLATFORMS
    ]
    assert published == [tags]
