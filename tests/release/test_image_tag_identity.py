"""Runtime identity guard: the image build must start from the release tag's tree."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from tests.release._scratch_repo import annotated_tag, commit, head_commit, stand_up, tag, write
from tests.release._script_loader import load_script

VERSION = "1.0.0"
TAG = "crawlutron-v1.0.0"


def _repo_with_tag(tmp_path: Path) -> tuple[Path, str]:
    root = stand_up(tmp_path / "repo")
    tag(root, TAG)
    return root, head_commit(root)


def _diverged_repo(tmp_path: Path) -> tuple[Path, str, str]:
    root, tagged_sha = _repo_with_tag(tmp_path)
    write(root / "later.txt", "later\n")
    commit(root, "later commit")
    checkout_sha = head_commit(root)
    assert tagged_sha != checkout_sha
    return root, tagged_sha, checkout_sha


def _refusal(call: Callable[[], object], capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    with pytest.raises(SystemExit) as refusal:
        call()
    code = refusal.value.code
    assert isinstance(code, int)
    return code, capsys.readouterr().err


def _identity_refusal(root: Path, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    image = load_script("image")
    return _refusal(lambda: image._assert_checkout_matches_tag(VERSION, root), capsys)


@pytest.mark.parametrize("tag_kind", ["lightweight", "annotated"])
def test_a_checkout_whose_commit_is_the_tag_peel_stays_quiet(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], tag_kind: str
) -> None:
    """The correct tag checkout passes for both lightweight and annotated tags."""
    root = stand_up(tmp_path / "repo")
    (tag if tag_kind == "lightweight" else annotated_tag)(root, TAG)
    image = load_script("image")
    image._assert_checkout_matches_tag(VERSION, root)
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_checkout_commit_other_than_the_tag_peel_refuses_printing_both_shas(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A later commit than the tag refuses and prints both the peel and the checkout."""
    root, tagged_sha, checkout_sha = _diverged_repo(tmp_path)

    code, err = _identity_refusal(root, capsys)

    assert code == 4
    assert f"tag {TAG} peels to {tagged_sha}, checkout is {checkout_sha}" in err


def test_an_unresolvable_tag_has_its_own_wording_never_the_mismatch_phrase(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing tag is refused with a distinct message, not the peel-mismatch text."""
    root = stand_up(tmp_path / "repo")
    checkout_sha = head_commit(root)

    code, err = _identity_refusal(root, capsys)

    assert code == 4
    assert TAG in err and checkout_sha in err
    assert "peels to" not in err
    assert "does not resolve" in err


def test_main_refuses_before_the_first_build_when_the_checkout_is_not_the_peel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pre-build assertion runs before the first docker buildx build."""
    root, tagged_sha, checkout_sha = _diverged_repo(tmp_path)
    image = load_script("image")
    monkeypatch.setattr(image, "REPO_ROOT", root)
    monkeypatch.setattr(image, "_validate_env", lambda: (VERSION, "owner"))
    calls: list[str] = []
    monkeypatch.setattr(image, "_docker_login", lambda *_: calls.append("login"))
    monkeypatch.setattr(image, "_build_image", lambda *_: calls.append("build"))

    code, err = _refusal(image.main, capsys)

    assert code == 4
    assert f"tag {TAG} peels to {tagged_sha}, checkout is {checkout_sha}" in err
    assert "build" not in calls
