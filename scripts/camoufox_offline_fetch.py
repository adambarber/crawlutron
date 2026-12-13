"""Install the pinned camoufox browser without the rate-limited REST API.

Each published platform's asset URL, digest and size come from the pinned
release's own GitHub metadata, and the build names the platform it ships.
"""

from __future__ import annotations

import os
import pathlib
import platform
import shutil

import camoufox.__main__ as cli
import camoufox.pkgman as pkgman

PIN_TAG = "v158.0.1-beta.41"

#: The version the browser's own cache directory is named after.
PIN_VERSION = PIN_TAG.removeprefix("v")

#: Arch → (asset URL, sha256, byte size) for every platform the image publishes.
PIN_ASSETS: dict[str, tuple[str, str, int]] = {
    "amd64": (
        "https://github.com/daijro/camoufox/releases/download/v158.0.1-beta.41/"
        "camoufox-158.0.1-beta.41-lin.x86_64.zip",
        "3f2eb1d0451fa58e45e43e55f5e6181565069791ae60c0574f0ceb1f01341c33",
        1_303_577_033,
    ),
    "arm64": (
        "https://github.com/daijro/camoufox/releases/download/v158.0.1-beta.41/"
        "camoufox-158.0.1-beta.41-lin.arm64.zip",
        "60e25f6eb95e13d9ec655bc02913d51057e669cb31542e6ace9d2190ab5380af",
        1_297_503_606,
    ),
}

#: `platform.machine()` and BuildKit's TARGETARCH spell the same arch differently.
_MACHINE_NAMES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def pinned_assets(arch: str) -> tuple[str, str, int]:
    """The pinned asset for one architecture, refusing any other by name."""
    if arch not in PIN_ASSETS:
        raise SystemExit(f"no pinned camoufox build for {arch!r}; pinned: {sorted(PIN_ASSETS)}")
    return PIN_ASSETS[arch]


def target_arch() -> str:
    """The architecture the browser must run on, never the builder's.

    The image stage exports CRAWLUTRON_BROWSER_ARCH from BuildKit's TARGETARCH,
    because a stage building under emulation installs its own arch's browser.
    """
    named = os.environ.get("CRAWLUTRON_BROWSER_ARCH") or platform.machine()
    arch = _MACHINE_NAMES.get(named.strip().lower())
    if arch is None:
        raise SystemExit(f"no pinned camoufox build for {named!r}; pinned: {sorted(PIN_ASSETS)}")
    return arch


def pinned_version() -> pkgman.Version:
    """Camoufox's own Version for the pin, split from the one version string."""
    release, _, build = PIN_VERSION.partition("-")
    if not release or not build:
        raise SystemExit(f"the pinned tag {PIN_TAG!r} carries no pre-release channel")
    return pkgman.Version(build=build, version=release)


def pinned_versions(
    repo_config: pkgman.RepoConfig, tag: str, arch: str | None = None
) -> list[pkgman.AvailableVersion]:
    """Stand in for the API release lookup with the pinned, hashed asset."""
    del repo_config
    if tag != PIN_TAG:
        raise SystemExit(f"unexpected camoufox pin {tag}; refresh the pinned asset metadata")
    url, sha256, size = pinned_assets(arch or target_arch())
    return [
        pkgman.AvailableVersion(
            version=pinned_version(),
            url=url,
            is_prerelease=True,
            asset_size=size,
            sha256=sha256,
        )
    ]


def pinned_build_name(arch: str) -> str:
    """The cache directory the pinned asset installs into: version and digest."""
    return f"{PIN_VERSION}-{pinned_assets(arch)[1][:8]}"


def official_dir() -> pathlib.Path:
    """The cached browsers root inside this build's XDG cache home."""
    home = os.environ.get("XDG_CACHE_HOME") or str(pathlib.Path.home() / ".cache")
    return pathlib.Path(home) / "camoufox" / "browsers" / "official"


def purge_other_builds(arch: str) -> list[str]:
    """Delete another platform's cached build, so a shared cache cannot ship it.

    Both platforms fetch into one cache mount and the stage copies the whole tree;
    a build of another version is left to the bundle's one-build check.
    """
    official = official_dir()
    stale = [pinned_build_name(other) for other in sorted(set(PIN_ASSETS) - {arch})]
    removed: list[str] = []
    for name in stale:
        candidate = official / name
        if candidate.is_dir() and not candidate.is_symlink():
            shutil.rmtree(candidate)
            removed.append(name)
    return removed


def main() -> None:
    """Install the pinned build for the architecture the image ships."""
    pin = cli.effective_pin(cli.load_config())
    if pin is None or pin.tag != PIN_TAG:
        raise SystemExit("camoufox changed its browser pin; refresh the pinned asset metadata")
    # Refuse an unpinned architecture before the 1.3 GB download, not after it.
    arch = target_arch()
    purged = purge_other_builds(arch)
    if purged:
        print(f"removed cached browsers this pin did not install: {purged}")
    cli.tagged_versions = pinned_versions
    cli.fetch(None)


if __name__ == "__main__":
    main()
