"""The render probe's font census: what it refuses, and what it reports."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts import browser_render_smoke


def _bundle(tmp_path: Path, groups: dict[str, int], *, groups_json: bool = True) -> Path:
    """Build a camoufox-shaped bundle tree carrying the named font groups."""
    official = tmp_path / "bundle" / "browsers" / "official" / "build"
    fonts = official / "fonts"
    for name, faces in groups.items():
        (fonts / name).mkdir(parents=True)
        for index in range(faces):
            (fonts / name / f"face{index}.ttf").write_bytes(b"face")
    if groups_json:
        (fonts / "groups.json").write_text('{"linux": []}')
    return official


def _every_linux_group() -> dict[str, int]:
    return {name: 2 for name in sorted(browser_render_smoke.LINUX_GROUPS)}


def test_a_face_from_another_os_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the linux-only-set mutant: a group no linux identity reads reds the probe."""
    foreign = sorted(browser_render_smoke.OTHER_OS_GROUPS)[0]
    official = _bundle(tmp_path, {**_every_linux_group(), foreign: 1})
    monkeypatch.setattr(browser_render_smoke, "_bundle_fonts_dir", lambda: official / "fonts")

    with pytest.raises(RuntimeError, match="no linux identity reads"):
        browser_render_smoke._check_fonts()


def test_a_missing_linux_group_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the lenient-subset mutant: dropping one linux group reds the probe."""
    groups = _every_linux_group()
    dropped = sorted(groups)[0]
    del groups[dropped]
    official = _bundle(tmp_path, groups)
    monkeypatch.setattr(browser_render_smoke, "_bundle_fonts_dir", lambda: official / "fonts")

    with pytest.raises(RuntimeError, match="lacks groups"):
        browser_render_smoke._check_fonts()


def test_an_empty_group_and_a_missing_groups_file_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the presence-only mutant: a group with no faces proves the bundle unreadable."""
    groups = _every_linux_group()
    emptied = sorted(groups)[-1]
    groups[emptied] = 0
    official = _bundle(tmp_path, groups)
    monkeypatch.setattr(browser_render_smoke, "_bundle_fonts_dir", lambda: official / "fonts")

    with pytest.raises(RuntimeError, match="carry no faces"):
        browser_render_smoke._check_fonts()

    (official / "fonts" / "groups.json").unlink()
    (official / "fonts" / emptied).rmdir()
    (official / "fonts" / emptied).mkdir()
    (official / "fonts" / emptied / "face0.ttf").write_bytes(b"face")
    with pytest.raises(RuntimeError, match="no groups.json"):
        browser_render_smoke._check_fonts()


def test_the_report_counts_only_the_groups_linux_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the count-every-directory mutant: a shared family is not a linux group."""
    official = _bundle(tmp_path, {**_every_linux_group(), "Inter": 1})
    cached = tmp_path / "cache" / "fontconfig"
    cached.mkdir(parents=True)
    (cached / "fonts.conf").write_text("<fontconfig/>")
    monkeypatch.setattr(browser_render_smoke, "_bundle_fonts_dir", lambda: official / "fonts")
    monkeypatch.setattr(browser_render_smoke, "_cache_home", lambda: tmp_path / "cache")

    report = browser_render_smoke._check_fonts()

    assert report.startswith(f"{len(browser_render_smoke.LINUX_GROUPS)} ")
    assert "runtime fontconfig present" in report
