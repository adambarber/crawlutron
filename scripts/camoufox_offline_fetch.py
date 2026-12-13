"""Install the pinned camoufox browser without the rate-limited REST API.

Each published platform's asset URL, digest and size come from the pinned
release's own GitHub metadata, and the build names the platform it ships.
"""

from __future__ import annotations

import os
import platform

import camoufox.__main__ as cli
import camoufox.pkgman as pkgman

PIN_TAG = "v158.0.1-beta.41"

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

#: The amd64 asset, named once more because the test door keys its browser cache
#: by that digest rather than re-deriving which platform the runner is.
PIN_URL, PIN_SHA256, PIN_SIZE = PIN_ASSETS["amd64"]

#: `platform.machine()` and BuildKit's TARGETARCH spell the same arch differently.
_MACHINE_NAMES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}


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


def pinned_versions(
    repo_config: pkgman.RepoConfig, tag: str, arch: str | None = None
) -> list[pkgman.AvailableVersion]:
    """Stand in for the API release lookup with the pinned, hashed asset."""
    del repo_config
    if tag != PIN_TAG:
        raise SystemExit(f"unexpected camoufox pin {tag}; refresh the pinned asset metadata")
    url, sha256, size = PIN_ASSETS[arch or target_arch()]
    return [
        pkgman.AvailableVersion(
            version=pkgman.Version(build="beta.41", version="158.0.1"),
            url=url,
            is_prerelease=True,
            asset_size=size,
            sha256=sha256,
        )
    ]


def main() -> None:
    """Install the pinned build for the architecture the image ships."""
    pin = cli.effective_pin(cli.load_config())
    if pin is None or pin.tag != PIN_TAG:
        raise SystemExit("camoufox changed its browser pin; refresh the pinned asset metadata")
    # Refuse an unpinned architecture before the 1.3 GB download, not after it.
    target_arch()
    cli.tagged_versions = pinned_versions
    cli.fetch(None)


if __name__ == "__main__":
    main()
