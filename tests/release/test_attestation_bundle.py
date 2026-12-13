"""Behavioral tests for scripts/release/attestation_bundle.py."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.release._script_loader import load_script
from utils.paths import file_bytes


def _bundle(tmp_path: Path, payload: bytes = b'{"mediaType":"application/vnd.in-toto+json"}\n') -> Path:
    source = tmp_path / "generated.jsonl"
    source.write_bytes(payload)
    return source


def test_the_asset_is_named_after_the_tag_with_the_detected_suffix() -> None:
    """The label cannot rename an asset, so the file must carry the tag itself."""
    module = load_script("attestation_bundle")
    assert module.bundle_name("crawlutron-v0.6.2") == "crawlutron-v0.6.2.intoto.jsonl"


def test_staging_copies_the_bundle_bytes_unchanged(tmp_path: Path) -> None:
    """The uploaded asset is the generated statement, byte for byte."""
    module = load_script("attestation_bundle")
    source = _bundle(tmp_path)

    staged = module.stage_bundle(source, tmp_path / "dist" / "bundle.intoto.jsonl")

    assert file_bytes(staged) == file_bytes(source)
    assert staged.parent.is_dir()


def test_a_missing_bundle_refuses_with_exit_3(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A run whose attest step produced nothing must not upload an empty name."""
    module = load_script("attestation_bundle")
    with pytest.raises(SystemExit) as exc:
        module.stage_bundle(tmp_path / "absent.jsonl", tmp_path / "out.jsonl")
    assert exc.value.code == 3
    assert "no attestation bundle" in capsys.readouterr().err


def test_an_empty_bundle_refuses_with_exit_3(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A zero-byte statement attests nothing and must not be uploaded as if it did."""
    module = load_script("attestation_bundle")
    with pytest.raises(SystemExit) as exc:
        module.stage_bundle(_bundle(tmp_path, b""), tmp_path / "out.jsonl")
    assert exc.value.code == 3
    assert "staged attestation bundle" in capsys.readouterr().err


def test_main_stages_then_uploads_the_named_asset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The upload names the tag and the staged file, through the one upload door."""
    module = load_script("attestation_bundle")
    source = _bundle(tmp_path)
    monkeypatch.setenv("TAG", "crawlutron-v0.6.2")
    monkeypatch.setenv("GH_TOKEN", "dummy")
    monkeypatch.setenv("BUNDLE", str(source))
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    uploads: list[tuple[str, str, list[str]]] = []

    def capture_upload(tag: str, token: str, files: list[str], error: str) -> None:
        uploads.append((tag, token, files))

    monkeypatch.setattr(module, "_gh_release_upload", capture_upload)

    assert module.main() == 0
    assert uploads == [
        (
            "crawlutron-v0.6.2",
            "dummy",
            [str(tmp_path / "dist" / "crawlutron-v0.6.2.intoto.jsonl")],
        )
    ]


def test_missing_bundle_variable_is_exit_2(monkeypatch: pytest.MonkeyPatch) -> None:
    """The attest step's output is required; its absence is a configuration error."""
    module = load_script("attestation_bundle")
    monkeypatch.setenv("TAG", "crawlutron-v0.6.2")
    monkeypatch.setenv("GH_TOKEN", "dummy")
    monkeypatch.delenv("BUNDLE", raising=False)
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2
