"""Behavioral tests for scripts/release/publication_predicate.py."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tests.release._script_loader import load_script
from utils.paths import file_bytes


def _assets(tmp_path: Path) -> Path:
    directory = tmp_path / "assets"
    directory.mkdir()
    (directory / "sbom.cdx.json").write_bytes(b'{"bomFormat":"CycloneDX"}')
    (directory / "SHA256SUMS").write_bytes(b"ignored-because-it-is-an-asset-here\n")
    return directory


def test_assets_are_captured_in_name_order_with_their_real_digests(tmp_path: Path) -> None:
    """Every downloaded file is a subject, keyed by the digest of its bytes."""
    module = load_script("publication_predicate")
    assets = module.assets_in(_assets(tmp_path))

    assert list(assets) == ["SHA256SUMS", "sbom.cdx.json"]
    assert assets["sbom.cdx.json"] == hashlib.sha256(b'{"bomFormat":"CycloneDX"}').hexdigest()


def test_a_nested_file_is_not_a_subject(tmp_path: Path) -> None:
    """``gh release download`` writes one flat directory; a directory is never a subject."""
    module = load_script("publication_predicate")
    directory = _assets(tmp_path)
    (directory / "nested").mkdir()
    (directory / "nested" / "deep.txt").write_text("deep")

    assert "nested" not in module.assets_in(directory)
    assert "deep.txt" not in module.assets_in(directory)


def test_checksum_text_is_the_form_attest_parses(tmp_path: Path) -> None:
    """``actions/attest`` reads sha256sum output: digest, two spaces, name."""
    module = load_script("publication_predicate")
    assets = module.assets_in(_assets(tmp_path))

    first = module.checksum_text(assets).splitlines()[0]

    assert first == f"{assets['SHA256SUMS']}  SHA256SUMS"
    assert module.checksum_text(assets).endswith("\n")


def test_an_empty_asset_directory_refuses_with_exit_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Attesting a release with no assets would publish a statement about nothing."""
    module = load_script("publication_predicate")
    empty = tmp_path / "empty"
    empty.mkdir()

    with pytest.raises(SystemExit) as exc:
        module.assets_in(empty)

    assert exc.value.code == 3
    assert "no assets to attest" in capsys.readouterr().err


def test_a_missing_directory_refuses_with_exit_3(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A download that never ran is refused rather than described as one asset-less release."""
    module = load_script("publication_predicate")

    with pytest.raises(SystemExit) as exc:
        module.assets_in(tmp_path / "absent")

    assert exc.value.code == 3
    assert "no asset directory" in capsys.readouterr().err


def test_the_predicate_states_the_publication_claim_not_a_build(tmp_path: Path) -> None:
    """Provenance would be false here, so the predicate says what actually happened."""
    module = load_script("publication_predicate")
    assets = module.assets_in(_assets(tmp_path))

    document = module.predicate(
        tag="crawlutron-v0.6.2",
        repository="adambarber/crawlutron",
        assets=assets,
        run="https://github.com/adambarber/crawlutron/actions/runs/1",
        commit="b0c809d3",
        workflow="Release backfill",
    )

    # Pinned as a literal: comparing against the module's own CLAIM would move
    # both sides together and could never red a claim mutation.
    assert document["claim"] == (
        "these asset digests were read from the named release by the named run; nothing was rebuilt"
    )
    assert document["releaseUrl"] == "https://github.com/adambarber/crawlutron/releases/tag/crawlutron-v0.6.2"
    attested_by = document["attestedBy"]
    assert isinstance(attested_by, dict)
    assert attested_by["run"].endswith("/actions/runs/1")
    assert attested_by["commit"] == "b0c809d3"


def test_main_writes_both_artifacts_the_attest_step_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The workflow hands these two paths to ``actions/attest``; both must exist and parse."""
    module = load_script("publication_predicate")
    directory = _assets(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("TAG", "crawlutron-v0.6.2")
    monkeypatch.setenv("ASSETS", str(directory))
    monkeypatch.setenv("OUT", str(out))
    monkeypatch.setenv("GITHUB_REPOSITORY", "adambarber/crawlutron")
    monkeypatch.setenv("RUN_URL", "https://github.com/adambarber/crawlutron/actions/runs/7")
    monkeypatch.setenv("GITHUB_SHA", "b0c809d3")
    monkeypatch.setenv("GITHUB_WORKFLOW", "Release backfill")

    assert module.main() == 0

    subjects = file_bytes(out / "subjects.sha256").decode()
    assert subjects.startswith(hashlib.sha256(b"ignored-because-it-is-an-asset-here\n").hexdigest())
    document = json.loads(file_bytes(out / "predicate.json"))
    assert document["release"] == "crawlutron-v0.6.2"
    assert [asset["name"] for asset in document["assets"]] == ["SHA256SUMS", "sbom.cdx.json"]


def _base_predicate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAG", "crawlutron-v0.6.2")
    monkeypatch.setenv("ASSETS", "assets")
    monkeypatch.setenv("OUT", "out")


def test_a_missing_run_url_refuses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without the run URL the predicate cannot name its attester, so it refuses."""
    module = load_script("publication_predicate")
    _base_predicate_env(monkeypatch)
    monkeypatch.delenv("RUN_URL", raising=False)

    assert module.main() == 2
    assert "RUN_URL is required" in capsys.readouterr().err


@pytest.mark.parametrize("absent", ["GITHUB_SHA", "GITHUB_WORKFLOW"])
def test_an_unnamed_attester_refuses(
    absent: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the empty-string mutant: a blank commit or workflow attests nothing."""
    module = load_script("publication_predicate")
    _base_predicate_env(monkeypatch)
    monkeypatch.setenv("RUN_URL", "https://github.com/adambarber/crawlutron/actions/runs/7")
    monkeypatch.setenv("GITHUB_SHA", "b0c809d3")
    monkeypatch.setenv("GITHUB_WORKFLOW", "Release backfill")
    monkeypatch.delenv(absent, raising=False)

    assert module.main() == 2
    assert absent in capsys.readouterr().err
