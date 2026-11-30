"""Behavioral tests for the shared release helpers."""

from __future__ import annotations

import re

import pytest

from tests._manifest_contract import twine_dev_pin
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script

_UVX_TWINE = re.compile(r"uvx[ \"',]*twine")

TWINE_CALL_SITES = (
    REPO_ROOT / "scripts" / "release" / "build_assert.py",
    REPO_ROOT / "scripts" / "release" / "validate_all.py",
    REPO_ROOT / ".github" / "workflows" / "packaging.yml",
    REPO_ROOT / ".github" / "workflows" / "ci.yml",
)


def test_gh_upload_passes_clobber_and_token(monkeypatch: pytest.MonkeyPatch) -> None:
    common = load_script("_common")
    run = FakeRun()
    monkeypatch.setattr(common, "_run", run)

    common._gh_release_upload("pkg-v1", "secret-token", ["a.whl"], "Upload failed")

    assert run.commands == [["gh", "release", "upload", "pkg-v1", "a.whl", "--clobber"]]
    assert run.environments[0] is not None
    assert run.environments[0]["GH_TOKEN"] == "secret-token"


def test_failed_gh_upload_exits_four(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    common = load_script("_common")
    monkeypatch.setattr(common, "_run", FakeRun(returncode=1, stderr="denied"))

    with pytest.raises(SystemExit) as refusal:
        common._gh_release_upload("pkg-v1", "token", [], "SBOM upload failed")

    assert refusal.value.code == 4
    assert "SBOM upload failed: denied" in capsys.readouterr().err


def test_twine_pin_derives_from_manifest_and_matches_installed() -> None:
    """The twine pin is derived from the manifest (no second literal) and the
    installed twine equals it; release-time uvx fetching is stopped."""
    pin = twine_dev_pin()  # manifest authority
    assert pin.startswith("twine==")
    _, version = pin.split("==", 1)

    import importlib.metadata

    installed = importlib.metadata.version("twine")
    assert installed == version, f"installed twine {installed} does not match manifest pin {pin}"


def test_no_call_site_uses_unpinned_uvx_twine() -> None:
    """Every executable twine check routes through the pinned TWINE door, never
    `uvx twine` (which would fetch an unpinned tool at release time)."""
    for path in TWINE_CALL_SITES:
        source = read_file_text(path)
        # Banned: uvx used to invoke twine on one line (argv ["uvx", "twine", ...] or
        # shell `uvx twine ...`). A comment mentioning uvx alone is fine.
        for lineno, line in enumerate(source.splitlines(), 1):
            assert not _UVX_TWINE.search(line), (
                f"{path}:{lineno} still fetches unpinned twine via uvx: {line!r}"
            )
        # The pinned door must be present where twine check is invoked.
        if "twine check --strict" in source:
            assert "TWINE" in source or "uv run --extra dev twine" in source, (
                f"{path} invokes twine check without the pinned TWINE door"
            )
