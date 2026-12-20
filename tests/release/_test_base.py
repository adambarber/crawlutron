"""Shared test utilities for release scripts."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from tests.chokepoint_paths import REPO_ROOT, relative_posix

#: The only ambient variables a release script inherits; everything else is explicit.
_BASE_ENV_KEYS = ("PATH", "HOME", "TMPDIR")


def _child_env(overrides: dict[str, str]) -> dict[str, str]:
    """The declared baseline plus the caller's values, so no ambient CI state leaks in."""
    base = {key: os.environ[key] for key in _BASE_ENV_KEYS if key in os.environ}
    return {**base, **overrides}


def _run_script(
    script_path: Path,
    env: dict[str, str],
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a release script with only the declared baseline plus its explicit ``env``."""
    repo_root = REPO_ROOT
    module = relative_posix(script_path.resolve()).removesuffix(".py").replace("/", ".")
    return subprocess.run(
        [sys.executable, "-m", module],
        cwd=str(cwd or repo_root),
        capture_output=True,
        text=True,
        env=_child_env(env),
    )


def assert_missing_env_is_exit_2(run_script, env: dict[str, str], message: str) -> None:
    """A release script missing a required environment variable exits 2 naming it."""
    result = run_script(env)
    assert result.returncode == 2
    assert message in result.stderr


def capture_uploads(monkeypatch, module) -> list[tuple[str, str, list[str]]]:
    """Replace a release script's upload door and record every call's tag, token and files."""
    uploads: list[tuple[str, str, list[str]]] = []

    def capture_upload(tag: str, token: str, files: list[str], error: str) -> None:
        uploads.append((tag, token, files))

    monkeypatch.setattr(module, "_gh_release_upload", capture_upload)
    return uploads


def _make_script_runner(script_name: str, subdir: str = "release"):
    """Create a _run_script function for a specific release script."""
    script_path = REPO_ROOT / "scripts" / subdir / script_name

    def _runner(
        env: dict[str, str],
        cwd: Path | None = None,
    ) -> subprocess.CompletedProcess[str]:
        return _run_script(script_path, env, cwd=cwd)

    return _runner
