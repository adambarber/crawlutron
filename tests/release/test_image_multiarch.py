"""Multi-platform release contract: every platform is smoked, one index is published."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

from scripts.browser_render_smoke import MARKER as _RENDER_MARKER
from scripts.release import image_smoke
from tests._walk_primitives import read_file_text
from tests.release._fake_run import FakeRun
from tests.release._recorded_runner import RecordedRunner
from tests.release._script_loader import load_script

PLATFORMS = ("linux/amd64", "linux/arm64")
_VERSION = "0.5.2"


class _Docker(RecordedRunner):
    """A docker CLI double: records commands, answers index reads, fails named verbs."""

    def __init__(
        self,
        served: tuple[str, ...] = PLATFORMS,
        fail: tuple[str, ...] = (),
        silent_render: bool = False,
    ) -> None:
        super().__init__()
        self.served = served
        self.fail = fail
        self.silent_render = silent_render
        self.version = _VERSION

    def answer(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[:3] == ["docker", "buildx", "imagetools"]:
            return self._index(command)
        if command[1] in self.fail:
            return subprocess.CompletedProcess(command, 1, "", f"{command[1]} refused by registry")
        if command[1] == "exec":
            # Two probes run through exec: the baked-version read and the render.
            # Each answers with the marker only its own working path can produce.
            if image_smoke._RENDER_PROBE_PATH in command:
                stdout = "" if self.silent_render else _RENDER_MARKER
                return subprocess.CompletedProcess(command, 0, stdout, "")
            return subprocess.CompletedProcess(command, 0, self.version, "")
        return subprocess.CompletedProcess(command, 0, "", "")

    def _index(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        """Answer raw manifest reads and digest reads.

        Index refs return the platform list. Per-platform refs (local or pushed
        source) return a single-platform manifest whose config+layer digest chain
        is deterministic per architecture, so local-vs-served identity passes
        unless a test overrides this double.
        """
        if "--raw" not in command:
            return subprocess.CompletedProcess(command, 0, "sha256:" + "a" * 64, "")
        ref = command[-1]
        if ref.rsplit("-", 1)[-1] in ("amd64", "arm64"):
            return self._platform_manifest(command, ref)
        manifests = [
            {"platform": {"os": arch.split("/")[0], "architecture": arch.split("/")[1]}}
            for arch in self.served
        ]
        return subprocess.CompletedProcess(command, 0, json.dumps({"manifests": manifests}), "")

    def _platform_manifest(self, command: list[str], ref: str) -> subprocess.CompletedProcess[str]:
        arch = ref.rsplit("-", 1)[-1]
        manifest = {
            "schemaVersion": 2,
            "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
            "config": {
                "mediaType": "application/vnd.docker.container.image.v1+json",
                "digest": f"sha256:config-{arch}",
                "size": 100,
            },
            "layers": [
                {
                    "mediaType": "application/vnd.docker.image.rootfs.diff.tar.gzip",
                    "digest": f"sha256:layer-{arch}-0",
                    "size": 200,
                }
            ],
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(manifest), "")

    def matching(self, *needles: str) -> list[list[str]]:
        """Every recorded command whose joined text carries all the given tokens."""
        return [
            command for command in self.commands if all(needle in " ".join(command) for needle in needles)
        ]


def _wire_docker(monkeypatch: pytest.MonkeyPatch, image: ModuleType, docker: _Docker) -> None:
    """Point the image and smoke modules at one docker double with a stub env."""
    monkeypatch.setattr(image, "_validate_env", lambda: (_VERSION, "owner"))
    monkeypatch.setattr(image, "_assert_checkout_matches_tag", lambda *args, **kwargs: None)
    monkeypatch.setattr(image, "_docker_login", lambda *args, **kwargs: None)
    monkeypatch.setattr(image, "_run", docker)
    # image.py imports the smoke functions from the real module, so the double
    # must answer on that module's ``_run`` too or the smoke would run for real.
    monkeypatch.setattr(image_smoke, "_run", docker)


def _arrange(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    docker: _Docker,
    sbommed: list[tuple[str, str]] | None = None,
) -> tuple[ModuleType, list[str]]:
    """Wire the script to the docker double; return it with the exported-output sink."""
    image = load_script("image")
    recorded: list[str] = []
    _wire_docker(monkeypatch, image, docker)

    def _export(digests: dict[str, str], sbom: Path, references: tuple[str, ...]) -> None:
        recorded.append(f"{digests[references[0]]} {sbom.name}")

    monkeypatch.setattr(image, "_export_outputs", _export)
    if sbommed is not None:
        monkeypatch.setattr(image, "_generate_sbom", lambda ref, path: sbommed.append((ref, str(path))))
    else:
        monkeypatch.setattr(image, "_generate_sbom", lambda *args, **kwargs: None)
    return image, recorded


def _refusing_image(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, docker: _Docker):
    image, recorded = _arrange(monkeypatch, tmp_path, docker)
    with pytest.raises(SystemExit) as refusal:
        image.main()
    return refusal, recorded


def _publish_case(monkeypatch: pytest.MonkeyPatch, targets: tuple[str, ...]):
    image = load_script("image")
    docker = _Docker()
    monkeypatch.setattr(image, "_run", docker)
    local = {platform: image._local_image(_VERSION, platform) for platform in PLATFORMS}
    image._publish(targets, local)
    return image, docker, local


def test_the_declared_platform_inventory_is_pinned() -> None:
    """Both architectures are the declared inventory, so a dropped one reds here."""
    assert load_script("image").PLATFORMS == ("linux/amd64", "linux/arm64")


def test_docker_build_push_and_exec_pass_none_to_the_door_explicitly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Long docker operations opt out of the default deadline by naming timeout=None.

    Mutant killed: omitting timeout on a long docker call, which would inherit the short default.
    """
    docker = _Docker()
    image, _ = _arrange(monkeypatch, tmp_path, docker)

    assert image.main() == 0

    long_calls = [
        timeout
        for command, timeout in zip(docker.commands, docker.timeouts, strict=True)
        if command[1:3] in (["buildx", "build"], ["manifest", "push"]) or command[1] in ("push", "exec")
    ]
    assert long_calls and all(timeout is None for timeout in long_calls)


def test_every_declared_platform_is_built_and_smoked_against_the_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """One build per platform, one host curl per platform, in declared order."""
    docker = _Docker()
    image, _ = _arrange(monkeypatch, tmp_path, docker)

    assert image.main() == 0

    builds = [command for command in docker.commands if command[1:3] == ["buildx", "build"]]
    assert [command[command.index("--platform") + 1] for command in builds] == list(image.PLATFORMS)
    assert all("--load" in command for command in builds)
    assert not any("--provenance" in token for command in builds for token in command), (
        "buildx --load cannot carry provenance; the attest-image job attests the SBOM"
    )
    runs = [command for command in docker.commands if command[1] == "run"]
    assert [command[-1] for command in runs] == [
        image._local_image(_VERSION, platform) for platform in image.PLATFORMS
    ]
    curls = docker.matching("curl", "/health")
    assert len(curls) == len(image.PLATFORMS)


def test_the_smoke_stages_and_renders_in_every_built_platform(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the dropped-render mutant: each platform stages the probe and execs it."""
    docker = _Docker()
    image, _ = _arrange(monkeypatch, tmp_path, docker)

    assert image.main() == 0

    # Pinned to the two published platforms: a band read from image.PLATFORMS
    # would move with the mutant that removes a platform.
    assert len(docker.matching("docker", "cp", "browser_render_smoke.py")) == 2
    staged = docker.matching("docker", "cp", "browser_render_smoke.py")
    assert all(command[-1].endswith(":" + image_smoke._RENDER_PROBE_PATH) for command in staged)
    rendered = docker.matching("exec", "browser_render_smoke.py")
    assert len(rendered) == 2
    assert all(command[-1] == image_smoke._RENDER_PROBE_PATH for command in rendered)


def test_a_probe_that_exits_zero_without_the_marker_fails_the_smoke(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the exit-code-only mutant: rc 0 with no marker never passes as a render."""
    docker = _Docker(silent_render=True)
    refusal, _ = _refusing_image(monkeypatch, tmp_path, docker)

    assert refusal.value.code == 3
    assert "did not render a page" in capsys.readouterr().err
    assert docker.matching("push") == []


def test_nothing_is_pushed_when_a_platform_smoke_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A failing container run refuses the release before any registry write."""
    docker = _Docker(fail=("run",))
    refusal, recorded = _refusing_image(monkeypatch, tmp_path, docker)

    assert refusal.value.code == 3
    assert "Docker run failed" in capsys.readouterr().err
    assert docker.matching("push") == []
    assert docker.matching("manifest", "create") == []
    assert recorded == []


def test_nothing_is_pushed_when_the_render_exec_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the exec-failure-ignored double: a refused browser launch stops the release."""
    docker = _Docker(fail=("exec",))
    refusal, recorded = _refusing_image(monkeypatch, tmp_path, docker)

    assert refusal.value.code != 0
    assert docker.matching("push") == []
    assert recorded == []


def test_a_published_index_missing_arm64_reds_naming_the_arch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A registry serving amd64 only refuses the release, naming linux/arm64."""
    docker = _Docker(served=("linux/amd64",))
    refusal, recorded = _refusing_image(monkeypatch, tmp_path, docker)

    assert refusal.value.code == 4
    err = capsys.readouterr().err
    assert "linux/arm64" in err
    assert "missing" in err
    assert recorded == []


def test_a_published_index_listing_exactly_both_platforms_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The green path creates one index from both staged platforms and exports its digest."""
    docker = _Docker()
    image, recorded = _arrange(monkeypatch, tmp_path, docker)
    version_ref = image._image_tags(_VERSION, "owner")[0]

    assert image.main() == 0

    creates = docker.matching("manifest", "create")
    assert len(creates) == len(image._image_tags(_VERSION, "owner"))
    assert version_ref in creates[0]
    manifest = load_script("image_manifest")
    for platform in image.PLATFORMS:
        assert manifest._arch_reference(version_ref, platform) in creates[0]
    assert recorded == [f"sha256:{'a' * 64} {image.sbom_path('linux/amd64').name}"]


def test_each_index_assembles_sources_from_its_own_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two registries: every index lists source images from its own registry only.

    Every assembled source is pushed, and tagged from its own platform's local image,
    so a skipped push or a swapped pairing cannot hide behind a correct create.
    """
    targets = (
        "ghcr.io/owner/crawlutron:0.5.2",
        "docker.io/hub-user/crawlutron:0.5.2",
    )
    _, docker, local = _publish_case(monkeypatch, targets)

    creates = docker.matching("manifest", "create")
    assert len(creates) == len(targets)
    manifest = load_script("image_manifest")
    for command, target in zip(creates, targets, strict=True):
        sources = command[command.index("--amend") + 2 :]
        assert sources == [manifest._arch_reference(target, platform) for platform in PLATFORMS]
    pushed = [command[-1] for command in docker.matching("docker", "push") if command[1] == "push"]
    assert sorted(pushed) == sorted(
        source for target in targets for source in manifest._manifest_sources(target, PLATFORMS)
    )
    tagged = sorted(tuple(command[2:4]) for command in docker.commands if command[1] == "tag")
    assert tagged == sorted(
        (local[platform], manifest._arch_reference(target, platform))
        for target in targets
        for platform in PLATFORMS
    )


def test_two_tags_of_one_registry_do_not_share_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    """The :latest index names its own staging refs, never the version tag's."""
    targets = ("ghcr.io/owner/crawlutron:0.5.2", "ghcr.io/owner/crawlutron:latest")
    _, docker, _ = _publish_case(monkeypatch, targets)

    creates = docker.matching("manifest", "create")
    version_sources = creates[0][creates[0].index("--amend") + 2 :]
    latest_sources = creates[1][creates[1].index("--amend") + 2 :]
    assert set(version_sources).isdisjoint(latest_sources)


def test_every_registry_push_precedes_the_first_manifest_and_smoke(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Build-then-push ordering: no registry write before every platform smoked."""
    docker = _Docker()
    image, _ = _arrange(monkeypatch, tmp_path, docker)

    assert image.main() == 0

    first_create = min(
        index for index, command in enumerate(docker.commands) if command[1:3] == ["manifest", "create"]
    )
    assert all(
        index < first_create for index, command in enumerate(docker.commands) if command[1] in ("run", "push")
    )


def test_a_failed_platform_push_fails_without_publishing_a_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A partial push exits 4 and never creates or pushes an index."""
    docker = _Docker(fail=("push",))
    refusal, _ = _refusing_image(monkeypatch, tmp_path, docker)

    assert refusal.value.code == 4
    assert "Docker push failed" in capsys.readouterr().err
    assert docker.matching("manifest", "create") == []
    assert docker.matching("manifest", "push") == []


def test_the_attestation_digest_is_read_from_the_published_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The attest step signs the index digest of the version ref, not a platform image."""
    docker = _Docker()
    image, recorded = _arrange(monkeypatch, tmp_path, docker)

    assert image.main() == 0

    published = image._image_tags(_VERSION, "owner")
    version_ref = published[0]
    digests = [
        command
        for command in docker.commands
        if command[:3] == ["docker", "buildx", "imagetools"] and "--format" in command
    ]
    assert [command[-3] for command in digests] == list(published)
    assert version_ref in {command[-3] for command in digests}
    assert recorded[0].startswith("sha256:")


def test_a_sbom_is_generated_for_every_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Each platform image is scanned, one SBOM file per architecture."""
    docker = _Docker()
    sbommed: list[tuple[str, str]] = []
    image, _ = _arrange(monkeypatch, tmp_path, docker, sbommed)

    assert image.main() == 0

    assert len(sbommed) == len(image.PLATFORMS)
    assert {Path(path).name for _, path in sbommed} == {
        f"crawlutron-sbom-{platform.split('/')[1]}.cdx.json" for platform in image.PLATFORMS
    }


def test_image_exports_every_published_ref_and_subject_digest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Every published registry target is exported as an attestation subject, per ref."""
    monkeypatch.setenv("DOCKERHUB_USERNAME", "hub-user")
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    docker = _Docker()
    image = load_script("image")
    _wire_docker(monkeypatch, image, docker)
    monkeypatch.setattr(image, "_generate_sbom", lambda *args, **kwargs: None)
    digests: dict[str, str] = {}

    def digest(reference: str) -> str:
        value = f"sha256:{len(digests) + 1:064x}"
        digests[reference] = value
        return value

    monkeypatch.setattr(image, "_index_digest", digest)

    assert image.main() == 0

    outputs = dict(line.split("=", 1) for line in read_file_text(output).splitlines())
    published = image._image_tags(_VERSION, "owner")
    assert json.loads(outputs["refs"]) == list(published)
    subjects = json.loads(outputs["subjects"])
    expected = {(reference.rsplit(":", 1)[0], digests[reference]) for reference in published}
    assert {(subject["name"], subject["digest"]) for subject in subjects} == expected


class TestManifestSources:
    """_manifest_sources: an index sources its platforms from its own registry."""

    def test_every_source_shares_the_targets_registry(self) -> None:
        manifest = load_script("image_manifest")
        for target in ("ghcr.io/owner/crawlutron:0.5.2", "docker.io/hub-user/crawlutron:latest"):
            sources = manifest._manifest_sources(target, PLATFORMS)
            assert {source.split("/")[0] for source in sources} == {target.split("/")[0]}

    def test_two_targets_produce_two_disjoint_source_sets(self) -> None:
        manifest = load_script("image_manifest")
        ghcr = manifest._manifest_sources("ghcr.io/owner/crawlutron:0.5.2", PLATFORMS)
        hub = manifest._manifest_sources("docker.io/hub-user/crawlutron:0.5.2", PLATFORMS)
        assert set(ghcr).isdisjoint(hub)


class TestManifestPlatforms:
    """_manifest_platforms and _platform_gap: read the served index, name every gap."""

    def test_attestation_entries_are_not_platforms(self) -> None:
        """An unknown/unknown attestation manifest must never count as a platform."""
        manifest = load_script("image_manifest")
        document = {
            "manifests": [
                {"platform": {"os": "linux", "architecture": "amd64"}},
                {"platform": {"os": "unknown", "architecture": "unknown"}},
            ]
        }
        assert manifest._manifest_platforms(document) == frozenset({"linux/amd64"})

    def test_gap_names_missing_and_extra_architectures(self) -> None:
        """Both directions red: a dropped arch and an undeclared arch."""
        manifest = load_script("image_manifest")
        assert "linux/arm64" in manifest._platform_gap(frozenset({"linux/amd64"}), PLATFORMS)
        assert "windows/amd64" in manifest._platform_gap(
            frozenset({"linux/amd64", "linux/arm64", "windows/amd64"}), PLATFORMS
        )
        assert manifest._platform_gap(frozenset(PLATFORMS), PLATFORMS) == ""

    def test_arch_reference_suffix_keeps_one_repository(self) -> None:
        """Staging refs stay inside the tag's repository so an index can assemble them."""
        manifest = load_script("image_manifest")
        assert (
            manifest._arch_reference("ghcr.io/owner/crawlutron:0.5.2", "linux/arm64")
            == "ghcr.io/owner/crawlutron:0.5.2-arm64"
        )


def test_sbom_generation_uses_the_shared_door_with_an_explicit_long_call_exemption(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """syft runs through _run with timeout=None instead of a second unbounded subprocess door.

    Mutant killed: syft reverting to bare subprocess.run or inheriting the default deadline.
    """
    image = load_script("image")
    monkeypatch.setattr(image.shutil, "which", lambda name: "/usr/bin/syft" if name == "syft" else None)
    fake = FakeRun()
    monkeypatch.setattr(image, "_run", fake)
    path = tmp_path / "sbom.json"

    image._generate_sbom("img", path)

    assert fake.commands == [["/usr/bin/syft", "img", "-o", f"cyclonedx-json={path}"]]
    assert fake.timeouts == [None]
