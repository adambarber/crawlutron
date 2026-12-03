"""Tests for scripts/release/image.py."""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files
from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner

SCRIPT = REPO_ROOT / "scripts" / "release" / "image.py"
_run_script = _make_script_runner("image.py")


class TestImage:
    """Tests for the image.py entrypoint."""

    def test_noop_when_native_version_empty(self) -> None:
        """Empty NATIVE_VERSION -> no-op, exit 0."""
        result = _run_script({"NATIVE_VERSION": "", "GITHUB_REPOSITORY_OWNER": "test-owner"})
        assert result.returncode == 0
        assert "root not released; image entrypoint no-op" in result.stdout

    def test_missing_repository_owner_is_error(self) -> None:
        """Missing GITHUB_REPOSITORY_OWNER -> exit 2."""
        result = _run_script({"NATIVE_VERSION": "0.5.2"}, unset=("GITHUB_REPOSITORY_OWNER",))
        assert result.returncode == 2
        assert "GITHUB_REPOSITORY_OWNER environment variable is required" in result.stderr

    def test_missing_github_actor_token_is_error(self) -> None:
        """Missing GITHUB_ACTOR or GITHUB_TOKEN -> exit 2."""
        result = _run_script(
            {
                "NATIVE_VERSION": "0.5.2",
                "GITHUB_REPOSITORY_OWNER": "test-owner",
            },
            unset=("GITHUB_ACTOR", "GITHUB_TOKEN"),
        )
        assert result.returncode == 2
        assert "GITHUB_ACTOR environment variable is required" in result.stderr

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

        image = load_script("image")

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

    def _login_module(
        self,
        monkeypatch: pytest.MonkeyPatch,
        token: str,
        actor: str,
    ):
        image = load_script("image")
        run = FakeRun()
        monkeypatch.setattr(image, "_run", run)
        env_values = {"GITHUB_ACTOR": actor, "GITHUB_TOKEN": token}
        monkeypatch.setattr(image, "_require_env", lambda var: env_values.get(var, ""))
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
        """The token is fed to stdin exactly once and argv does not carry it."""
        image, run = self._login_module(monkeypatch, "ghp_supersecret123", "the-actor")
        image._docker_login("owner")
        assert run.inputs == ["ghp_supersecret123"]
        assert len(run.inputs) == 1

    def test_empty_token_fed_via_stdin_argv_clean(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Empty token still uses --password-stdin; argv carries nothing secret."""
        image, run = self._login_module(monkeypatch, "", "the-actor")
        image._docker_login("owner")
        assert run.inputs == [""]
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
        assert run.inputs == [" \t\n"]

    def test_special_character_token_stdin_only(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Shell metacharacters and spaces in the token stay on stdin, off argv."""
        image, run = self._login_module(monkeypatch, 'a b"c$`( )', "the-actor")
        image._docker_login("owner")
        assert run.inputs == ['a b"c$`( )']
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

    def test_login_covers_every_registry_in_the_list(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Adding a registry to _registries logs in to it with no login-code edit."""
        image, run = self._login_module(monkeypatch, "tok", "the-actor")
        shipped = image._registries
        second = ("registry.example", "team", "GITHUB_ACTOR", "GITHUB_TOKEN")
        monkeypatch.setattr(image, "_registries", lambda owner: (*shipped(owner), second))
        image._docker_login("owner")
        assert [command[2] for command in run.commands] == ["ghcr.io", "registry.example"]
        assert run.inputs == ["tok", "tok"]
        assert "tok" not in " ".join(run.commands[1])

    def test_only_one_docker_login_spawn_site(self) -> None:
        """scripts/release/ spawns docker login in exactly one place: image.py."""
        release_dir = REPO_ROOT / "scripts" / "release"
        files = discovered_files(release_dir, "*.py", include_content=True)
        login_files: list[Path] = [
            path for path, text in files.items() if '"docker"' in text and '"login"' in text
        ]
        assert len(login_files) == 1, (
            f"expected exactly one file spawning docker login, found: {[f.name for f in login_files]}"
        )
        assert login_files[0].name == "image.py"
        text = files[login_files[0]]
        assert "--password-stdin" in text
        # The docker login call itself never carries -p paired with a token:
        # scope the check to the _docker_login function body.
        start = text.index("def _docker_login(")
        end = text.index("def _build_image", start)
        body = text[start:end]
        assert '"-p"' not in body and "'-p'" not in body


def _live_version() -> str:
    """The released root version, derived from the manifest, never hand-maintained."""
    return json.loads(read_file_text(REPO_ROOT / ".release-please-manifest.json"))["."]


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


class _Done:
    returncode = 0


def test_main_builds_and_smokes_every_declared_platform(tmp_path, monkeypatch) -> None:
    """main() builds and smokes one local tag per platform, then publishes every tag."""
    image = load_script("image")
    monkeypatch.setenv("NATIVE_VERSION", "0.5.2")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "owner")
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github_output"))

    built: list[tuple[str, str]] = []
    smoked: list[str] = []
    sbommed: list[tuple[str, str]] = []
    published: list[tuple[str, ...]] = []

    tags = image._image_tags("0.5.2", "owner")

    monkeypatch.setattr(image, "_docker_login", lambda *_: None)
    monkeypatch.setattr(image, "_build_image", lambda ref, platform: built.append((ref, platform)))
    monkeypatch.setattr(image, "_smoke_image", lambda name, ref, version: smoked.append(ref))
    monkeypatch.setattr(image, "_generate_sbom", lambda ref, path: sbommed.append((ref, str(path))))

    def _publish(images: tuple[str, ...], local: dict[str, str]) -> str:
        published.append(images)
        return "sha256:x"

    monkeypatch.setattr(image, "_publish", _publish)
    monkeypatch.setattr(image, "_export_outputs", lambda *_: None)
    monkeypatch.setattr(image, "_run", lambda *args, **kwargs: _Done())

    assert image.main() == 0
    assert built == [(image._local_image("0.5.2", platform), platform) for platform in image.PLATFORMS]
    assert smoked == [image._local_image("0.5.2", platform) for platform in image.PLATFORMS]
    assert sbommed == [
        (image._local_image("0.5.2", platform), str(image._sbom_path(platform)))
        for platform in image.PLATFORMS
    ]
    assert published == [tags]


def _quickstart_section(readme: str) -> str:
    """The quickstart section, from its heading to the next top-level heading."""
    lines = readme.splitlines()
    start = None
    for index, raw in enumerate(lines):
        if raw.strip() == "## Quickstart — first crawl in 30 seconds":
            start = index
            break
    if start is None:
        return ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## "):
            end = index
            break
    return "\n".join(lines[start:end])


def _live_health_route() -> str:
    """The liveness probe path, derived from the live health router — never a literal denylist."""
    from fastapi.routing import APIRoute

    from crawlutron_rest.discovery.health import create_health_router

    router, _ = create_health_router()
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        if getattr(route.endpoint, "__name__", "") == "health":
            return route.path
    raise AssertionError("health endpoint not found on the live router")


def _quickstart_offenders(readme: str) -> list[str]:
    """Offenders found in the quickstart section of the given readme text."""
    section = _quickstart_section(readme)
    offenders: list[str] = []
    if not section:
        return ["README.md: quickstart section is missing"]
    tags = load_script("image")._image_tags(_live_version(), "adambarber")
    latest = tags[1] if len(tags) > 1 else tags[0]
    if latest not in section:
        offenders.append(f"README.md: quickstart does not use the published {latest} ref from _image_tags()")

    health_path = _live_health_route()
    lines = section.splitlines()
    curl_lines = [raw for raw in lines if raw.lstrip().startswith("curl")]
    probes = [
        raw
        for raw in curl_lines
        if health_path in raw and "-X POST" not in raw and "-d " not in raw and "--data" not in raw
    ]
    posts = [raw for raw in curl_lines if "-X POST" in raw or "/v1/crawl" in raw]

    if not probes:
        offenders.append(
            f"README.md: quickstart has no GET probe curl to {health_path} before the crawl POST"
        )
    elif len(probes) > 1:
        offenders.append(
            f"README.md: quickstart has {len(probes)} probe curls to {health_path}; exactly one is required"
        )
    for raw in probes:
        if "-d " in raw or "--data" in raw:
            offenders.append(
                f"README.md: probe curl to {health_path} carries a JSON body; the probe must have no body"
            )
            break
    if not posts:
        offenders.append("README.md: quickstart has no crawl POST curl")
    elif probes and posts:
        probe_index = lines.index(probes[0])
        post_index = lines.index(posts[0])
        if probe_index > post_index:
            offenders.append(
                f"README.md: probe curl to {health_path} is ordered after"
                " the crawl POST; probe must come first"
            )

    if "docker compose up" in section:
        offenders.append("README.md: quickstart still requires docker compose up")
    if "fresh clone" in section.lower():
        offenders.append("README.md: quickstart still requires a fresh clone")
    if "amd64" not in section.lower():
        offenders.append("README.md: quickstart does not document the amd64-only image")
    if "baked in" not in section:
        offenders.append("README.md: quickstart does not document the baked-in browser runtime")
    return offenders


def test_readme_quickstart_uses_published_image_and_health_smoke() -> None:
    """The quickstart pulls :latest from _image_tags() and probes /health first."""
    assert not (failures := _quickstart_offenders(read_file_text(REPO_ROOT / "README.md"))), "; ".join(
        failures
    )


def test_readme_quickstart_does_not_require_fresh_clone_or_compose_up() -> None:
    failures = [
        hit
        for hit in _quickstart_offenders(read_file_text(REPO_ROOT / "README.md"))
        if "docker compose up" in hit or "fresh clone" in hit
    ]
    assert not failures, "; ".join(failures)


def test_readme_documents_amd64_only_and_browser_posture() -> None:
    failures = [
        hit
        for hit in _quickstart_offenders(read_file_text(REPO_ROOT / "README.md"))
        if "amd64" in hit or "baked in" in hit
    ]
    assert not failures, "; ".join(failures)


def test_readme_quickstart_rejects_duplicate_probe_curl() -> None:
    """Two GET probe curls to the health path produce the duplicate-probe offender."""
    health_path = _live_health_route()
    tags = load_script("image")._image_tags(_live_version(), "adambarber")
    latest = tags[1] if len(tags) > 1 else tags[0]
    section = "\n".join(
        [
            "## Quickstart — first crawl in 30 seconds",
            "",
            f"docker pull {latest}",
            f"curl {health_path}",
            f"curl {health_path}",
            "curl -X POST http://localhost:8000/v1/crawl -d '{}'",
            "",
            "amd64-only image, baked in browser runtime",
            "## Next section",
        ]
    )
    failures = _quickstart_offenders(section)
    assert any("probe curls to" in hit and "exactly one is required" in hit for hit in failures), (
        f"expected the duplicate-probe offender, got: {failures}"
    )
