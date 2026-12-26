"""The pinned browser installer must avoid GitHub's rate-limited REST API."""

from __future__ import annotations

import platform
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import camoucat.__main__ as cli
import camoucat.pkgman as pkgman
import pytest
import yaml
from camoucat.browser_pin import effective_pin as package_pin
from camoucat.pkgman import AvailableVersion, RepoConfig

from scripts import camoucat_offline_fetch
from scripts.camoucat_offline_fetch import (
    PIN_ASSETS,
    PIN_TAG,
    PIN_VERSION,
    pinned_assets,
    pinned_build_name,
    pinned_versions,
    purge_other_builds,
    target_arch,
)
from tests._host_assert import host_of
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

REPOSITORY = "https://github.com/daijro/camoucat/releases/download/"
BROWSER_DOOR = REPO_ROOT / ".github" / "actions" / "run-tests" / "action.yml"


def test_the_pin_matches_the_camoucat_release_this_venv_expects() -> None:
    pin = package_pin(pkgman.PKGMAN.multiversion.load_config())
    assert pin is not None
    assert pin.tag == PIN_TAG


def test_the_download_is_a_pinned_direct_release_asset() -> None:
    url, sha256, _size = pinned_assets("amd64")
    assert url.startswith(REPOSITORY)
    assert url.endswith(".zip")
    assert len(sha256) == 64
    assert host_of(url) != "api.github.com"


def test_pinned_versions_carry_the_digest_without_an_api_call() -> None:
    versions = pinned_versions(RepoConfig.get_default(), PIN_TAG, arch="amd64")
    assert len(versions) == 1
    version = versions[0]
    url, sha256, _size = pinned_assets("amd64")
    assert isinstance(version, AvailableVersion)
    assert version.url == url
    assert version.sha256 == sha256
    assert version.version.full_string == "159.0-beta.52"


def test_a_pin_without_a_channel_is_refused_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the deleted-arm mutant: a dash-less pin dies in camoucat's Version."""
    monkeypatch.setattr(camoucat_offline_fetch, "PIN_VERSION", "160.0.0")
    with pytest.raises(SystemExit, match="no pre-release channel"):
        camoucat_offline_fetch.pinned_version()


def test_a_different_pin_tag_is_refused_by_name() -> None:
    """Kills the deleted-arm mutant: a moved tag must refuse, not stub another asset."""
    with pytest.raises(SystemExit, match="unexpected camoucat pin"):
        pinned_versions(RepoConfig.get_default(), "v159.0-beta.53", arch="amd64")


def test_a_changed_pin_refuses_before_the_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills the deleted-arm mutant: a moved pin must not fetch an unverified asset."""

    def refuse(*_args: object) -> None:
        raise AssertionError("the installer fetched an asset the pin does not name")

    monkeypatch.setattr(
        camoucat_offline_fetch, "package_pin", lambda _config: SimpleNamespace(tag="v159.0-beta.53")
    )
    monkeypatch.setattr(cli.cli.commands["fetch"], "callback", lambda *_args, **_kwargs: refuse())
    with pytest.raises(SystemExit, match="changed its browser pin"):
        camoucat_offline_fetch.main()


def test_the_stubbed_version_is_the_pinned_tag() -> None:
    """Kills the hand-spelled version mutant: a tag bump would leave a stale literal."""
    versions = pinned_versions(RepoConfig.get_default(), PIN_TAG, arch="amd64")
    assert versions[0].version.full_string == PIN_VERSION, (
        f"the stubbed Version {versions[0].version.full_string!r} is not the pin {PIN_VERSION!r}"
    )


def test_every_published_platform_has_its_own_pinned_asset() -> None:
    """Kills the shared-asset mutant: two arches pointing at one download."""
    assert sorted(PIN_ASSETS) == ["amd64", "arm64"], sorted(PIN_ASSETS)
    for arch, (url, sha256, size) in PIN_ASSETS.items():
        assert url.rsplit("/", 1)[0] == f"{REPOSITORY}{PIN_TAG}", (arch, url)
        assert host_of(url) == "github.com", url
        assert re.fullmatch(r"[0-9a-f]{64}", sha256), (arch, sha256)
        assert 1_600_000_000 < size < 1_800_000_000, (
            f"a bundle outside this band is not the release's: {size}"
        )
    assert PIN_ASSETS["amd64"][0].rsplit("/", 1)[-1] == "camoucat-159.0-beta.52-lin.x86_64.zip"
    assert PIN_ASSETS["arm64"][0].rsplit("/", 1)[-1] == "camoucat-159.0-beta.52-lin.arm64.zip"
    assert PIN_ASSETS["amd64"][1] != PIN_ASSETS["arm64"][1]
    assert PIN_ASSETS["amd64"][2] != PIN_ASSETS["arm64"][2]


def test_the_asset_follows_the_target_arch_not_the_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills the builder-machine mutant: the build target decides the browser."""
    for raw, arch in (("x86_64", "amd64"), ("aarch64", "arm64")):
        monkeypatch.setenv("CRAWLUTRON_BROWSER_ARCH", raw)
        assert target_arch() == arch
        version = pinned_versions(RepoConfig.get_default(), PIN_TAG)[0]
        assert (version.url, version.sha256, version.asset_size) == PIN_ASSETS[arch], arch


def test_without_the_build_target_the_machine_decides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills the env-only mutant: a local run must still name its own build."""
    monkeypatch.delenv("CRAWLUTRON_BROWSER_ARCH", raising=False)
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    assert target_arch() == "amd64"
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    assert target_arch() == "arm64"


def test_an_architecture_with_no_pinned_asset_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills the fall-back-to-the-pin mutant: a wrong-arch browser, not a red build."""
    monkeypatch.setenv("CRAWLUTRON_BROWSER_ARCH", "ppc64le")
    with pytest.raises(SystemExit, match="no pinned camoucat build"):
        pinned_versions(RepoConfig.get_default(), PIN_TAG)


def test_the_browser_stage_pin_matches_the_locked_camoucat() -> None:
    """Kills the lock-only-bump mutant: the stage installs what the app runs."""
    manifest = tomllib.loads(read_file_text(REPO_ROOT / "packages" / "core" / "pyproject.toml"))
    specifiers = [item for item in manifest["project"]["dependencies"] if item.lower().startswith("camoucat")]
    assert len(specifiers) == 1, f"exactly one camoucat pin required, found {specifiers!r}"
    assert specifiers[0].startswith("camoucat=="), (
        f"the browser stage installs from this line, so it must be an exact pin: {specifiers[0]!r}"
    )
    lock = tomllib.loads(read_file_text(REPO_ROOT / "uv.lock"))
    locked = [package["version"] for package in lock["package"] if package["name"] == "camoucat"]
    assert len(locked) == 1, f"exactly one locked camoucat required, found {locked!r}"
    assert specifiers[0] == f"camoucat=={locked[0]}", (
        f"the browser stage would install {specifiers[0]!r} while the app runs {locked[0]!r}"
    )


def test_an_unpinned_architecture_is_refused_by_name() -> None:
    """Kills the bare-KeyError mutant: an unknown arch must refuse, not traceback."""
    with pytest.raises(SystemExit, match="no pinned camoucat build for 'ppc64le'"):
        pinned_assets("ppc64le")
    with pytest.raises(SystemExit, match="no pinned camoucat build for 'ppc64le'"):
        pinned_build_name("ppc64le")


def test_the_build_directory_is_named_by_the_pinned_digest() -> None:
    """Kills the hand-typed-build-name mutant: the cache dir is the asset digest's."""
    for arch, (url, sha256, _size) in PIN_ASSETS.items():
        released = url.rsplit("/", 1)[-1].removeprefix("camoucat-").split("-lin")[0]
        assert pinned_build_name(arch) == f"{released}-{sha256[:8]}", arch
    assert pinned_build_name("amd64") != pinned_build_name("arm64")


def test_the_build_directory_name_is_camoucats_own_spelling() -> None:
    """Kills the hand-spelled-version mutant: the name is camoucat's version plus digest.

    The literal is the directory a real install made inside the shipped image, so a
    cache layout that moved away from `{version}-{sha8}` reds here, not only in a build.
    """
    version = pkgman.Version(build="beta.52", version="159.0")
    assert pinned_build_name("amd64") == f"{version.full_string}-{PIN_ASSETS['amd64'][1][:8]}"
    assert pinned_build_name("amd64") == "159.0-beta.52-182a155b"


def test_another_platforms_cached_browser_does_not_ship(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the keep-the-foreign-build mutant: the image would carry two browsers."""
    official = tmp_path / "camoucat" / "browsers" / "official"
    keep = official / pinned_build_name("arm64")
    foreign = official / pinned_build_name("amd64")
    keep.mkdir(parents=True)
    foreign.mkdir(parents=True)
    (foreign / "camoucat-bin").write_bytes(b"x86_64")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    assert purge_other_builds("arm64") == [foreign.name]
    assert keep.is_dir()
    assert not foreign.exists()


def test_the_purge_names_only_the_other_platforms_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the sweep-the-cache-dir mutant: it deletes what it named, no more."""
    official = tmp_path / "camoucat" / "browsers" / "official"
    keep = official / pinned_build_name("arm64")
    keep.mkdir(parents=True)
    unrelated = official / "notes.txt"
    unrelated.write_text("left alone")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    assert purge_other_builds("arm64") == []
    assert keep.is_dir()
    assert unrelated.is_file(), "an entry this pin did not install must survive"


def test_a_cold_cache_purges_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the missing-dir-guard mutant: it must not fail on an absent cache home."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty"))
    assert purge_other_builds("arm64") == []

    seeded = tmp_path / "seeded" / "camoucat" / "browsers"
    seeded.mkdir(parents=True)
    sibling = seeded / "notes.txt"
    sibling.write_text("must survive a purge that removes nothing")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "seeded"))
    assert purge_other_builds("arm64") == []
    assert sibling.is_file(), "nothing this pin did not install may be removed"


def test_the_fetch_removes_the_other_platforms_browser_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the purge-not-wired mutant: the copy stage must see one build only."""
    official = tmp_path / "camoucat" / "browsers" / "official"
    foreign = official / pinned_build_name("amd64")
    foreign.mkdir(parents=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("CRAWLUTRON_BROWSER_ARCH", "arm64")
    monkeypatch.setattr(camoucat_offline_fetch, "package_pin", lambda _config: SimpleNamespace(tag=PIN_TAG))
    # main() rebinds this method itself, which monkeypatch cannot undo on its own:
    # record the original so a later camoucat fetch in this session sees it.
    monkeypatch.setattr(pkgman.PKGMAN, "tagged_versions", pkgman.PKGMAN.tagged_versions)
    seen: list[bool] = []
    monkeypatch.setattr(
        cli.cli.commands["fetch"], "callback", lambda *_args, **_kwargs: seen.append(foreign.exists())
    )

    camoucat_offline_fetch.main()

    assert seen == [False], "the foreign build was still cached when the fetch ran"


def _door_steps() -> list[dict[str, object]]:
    """The shared CI door's steps, as the step-level contract reads them."""
    document = yaml.safe_load(read_file_text(BROWSER_DOOR))
    assert isinstance(document, dict)
    runs = document["runs"]
    assert isinstance(runs, dict)
    raw = runs["steps"]
    assert isinstance(raw, list)
    return [{str(key): value for key, value in step.items()} for step in raw]


def _cache_step() -> dict[str, object]:
    found = [step for step in _door_steps() if "actions/cache@" in str(step.get("uses") or "")]
    assert len(found) == 1, f"exactly one browser cache step required, found {len(found)}"
    return found[0]


def test_the_browser_cache_key_is_the_asset_digest_not_the_lockfile() -> None:
    """Kills the hash-the-lockfile mutant: the cache holds the browser asset."""
    step = _cache_step()
    with_ = step["with"]
    assert isinstance(with_, dict)
    key = str(with_["key"])
    assert "hashFiles" not in key, f"the browser cache key must not hash a dependency file: {key!r}"
    assert "uv.lock" not in key and "pyproject.toml" not in key, f"lockfile in the cache key: {key!r}"
    digest_steps = [item for item in _door_steps() if item.get("id") == "browser-asset"]
    assert len(digest_steps) == 1, "the door must declare exactly one browser-asset digest step"
    assert "steps.browser-asset.outputs.digest" in key, (
        f"the cache key must be the pinned asset digest step output: {key!r}"
    )
    assert key.startswith("camoucat-${{ runner.os }}-"), f"cache key lost its platform scope: {key!r}"


def test_the_digest_step_emits_the_target_archs_asset_digest() -> None:
    """Kills the arch-blind-digest mutant: one digest cached for both platforms."""
    step = next(item for item in _door_steps() if item.get("id") == "browser-asset")
    script = str(step["run"])
    assert "from scripts.camoucat_offline_fetch import pinned_assets, target_arch" in script, script
    assert "pinned_assets(target_arch())[1]" in script, script
    assert "$GITHUB_OUTPUT" in script, "the step must publish the digest as a step output"
    quoted = re.findall(r"python -c '([^']+)'", script)
    assert len(quoted) == 1, f"the step must run exactly one python expression: {quoted!r}"
    assert "target_arch()" in quoted[0], (
        f"a digest that never reads the platform keys one bundle for both: {quoted[0]!r}"
    )
