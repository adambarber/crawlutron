"""The pinned browser installer must avoid GitHub's rate-limited REST API."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import camoufox.__main__ as cli
import pytest
import yaml
from camoufox.pkgman import AvailableVersion, RepoConfig

from scripts import camoufox_offline_fetch
from scripts.camoufox_offline_fetch import (
    PIN_ASSETS,
    PIN_SHA256,
    PIN_TAG,
    PIN_URL,
    pinned_build_name,
    pinned_versions,
    purge_other_builds,
    target_arch,
)
from tests._host_assert import host_of
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

REPOSITORY = "https://github.com/daijro/camoufox/releases/download/"
BROWSER_DOOR = REPO_ROOT / ".github" / "actions" / "run-tests" / "action.yml"


def test_the_pin_matches_the_camoufox_release_this_venv_expects() -> None:
    pin = cli.effective_pin(cli.load_config())
    assert pin is not None
    assert pin.tag == PIN_TAG


def test_the_download_is_a_pinned_direct_release_asset() -> None:
    assert PIN_URL.startswith(REPOSITORY)
    assert PIN_URL.endswith(".zip")
    assert len(PIN_SHA256) == 64
    assert host_of(PIN_URL) != "api.github.com"


def test_pinned_versions_carry_the_digest_without_an_api_call() -> None:
    versions = pinned_versions(RepoConfig.get_default(), PIN_TAG, arch="amd64")
    assert len(versions) == 1
    version = versions[0]
    assert isinstance(version, AvailableVersion)
    assert version.url == PIN_URL
    assert version.sha256 == PIN_SHA256
    assert version.version.full_string == "158.0.1-beta.41"


def test_every_published_platform_has_its_own_pinned_asset() -> None:
    """Kills the one-asset mutant: an arm64 image shipping the x86_64 browser."""
    assert sorted(PIN_ASSETS) == ["amd64", "arm64"], sorted(PIN_ASSETS)
    for arch, (url, sha256, size) in PIN_ASSETS.items():
        assert url.rsplit("/", 1)[0] == f"{REPOSITORY}{PIN_TAG}", (arch, url)
        assert host_of(url) == "github.com", url
        assert len(sha256) == 64 and int(sha256, 16) > 0, (arch, sha256)
        assert size > 1_000_000_000, (arch, size)
    assert PIN_ASSETS["amd64"][0].rsplit("/", 1)[-1] == "camoufox-158.0.1-beta.41-lin.x86_64.zip"
    assert PIN_ASSETS["arm64"][0].rsplit("/", 1)[-1] == "camoufox-158.0.1-beta.41-lin.arm64.zip"
    assert PIN_ASSETS["amd64"][1] != PIN_ASSETS["arm64"][1]


def test_the_asset_follows_the_target_arch_not_the_builder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills the builder-machine mutant: the build target decides the browser."""
    for arch in ("amd64", "arm64"):
        monkeypatch.setenv("CRAWLUTRON_BROWSER_ARCH", arch)
        assert target_arch() == arch
        version = pinned_versions(RepoConfig.get_default(), PIN_TAG)[0]
        assert (version.url, version.sha256, version.asset_size) == PIN_ASSETS[arch], arch


def test_an_architecture_with_no_pinned_asset_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills the fall-back-to-the-pin mutant: a wrong-arch browser, not a red build."""
    monkeypatch.setenv("CRAWLUTRON_BROWSER_ARCH", "ppc64le")
    with pytest.raises(SystemExit, match="no pinned camoufox build"):
        pinned_versions(RepoConfig.get_default(), PIN_TAG)


def test_the_browser_stage_pin_matches_the_locked_camoufox() -> None:
    """Kills the lock-only-bump mutant: the stage installs what the app runs."""
    manifest = tomllib.loads(read_file_text(REPO_ROOT / "packages" / "core" / "pyproject.toml"))
    specifiers = [item for item in manifest["project"]["dependencies"] if item.lower().startswith("camoufox")]
    assert len(specifiers) == 1, f"exactly one camoufox pin required, found {specifiers!r}"
    assert specifiers[0].startswith("camoufox=="), (
        f"the browser stage installs from this line, so it must be an exact pin: {specifiers[0]!r}"
    )
    lock = tomllib.loads(read_file_text(REPO_ROOT / "uv.lock"))
    locked = [package["version"] for package in lock["package"] if package["name"] == "camoufox"]
    assert len(locked) == 1, f"exactly one locked camoufox required, found {locked!r}"
    assert specifiers[0] == f"camoufox=={locked[0]}", (
        f"the browser stage would install {specifiers[0]!r} while the app runs {locked[0]!r}"
    )


def test_the_build_directory_is_named_by_the_pinned_digest() -> None:
    """Kills the hand-typed-build-name mutant: the cache dir is the asset digest's."""
    for arch, (_url, sha256, _size) in PIN_ASSETS.items():
        assert pinned_build_name(arch) == f"158.0.1-beta.41-{sha256[:8]}", arch
    assert pinned_build_name("amd64") != pinned_build_name("arm64")


def test_another_platforms_cached_browser_does_not_ship(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the keep-the-foreign-build mutant: the image would carry two browsers."""
    official = tmp_path / "camoufox" / "browsers" / "official"
    keep = official / pinned_build_name("arm64")
    foreign = official / pinned_build_name("amd64")
    keep.mkdir(parents=True)
    foreign.mkdir(parents=True)
    (foreign / "camoufox-bin").write_bytes(b"x86_64")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    assert purge_other_builds("arm64") == [foreign.name]
    assert keep.is_dir()
    assert not foreign.exists()


def test_the_purge_names_only_the_other_platforms_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the sweep-the-cache-home mutant: it deletes what it named, no more."""
    official = tmp_path / "camoufox" / "browsers" / "official"
    keep = official / pinned_build_name("arm64")
    keep.mkdir(parents=True)
    unrelated = official / "notes.txt"
    unrelated.write_text("left alone")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))

    assert purge_other_builds("arm64") == []
    assert keep.is_dir()
    assert unrelated.is_file(), "an entry this pin did not install must survive"


def test_a_cold_cache_purges_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the sweep-the-cache-home mutant: a colder cache has nothing to remove."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "empty"))
    assert purge_other_builds("arm64") == []


def test_the_fetch_removes_the_other_platforms_browser_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the purge-not-wired mutant: the copy stage must see one build only."""
    official = tmp_path / "camoufox" / "browsers" / "official"
    foreign = official / pinned_build_name("amd64")
    foreign.mkdir(parents=True)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setenv("CRAWLUTRON_BROWSER_ARCH", "arm64")
    monkeypatch.setattr(cli, "load_config", lambda: None)
    monkeypatch.setattr(cli, "effective_pin", lambda _config: SimpleNamespace(tag=PIN_TAG))
    seen: list[bool] = []
    monkeypatch.setattr(cli, "fetch", lambda _path: seen.append(foreign.exists()))

    camoufox_offline_fetch.main()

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
    assert key.startswith("camoufox-${{ runner.os }}-"), f"cache key lost its platform scope: {key!r}"


def test_the_digest_step_emits_the_pinned_asset_digest() -> None:
    """Kills the hand-typed-digest mutant: the step must read the one pinned constant."""
    step = next(item for item in _door_steps() if item.get("id") == "browser-asset")
    script = str(step["run"])
    assert "from scripts.camoufox_offline_fetch import PIN_SHA256" in script, script
    assert "print(PIN_SHA256)" in script, script
    assert "$GITHUB_OUTPUT" in script, "the step must publish the digest as a step output"
    quoted = re.findall(r"python -c '([^']+)'", script)
    assert len(quoted) == 1, f"the step must run exactly one python expression: {quoted!r}"
    assert quoted[0].count("PIN_SHA256") == 2, quoted[0]
