"""Shared helpers for pin freshness and bump tests.

Kept here (not in a sibling test module) so both test_pin_freshness.py and
test_pin_bump.py can import without violating the support-surface rule.
"""

from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

import pytest

from tests._walk_primitives import read_file_text

_SHA_A = "a" * 40
_SHA_B = "b" * 40
_NEW_SHA = "c" * 40


def _registry_text() -> str:
    return (
        "[actions]\n"
        f'"owner/stale" = {{ version = "1.0.0", sha = "{_SHA_A}" }}\n'
        f'"owner/current" = {{ version = "2.0.0", sha = "{_SHA_B}" }}\n'
        "\n[buildkit]\n"
        'version = "v1.0.0"\n'
        f'tag_object = "{_SHA_A}"\n'
        f'commit = "{_SHA_A}"\n'
        f'tree = "{_SHA_A}"\n'
        "\n[outdated_waivers]\n"
    )


def _install_gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mapping: dict[str, object]) -> Path:
    bin_dir = tmp_path / "gh-bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "gh-routes.log"
    log.write_text("", encoding="utf-8")
    lines = [
        "#!/bin/sh",
        f"printf '%s\\n' \"$2\" >> {shlex.quote(str(log))}",
        'case "$2" in',
    ]
    for endpoint, payload in mapping.items():
        rendered = json.dumps(payload)
        lines.append(f"  {shlex.quote(endpoint)}) printf '%s' {shlex.quote(rendered)} ;;")
    lines.extend(["  *) printf 'unexpected gh endpoint: %s\\n' \"$2\" >&2; exit 1 ;;", "esac"])
    executable = bin_dir / "gh"
    executable.write_text("\n".join(lines) + "\n", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return log


def _routes(log: Path) -> list[str]:
    return read_file_text(log).splitlines()
