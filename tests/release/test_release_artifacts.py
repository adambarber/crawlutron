"""Behavioral tests for scripts/release/release_artifacts.py."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.release._script_loader import load_script
from tests.release._test_base import _make_script_runner
from utils.paths import file_bytes

_run_script = _make_script_runner("release_artifacts.py")

# sha256 of the exact fixture bytes the checksum tests write.
_WHEEL_SHA256 = "9ceb18f15662bb87e54af2f5953c0484d2ef76f5444d87913360b9ef87d7296d"
_SDIST_SHA256 = "3493dfe12f9879d916893954eb5c64591ab724bd752d2d79a7b55e15b2417239"


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    return dist


def test_missing_tag_is_error() -> None:
    """Missing TAG → exit 2."""
    result = _run_script({"GH_TOKEN": "dummy"})
    assert result.returncode == 2
    assert "TAG environment variable is required" in result.stderr


def test_missing_gh_token_is_error() -> None:
    """Missing GH_TOKEN → exit 2."""
    result = _run_script({"TAG": "crawlutron-v0.5.2"})
    assert result.returncode == 2
    assert "GH_TOKEN environment variable is required" in result.stderr


def test_missing_dist_dir_is_exit_3(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No dist/ directory refuses collection regardless of the host tree."""
    module = load_script("release_artifacts")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    with pytest.raises(SystemExit) as exc:
        module._collect_files()
    assert exc.value.code == 3
    assert "no dist/ directory found" in capsys.readouterr().err


def _digest(name: str) -> str:
    return _WHEEL_SHA256 if name.endswith(".whl") else _SDIST_SHA256


@pytest.mark.parametrize(
    "names",
    [
        ("aaa-1.0.tar.gz", "zzz-1.0-py3-none-any.whl"),
        ("aaa-1.0-py3-none-any.whl", "zzz-1.0.tar.gz"),
    ],
)
def test_checksums_are_the_exact_sha256_of_each_artifact_sorted_by_name(
    names: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SHA256SUMS pairs each artifact with its sha256, in name order."""
    module = load_script("release_artifacts")
    dist = _dist(tmp_path)
    for name in names:
        (dist / name).write_bytes(b"wheel-bytes" if name.endswith(".whl") else b"sdist-bytes")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    module._build_checksums()

    expected = "".join(f"{_digest(name)}  {name}\n" for name in sorted(names))
    assert file_bytes(dist / "SHA256SUMS") == expected.encode()


def test_artifact_names_are_escaped_like_sha256sum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A backslash in a name is doubled and the line is flagged with a leading backslash."""
    module = load_script("release_artifacts")
    dist = _dist(tmp_path)
    (dist / "evil\\name.whl").write_bytes(b"wheel-bytes")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    module._build_checksums()

    assert file_bytes(dist / "SHA256SUMS") == f"\\{_WHEEL_SHA256}  evil\\\\name.whl\n".encode()


def test_a_surrogate_artifact_name_is_refused() -> None:
    """os.fsdecode can yield surrogates no UTF-8 file can carry; the name guard refuses them."""
    module = load_script("release_artifacts")
    with pytest.raises(UnicodeEncodeError):
        module._escaped_name(os.fsdecode(b"bad-\xff.whl"))


def test_a_non_ascii_name_refuses_with_exit_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A name the checksum line cannot carry refuses through the exit-3 contract."""
    module = load_script("release_artifacts")
    monkeypatch.setattr(
        module, "files_matching", lambda root, *patterns: (Path(os.fsdecode(b"bad-\xff.whl")),)
    )
    monkeypatch.setattr(module, "file_bytes", lambda path: b"wheel-bytes")
    with pytest.raises(SystemExit) as exc:
        module._build_checksums()
    assert exc.value.code == 3
    assert "Checksum generation failed" in capsys.readouterr().err


def test_an_empty_dist_writes_an_empty_checksum_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """nullglob semantics: no artifacts means no lines, never a literal glob."""
    module = load_script("release_artifacts")
    dist = _dist(tmp_path)
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    module._build_checksums()

    assert file_bytes(dist / "SHA256SUMS") == b""


def test_a_missing_dist_is_a_checksum_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """No dist/ directory refuses with exit 3 instead of a traceback."""
    module = load_script("release_artifacts")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    with pytest.raises(SystemExit) as exc:
        module._build_checksums()

    assert exc.value.code == 3
    assert "Checksum generation failed" in capsys.readouterr().err


def test_a_directory_masquerading_as_an_artifact_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A *.whl directory cannot be hashed; the failure is exit 3, not a traceback."""
    module = load_script("release_artifacts")
    dist = _dist(tmp_path)
    (dist / "fake.whl").mkdir()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    with pytest.raises(SystemExit) as exc:
        module._build_checksums()

    assert exc.value.code == 3
    assert "Checksum generation failed" in capsys.readouterr().err


def test_only_wheel_and_sdist_names_are_hashed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Other names are ignored, and a space in a matched name is preserved."""
    module = load_script("release_artifacts")
    dist = _dist(tmp_path)
    (dist / "my pkg-1.0.whl").write_bytes(b"wheel-bytes")
    (dist / "notes.zip").write_bytes(b"not-an-artifact")
    (dist / "UPPER.WHL").write_bytes(b"wrong-case")
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)

    module._build_checksums()

    assert file_bytes(dist / "SHA256SUMS") == f"{_WHEEL_SHA256}  my pkg-1.0.whl\n".encode()


def test_collects_wheel_sdist_and_checksum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Upload set is the wheel, sdist and SHA256SUMS in name order, sharing the checksum walk."""
    module = load_script("release_artifacts")
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("zzz.whl", "aaa.tar.gz", "SHA256SUMS"):
        (dist / name).touch()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    files = module._collect_files()
    assert [Path(name).name for name in files] == ["aaa.tar.gz", "zzz.whl", "SHA256SUMS"]


def test_no_wheel_fails_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An empty dist/ cannot produce an empty release."""
    module = load_script("release_artifacts")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "SHA256SUMS").touch()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    with pytest.raises(SystemExit) as exc:
        module._collect_files()
    assert exc.value.code == 3
    assert "no wheel or sdist found" in capsys.readouterr().err


def test_missing_checksum_file_fails_collection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A wheel without SHA256SUMS refuses instead of uploading an unverifiable set."""
    module = load_script("release_artifacts")
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "pkg.whl").touch()
    monkeypatch.setattr(module, "REPO_ROOT", tmp_path)
    with pytest.raises(SystemExit) as exc:
        module._collect_files()
    assert exc.value.code == 3
    assert "SHA256SUMS not found" in capsys.readouterr().err


def test_main_uploads_the_collected_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """main() passes the collected artifacts to the shared upload chokepoint."""
    module = load_script("release_artifacts")
    monkeypatch.setenv("TAG", "crawlutron-v1.0.0")
    monkeypatch.setenv("GH_TOKEN", "dummy")
    monkeypatch.setattr(module, "_build_checksums", lambda: None)
    monkeypatch.setattr(module, "_collect_files", lambda: ["dist/pkg.whl", "dist/SHA256SUMS"])
    uploads: list[list[str]] = []

    def capture_upload(tag: str, token: str, files: list[str], error: str) -> None:
        uploads.append(files)

    monkeypatch.setattr(module, "_gh_release_upload", capture_upload)
    assert module.main() == 0
    assert uploads == [["dist/pkg.whl", "dist/SHA256SUMS"]]
