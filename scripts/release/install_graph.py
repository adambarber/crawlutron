"""Install-graph probe + retry for released packages.

A not-found report names the requirement pip could not resolve; that is the
propagation shape this probe distinguishes from a genuinely broken artifact.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.release._common import _require_env, _run, timed_out
from utils.paths import REPO_ROOT, member_import_names

#: One install window: this many attempts, sleeping between them.
INSTALL_ATTEMPTS = 15
#: Seconds between install attempts inside one window.
ATTEMPT_SLEEP_SECONDS = 20
#: Seconds any install-graph command may run before ``_run`` returns a timeout verdict.
INSTALL_CALL_TIMEOUT_SECONDS = 30
#: How many times the wait re-probes a missing spec after a full window fails.
#: The band row in tests/release/test_install_graph.py recomputes recovery from these.
DEP_WAIT_PROBES = 14
#: Seconds between the wait's re-probes of a missing spec.
DEP_WAIT_SLEEP_SECONDS = 60

_NOT_FOUND = re.compile(r"ERROR: No matching distribution found for (.+)")
_ALSO_NOT_FOUND = re.compile(r"ERROR: Could not find a version that satisfies the requirement (.+?) \(from")


def _validate_env() -> tuple[str, str]:
    name = _require_env("NAME")
    version = _require_env("VERSION")
    return name, version


def _create_venv(probe_dir: Path) -> tuple[str, str]:
    if probe_dir.exists():
        shutil.rmtree(probe_dir, ignore_errors=True)

    venv_result = _run(
        [sys.executable, "-m", "venv", str(probe_dir)],
        capture=True,
        timeout=INSTALL_CALL_TIMEOUT_SECONDS,
    )
    if venv_result.returncode != 0:
        print(f"Venv creation failed: {venv_result.stderr}", file=sys.stderr)
        sys.exit(2)

    pip = str(probe_dir / "bin" / "pip")
    python = str(probe_dir / "bin" / "python")
    return pip, python


def _pip_requirement_specs(stderr: str) -> tuple[str, ...]:
    """The deduplicated requirement specs pip reported as having no matching distribution."""
    specs: list[str] = []
    for line in stderr.splitlines():
        match = _NOT_FOUND.match(line) or _ALSO_NOT_FOUND.match(line)
        if match:
            spec = match.group(1).strip()
            if spec not in specs:
                specs.append(spec)
    return tuple(specs)


def _one_line(text: str) -> str:
    """pip's multi-line stderr flattened: a GitHub annotation ends at the first newline."""
    return " | ".join(line.strip() for line in text.strip().splitlines() if line.strip())


def _install_attempt(install: list[str], name: str, version: str) -> subprocess.CompletedProcess[str]:
    """One bounded install attempt; a timeout names the spec and lets the window continue."""
    result = _run(install, capture=True, timeout=INSTALL_CALL_TIMEOUT_SECONDS)
    if timed_out(result):
        print(
            f"::warning::install of {name}=={version} timed out; retrying: {_one_line(result.stderr)}",
            file=sys.stderr,
        )
    return result


def _install_window(pip: str, name: str, version: str) -> subprocess.CompletedProcess[str]:
    """Run one install window; every attempt retries, the last one returns its report."""
    install = [pip, "install", "--quiet", "--no-cache-dir", f"{name}=={version}"]
    result = _install_attempt(install, name, version)
    for _ in range(INSTALL_ATTEMPTS - 1):
        if result.returncode == 0:
            return result
        _run(["sleep", str(ATTEMPT_SLEEP_SECONDS)], capture=True)
        result = _install_attempt(install, name, version)
    return result


def _wait_for_specs(pip: str, specs: tuple[str, ...]) -> tuple[bool, str]:
    """Re-probe the named specs until the index offers them.

    Returns (propagating, stderr). A not-found report is "not published yet", so the
    probe waits; two identical reports of any other shape mean the bytes are broken.
    """
    downloads = Path(tempfile.mkdtemp(prefix="crawlutron-probe-"))
    try:
        return _probe_until_offered(pip, specs, downloads)
    finally:
        shutil.rmtree(downloads, ignore_errors=True)


def _probe_until_offered(pip: str, specs: tuple[str, ...], downloads: Path) -> tuple[bool, str]:
    """The probe loop, with one scratch directory the caller removes afterwards."""
    stderr = ""
    previous = ""
    for attempt in range(DEP_WAIT_PROBES):
        if attempt:
            _run(["sleep", str(DEP_WAIT_SLEEP_SECONDS)], capture=True)
        probe = _run(
            [pip, "download", "--no-deps", "--no-cache-dir", "-d", str(downloads), *specs],
            capture=True,
            timeout=INSTALL_CALL_TIMEOUT_SECONDS,
        )
        if probe.returncode == 0:
            print(
                f"::notice::the index began offering {', '.join(specs)} "
                f"after {attempt + 1} probe(s); retrying the install"
            )
            return True, ""
        stderr = probe.stderr
        if _pip_requirement_specs(stderr):
            previous = ""
            continue
        if _one_line(stderr) == previous:
            return False, stderr
        previous = _one_line(stderr)
    return bool(_pip_requirement_specs(stderr)), stderr


def _fail_propagating(name: str, version: str, specs: tuple[str, ...]) -> None:
    print(
        f"::error::{name}=={version} not resolvable yet: the index never offered "
        f"{', '.join(specs)} within the propagation wait",
        file=sys.stderr,
    )
    sys.exit(3)


def _fail_timed_out(name: str, version: str, result: subprocess.CompletedProcess[str]) -> None:
    print(
        f"::error::{name}=={version} install timed out after {INSTALL_ATTEMPTS} attempts "
        f"of {INSTALL_CALL_TIMEOUT_SECONDS}s each; not a propagation delay: {_one_line(result.stderr)}",
        file=sys.stderr,
    )
    sys.exit(3)


def _install_with_retry(pip: str, name: str, version: str) -> None:
    result = _install_window(pip, name, version)
    if result.returncode == 0:
        return
    if timed_out(result):
        _fail_timed_out(name, version, result)

    specs = _pip_requirement_specs(result.stderr)
    if not specs:
        print(
            f"::error::{name}=={version} failed {INSTALL_ATTEMPTS} install attempts "
            f"with no missing-distribution report; not a propagation delay: "
            f"{_one_line(result.stderr)}",
            file=sys.stderr,
        )
        sys.exit(3)

    propagating, probe_stderr = _wait_for_specs(pip, specs)
    if not propagating:
        print(
            f"::error::{name}=={version} every probe for {', '.join(specs)} failed "
            f"with no not-found report; not a propagation delay: {_one_line(probe_stderr)}",
            file=sys.stderr,
        )
        sys.exit(3)

    final = _install_window(pip, name, version)
    if final.returncode == 0:
        return
    if timed_out(final):
        _fail_timed_out(name, version, final)
    still_missing = _pip_requirement_specs(final.stderr)
    if still_missing:
        _fail_propagating(name, version, still_missing)
    print(
        f"::error::{name}=={version} the index offered {', '.join(specs)} "
        f"but the install still failed; not a propagation delay: {_one_line(final.stderr)}",
        file=sys.stderr,
    )
    sys.exit(3)


def _pip_check(pip: str) -> None:
    pip_check = _run([pip, "check"], capture=True, timeout=INSTALL_CALL_TIMEOUT_SECONDS)
    if pip_check.returncode != 0:
        print(f"pip check failed: {_one_line(pip_check.stderr)}", file=sys.stderr)
        sys.exit(4)


def _import_members(python: str, base: Path = REPO_ROOT) -> None:
    """Import every package the workspace members ship, derived from their own manifests."""
    for pkg in member_import_names(base):
        import_result = _run(
            [python, "-c", f"import {pkg}"],
            capture=True,
            timeout=INSTALL_CALL_TIMEOUT_SECONDS,
        )
        if import_result.returncode != 0:
            print(f"Import failed for {pkg}: {import_result.stderr}", file=sys.stderr)
            sys.exit(4)


def main() -> int:
    name, version = _validate_env()
    probe_dir = Path(tempfile.mkdtemp(prefix="crawlutron-probe-"))

    try:
        pip, python = _create_venv(probe_dir)
        _install_with_retry(pip, name, version)
        _pip_check(pip)

        if name == "crawlutron":
            _import_members(python)
    finally:
        shutil.rmtree(probe_dir, ignore_errors=True)

    print(f"Package {name}=={version} installed and verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
