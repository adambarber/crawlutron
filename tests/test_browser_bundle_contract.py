"""The browser bundle's build contract: one platform's build, one copy, linux fonts only."""

from __future__ import annotations

from tests._image_contract import DOCKERFILE_PATH, SERVICE_ROOT, dockerignore, read_tracked, stage_by_alias


def _stage(alias: str) -> str:
    """One stage's text, selected by its `AS <alias>` name."""
    return stage_by_alias(alias)


def _dockerignore() -> str:
    """The build context's allowlist, which lives at the context root."""
    return dockerignore()


def _removed_paths(stage: str) -> set[str]:
    """Every path the stage's `rm` invocations name, line continuations joined."""
    paths: set[str] = set()
    for line in stage.replace("\\\n", " ").splitlines():
        words = line.split()
        for index, word in enumerate(words):
            if word != "rm":
                continue
            for tail in words[index + 1 :]:
                if tail in {"&&", "||", ";", "|"}:
                    break
                if not tail.startswith("-"):
                    paths.add(tail.strip("\"'"))
    return paths


def _font_groups_removed(stage: str) -> set[str]:
    """The font-group directory names the stage deletes from the bundle."""
    return {path.rsplit("/", 1)[-1] for path in _removed_paths(stage) if "/fonts/" in path}


def test_dockerfile_fetches_the_browser_without_a_seed_mount() -> None:
    """A bare checkout builds: the pinned installer ships in the context, no seed mount."""
    text = read_tracked(DOCKERFILE_PATH)
    assert "python -m camoufox_offline_fetch" in text, "the pinned installer must run at build time"
    assert "COPY scripts/camoufox_offline_fetch.py" in text
    assert "from=seed" not in text, "no seed bind mount: the image must build from a bare checkout"


def test_the_browser_fetch_installs_the_target_platforms_build() -> None:
    """Kills the builder-arch mutant: an arm64 image carrying an x86_64 browser."""
    lines = _stage("camoufox-binary").replace("\\\n", " ").splitlines()
    declared = [i for i, line in enumerate(lines) if line.strip() == "ARG TARGETARCH"]
    assert declared, "the fetch stage must declare BuildKit's target platform"
    fetches = [
        i for i, line in enumerate(lines) if line.startswith("RUN ") and "camoufox_offline_fetch" in line
    ]
    assert len(fetches) == 1, fetches
    assert declared[0] < fetches[0], (
        "ARG TARGETARCH declared after the fetch is empty there, so the installer "
        "falls back to the builder's own platform"
    )
    assert "CRAWLUTRON_BROWSER_ARCH=$TARGETARCH" in lines[fetches[0]], (
        f"the fetch must be told the platform it builds for: {lines[fetches[0]]!r}"
    )
    fetch_at = lines[fetches[0]].index("python -m camoufox_offline_fetch")
    assert lines[fetches[0]].index("CRAWLUTRON_BROWSER_ARCH=$TARGETARCH") < fetch_at, (
        "the platform token must reach the fetch, not only the later assertion"
    )
    reader = read_tracked(SERVICE_ROOT / "scripts" / "camoufox_offline_fetch.py")
    assert 'os.environ.get("CRAWLUTRON_BROWSER_ARCH")' in reader, (
        "the name this stage exports must be the one the installer reads"
    )


def test_the_fetched_build_is_proven_in_the_copied_bundle() -> None:
    """Kills the trust-the-mount mutant: the shared mount can hold the other build."""
    runs = [
        line
        for line in _stage("camoufox-binary").replace("\\\n", " ").splitlines()
        if line.startswith("RUN ") and "camoufox_offline_fetch" in line
    ]
    assert len(runs) == 1, runs
    run = runs[0]
    assert 'test -d "/camoufox-bundle/browsers/official/$target"' in run, (
        f"the copy must assert the target build arrived: {run!r}"
    )
    assert 'ls -1d /camoufox-bundle/browsers/official/*/ | wc -l)" -eq 1' in run, (
        "a bundle with two builds means the mount carried the wrong one"
    )
    assert run.index("cp -a") < run.index("$target"), (
        "the assertion must inspect the copy, not the cache mount"
    )


def test_the_bundle_ships_only_the_font_groups_a_linux_identity_reads() -> None:
    """Kills three mutants: a dropped linux group, a kept macOS group, and no removal.

    A face is stored once under the set of OSes that read it, and the container
    always claims linux, so the macOS and Windows groups are dead weight.
    """
    removed = _font_groups_removed(_stage("camoufox-binary"))
    expected = {"M", "MW", "W"}
    assert removed == expected, (
        f"the bundle removes {sorted(removed)}; a linux image must remove exactly {sorted(expected)}"
    )


def test_the_identity_pin_fails_the_build_instead_of_no_oping() -> None:
    """Kills the silent-no-op mutant: an unmatched glob leaves the groups in the image."""
    stage = _stage("camoufox-binary").replace("\\\n", " ")
    assert "official/*/fonts/L &&" in stage, (
        "the removal must prove the bundle layout it globbed still exists"
    )
    assert "official/*/fonts/LMW &&" in stage, "both kept groups prove the layout; one alone proves less"
    assert 'test "$(ls -1d /camoufox-bundle/browsers/official/*/ | wc -l)" -eq 1 &&' in stage, (
        "a second build directory would ship two browsers, so the build must refuse it"
    )


def test_the_browser_stage_depends_only_on_the_camoufox_pin() -> None:
    """Kills the lockfile-copying mutant: any dependency edit rebuilds 1.3 GiB."""
    stage = _stage("camoufox-binary")
    copies = [line for line in stage.splitlines() if line.startswith("COPY ")]
    assert not any("uv.lock" in line for line in copies), (
        f"the browser stage copies the lock, so every dependency edit re-downloads it: {copies!r}"
    )
    assert not any(line.strip().endswith("pyproject.toml uv.lock ./") for line in copies), copies
    assert any("packages/core/pyproject.toml" in line for line in copies), (
        f"the browser stage must read the manifest that pins camoufox: {copies!r}"
    )
    assert "uv export" not in stage, "the browser stage must not resolve the whole lock graph"
    assert "python -m camoufox_offline_fetch" in stage, (
        "the browser must be installed at build time, never fetched by the running service"
    )
    ignore = _dockerignore()
    assert "!packages/**" in ignore, "the pinned manifest must be admitted into the build context"


def test_the_browser_bundle_is_owned_by_the_runtime_user() -> None:
    """Kills the no-chown mutant: a root-owned cache tree breaks the first render.

    Docker creates the COPY's missing parents as root even under the non-root
    USER; the ownership must ride the COPY flag, not a recursive chown.
    """
    stage = _stage("runtime-base")
    copies = [line for line in stage.splitlines() if "/camoufox-bundle" in line]
    assert len(copies) == 1, f"expected one bundle COPY in runtime-base, got {copies!r}"
    assert "--chown=appuser:appuser" in copies[0], (
        f"the bundle COPY must hand the cache tree to the runtime user: {copies[0]!r}"
    )
    assert not [
        line for line in stage.splitlines() if "chown -R" in line and ("camoufox" in line or ".cache" in line)
    ], "a recursive chown of the bundle re-copies 1.3 GB into a second layer"
