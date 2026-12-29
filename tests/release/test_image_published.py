"""Post-publish identity: served per-platform manifest must match the local built image.

The local smoke proves the loaded image runs; publish identity compares the manifest config+layer
digest chain (not tags, not config-only image ID). No registry pull, no post-push container run.
"""

from __future__ import annotations

import json
import subprocess
from types import ModuleType

import pytest

from scripts.browser_render_smoke import MARKER
from tests.release._image_doubles import PLATFORMS, VERSION, answer_exec, wire_image
from tests.release._recorded_runner import RecordedRunner
from tests.release._script_loader import load_script


def _platform_manifest(arch: str, *, config: str = "", layer: str = "") -> dict[str, object]:
    """A single-platform manifest with one config and one layer digest."""
    return {
        "schemaVersion": 2,
        "mediaType": "application/vnd.docker.distribution.manifest.v2+json",
        "config": {
            "mediaType": "application/vnd.docker.container.image.v1+json",
            "digest": config or f"sha256:config-{arch}",
            "size": 100,
        },
        "layers": [
            {
                "mediaType": "application/vnd.docker.image.rootfs.diff.tar.gzip",
                "digest": layer or f"sha256:layer-{arch}-0",
                "size": 200,
            }
        ],
    }


def _index_manifest(platforms: tuple[str, ...] = PLATFORMS) -> dict[str, object]:
    return {
        "manifests": [
            {"platform": {"os": p.split("/")[0], "architecture": p.split("/")[1]}} for p in platforms
        ]
    }


class _Docker(RecordedRunner):
    """Docker double that serves configurable local/served per-platform manifests."""

    def __init__(
        self,
        *,
        local: dict[str, dict[str, object]] | None = None,
        served: dict[str, dict[str, object]] | None = None,
        index: tuple[str, ...] = PLATFORMS,
    ) -> None:
        super().__init__()
        self.local = local or {}
        self.served = served or {}
        self.index = index

    def answer(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[1] == "exec":
            return answer_exec(command, version=VERSION, render_stdout=MARKER)
        if command[:3] == ["docker", "buildx", "imagetools"]:
            return self._imagetools(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    def _imagetools(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        if "--raw" not in command:
            return subprocess.CompletedProcess(command, 0, "sha256:" + "d" * 64, "")
        ref = command[-1]
        # per-platform refs end with an arch suffix
        if ref.rsplit("-", 1)[-1] in ("amd64", "arm64"):
            manifest = self._platform(ref)
            return subprocess.CompletedProcess(command, 0, json.dumps(manifest), "")
        return subprocess.CompletedProcess(command, 0, json.dumps(_index_manifest(self.index)), "")

    def _platform(self, ref: str) -> dict[str, object]:
        # explicit override by exact ref
        if ref in self.served:
            return self.served[ref]
        if ref in self.local:
            return self.local[ref]
        # local refs carry -platform:
        arch = ref.rsplit("-", 1)[-1]
        return _platform_manifest(arch)

    def matching(self, *needles: str) -> list[list[str]]:
        return [c for c in self.commands if all(n in " ".join(c) for n in needles)]


def _arrange(monkeypatch: pytest.MonkeyPatch, docker: _Docker) -> ModuleType:
    image = load_script("image")
    wire_image(monkeypatch, image, docker)
    monkeypatch.setattr(image, "_generate_sbom", lambda *args, **kwargs: None)
    monkeypatch.setattr(image, "_export_outputs", lambda *args, **kwargs: None)
    return image


# --- pure helper ---


def test_manifest_digest_chain_extracts_config_and_layers_in_order() -> None:
    image_manifest = load_script("image_manifest")
    manifest = {
        "schemaVersion": 2,
        "config": {"digest": "sha256:cfg", "size": 1},
        "layers": [
            {"digest": "sha256:l1", "size": 1},
            {"digest": "sha256:l2", "size": 1},
        ],
    }
    assert image_manifest._manifest_digest_chain(manifest) == ("sha256:cfg", ("sha256:l1", "sha256:l2"))


def test_manifest_digest_chain_rejects_index_manifest_list() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="index or manifest list"):
        image_manifest._manifest_digest_chain({"manifests": []})


def test_manifest_digest_chain_rejects_missing_config_digest() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="config digest"):
        image_manifest._manifest_digest_chain({"config": {}, "layers": []})


def test_manifest_digest_chain_rejects_missing_layer_digest() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="layer 0 digest"):
        image_manifest._manifest_digest_chain({"config": {"digest": "sha256:cfg"}, "layers": [{"size": 1}]})


def test_manifest_digest_chain_rejects_missing_config_object() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="config is missing or not an object"):
        image_manifest._manifest_digest_chain({"layers": []})


def test_manifest_digest_chain_rejects_non_object_config() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="config is missing or not an object"):
        image_manifest._manifest_digest_chain({"config": "sha256:cfg", "layers": []})


def test_manifest_digest_chain_rejects_missing_layers_list() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="layers are missing or not a list"):
        image_manifest._manifest_digest_chain({"config": {"digest": "sha256:cfg"}})


def test_manifest_digest_chain_rejects_non_list_layers() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="layers are missing or not a list"):
        image_manifest._manifest_digest_chain({"config": {"digest": "sha256:cfg"}, "layers": {}})


def test_manifest_digest_chain_rejects_non_object_layer() -> None:
    image_manifest = load_script("image_manifest")
    with pytest.raises(ValueError, match="layer 0 is not an object"):
        image_manifest._manifest_digest_chain(
            {"config": {"digest": "sha256:cfg"}, "layers": ["sha256:not-a-mapping"]}
        )


# --- integration ---


def _refused_publish_err(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], docker: _Docker
) -> str:
    image = _arrange(monkeypatch, docker)
    with pytest.raises(SystemExit) as refusal:
        image.main()
    assert refusal.value.code == 4
    return capsys.readouterr().err


def test_publish_refuses_on_served_manifest_chain_mismatch_naming_ref_and_both_sides(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A served platform manifest with a different layer chain is refused (exit 4)."""
    served_ref = "ghcr.io/owner/crawlutron:0.5.2-amd64"
    docker = _Docker(served={served_ref: _platform_manifest("amd64", layer="sha256:WRONG-LAYER")})
    err = _refused_publish_err(monkeypatch, capsys, docker)

    assert served_ref in err
    assert "sha256:config-amd64" in err  # expected side carries local config
    assert "sha256:layer-amd64-0" in err  # expected side carries local layer
    assert "sha256:WRONG-LAYER" in err  # served side shown
    assert "mismatch" in err.lower()


def test_publish_refuses_when_served_manifest_is_index_not_platform(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A source ref that serves an index is not a comparable single-platform manifest."""
    served_ref = "ghcr.io/owner/crawlutron:0.5.2-amd64"
    docker = _Docker(served={served_ref: _index_manifest()})
    err = _refused_publish_err(monkeypatch, capsys, docker)

    assert served_ref in err
    assert "single-platform" in err.lower() or "index" in err.lower()


def test_publish_refuses_when_local_manifest_is_index_not_platform(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A local ref whose manifest is an index is not a comparable single-platform manifest."""
    image = load_script("image")
    local_ref = image._local_image(VERSION, PLATFORMS[0])
    docker = _Docker(local={local_ref: _index_manifest()})
    image = _arrange(monkeypatch, docker)
    with pytest.raises(SystemExit) as refusal:
        image.main()
    assert refusal.value.code == 4
    err = capsys.readouterr().err

    source_ref = "ghcr.io/owner/crawlutron:0.5.2-amd64"
    assert source_ref in err
    assert "Local image manifest for" in err
    assert "single-platform" in err.lower() or "index" in err.lower()


def test_identical_chain_passes_for_every_platform_and_image_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every per-platform source ref across every published image is compared and passes."""
    docker = _Docker()
    image = _arrange(monkeypatch, docker)

    assert image.main() == 0

    # for each published image ref, each platform has local+served inspect
    for platform in PLATFORMS:
        arch = platform.rsplit("/", 1)[-1]
        local = image._local_image(VERSION, platform)
        source = f"ghcr.io/owner/crawlutron:0.5.2-{arch}"
        # local identity read
        assert docker.matching("imagetools", "inspect", "--raw", local)
        # served identity read
        assert docker.matching("imagetools", "inspect", "--raw", source)


def test_no_docker_pull_and_no_post_publish_container_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Identity proof uses manifest inspection only — no pull, no container run post-publish."""
    docker = _Docker()
    image = _arrange(monkeypatch, docker)

    assert image.main() == 0

    assert docker.matching("pull") == []
    # runs are only the smoke runs (one per platform) which happen pre-publish
    runs = [c for c in docker.commands if c[:2] == ["docker", "run"]]
    # smoke runs use the local image tag; there must be no run of a registry ref
    for cmd in runs:
        image_arg = cmd[-1]
        assert image_arg.startswith("crawlutron-platform:"), image_arg
    # no post-publish container run: only the two pre-publish smoke runs
    assert len(runs) == len(PLATFORMS)
