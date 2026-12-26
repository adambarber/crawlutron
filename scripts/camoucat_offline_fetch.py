"""Install the pinned camoucat browser without GitHub's rate-limited REST API.

Each published platform's asset URL, digest and size come from the pinned
release's own GitHub metadata, and the build names the platform it ships.
"""

from __future__ import annotations

import os
import pathlib
import platform
import shutil

import camoucat.__main__ as cli
import camoucat.pkgman as pkgman
from camoucat.browser_pin import effective_pin as package_pin

PIN_TAG = "v159.0-beta.52"

#: The version the browser's own cache directory is named after.
PIN_VERSION = PIN_TAG.removeprefix("v")

#: Arch → (asset URL, sha256, byte size) for every platform the image publishes.
PIN_ASSETS: dict[str, tuple[str, str, int]] = {
    "amd64": (
        "https://github.com/daijro/camoucat/releases/download/v159.0-beta.52/"
        "camoucat-159.0-beta.52-lin.x86_64.zip",
        "182a155bdab91dde5fc09274a16dcbb252533820a60449ae6fde366893c98dcf",
        1_736_927_675,
    ),
    "arm64": (
        "https://github.com/daijro/camoucat/releases/download/v159.0-beta.52/"
        "camoucat-159.0-beta.52-lin.arm64.zip",
        "a397ff29b969250beb21a427bee110a055c49739c3aca0378721229110c29a45",
        1_729_406_654,
    ),
}

#: `platform.machine()` and BuildKit's TARGETARCH spell the same arch differently.
_MACHINE_NAMES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


def pinned_assets(arch: str) -> tuple[str, str, int]:
    """The pinned asset for one architecture, refusing any other by name."""
    if arch not in PIN_ASSETS:
        raise SystemExit(f"no pinned camoucat build for {arch!r}; pinned: {sorted(PIN_ASSETS)}")
    return PIN_ASSETS[arch]


def target_arch() -> str:
    """The architecture the browser must run on, never the builder's.

    The image stage exports CRAWLUTRON_BROWSER_ARCH from BuildKit's TARGETARCH,
    because a stage building under emulation installs its own arch's browser.
    """
    named = os.environ.get("CRAWLUTRON_BROWSER_ARCH") or platform.machine()
    arch = _MACHINE_NAMES.get(named.strip().lower())
    if arch is None:
        raise SystemExit(f"no pinned camoucat build for {named!r}; pinned: {sorted(PIN_ASSETS)}")
    return arch


def pinned_version() -> pkgman.Version:
    """Camoucat's own Version for the pin, split from the one version string."""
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
        raise SystemExit(f"unexpected camoucat pin {tag}; refresh the pinned asset metadata")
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
    return pathlib.Path(home) / "camoucat" / "browsers" / "official"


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
    pin = package_pin(pkgman.PKGMAN.multiversion.load_config())
    if pin is None or pin.tag != PIN_TAG:
        raise SystemExit("camoucat changed its browser pin; refresh the pinned asset metadata")
    # Refuse an unpinned architecture before the 1.3 GB download, not after it.
    arch = target_arch()
    purged = purge_other_builds(arch)
    if purged:
        print(f"removed cached browsers this pin did not install: {purged}")
    pkgman.PKGMAN.tagged_versions = pinned_versions
    cli.cli.commands["fetch"].callback(version=None, named_version=None)


if __name__ == "__main__":
    main()
