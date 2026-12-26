"""The render probe's font census: what it refuses, and what it reports."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

import pytest

from scripts import browser_render_smoke


def _bundle(tmp_path: Path, groups: dict[str, int], *, groups_json: bool = True) -> Path:
    """Build a camoucat-shaped bundle tree carrying the named font groups."""
    official = tmp_path / "bundle" / "browsers" / "official" / "build"
    fonts = official / "fonts"
    for name, faces in groups.items():
        (fonts / name).mkdir(parents=True)
        for index in range(faces):
            (fonts / name / f"face{index}.ttf").write_bytes(b"face")
    if groups_json:
        (fonts / "groups.json").write_text('{"linux": []}')
    return official


def _staged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    groups: dict[str, int],
    *,
    groups_json: bool = True,
    cached: bool = True,
) -> Path:
    """Point the probe at a temp bundle and a temp cache, so no row reads the host."""
    official = _bundle(tmp_path, groups, groups_json=groups_json)
    cachedir = tmp_path / "cache"
    if cached:
        (cachedir / "fontconfig").mkdir(parents=True)
        (cachedir / "fontconfig" / "fonts.conf").write_text("<fontconfig/>")
    monkeypatch.setattr(browser_render_smoke, "_bundle_fonts_dir", lambda: official / "fonts")
    monkeypatch.setattr(browser_render_smoke, "_cache_home", lambda: cachedir)
    return official / "fonts"


def _every_linux_group() -> dict[str, int]:
    return {name: 2 for name in sorted(browser_render_smoke.LINUX_GROUPS)}


def test_a_face_from_another_os_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the linux-only-set mutant: a group no linux identity reads reds the probe."""
    foreign = sorted(browser_render_smoke.OTHER_OS_GROUPS)[0]
    _staged(monkeypatch, tmp_path, {**_every_linux_group(), foreign: 1})

    with pytest.raises(RuntimeError, match="no linux identity reads"):
        browser_render_smoke._check_fonts()


def test_an_unrelated_directory_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the anything-goes mutant: a directory that is neither a group nor a family reds."""
    _staged(monkeypatch, tmp_path, {**_every_linux_group(), "Stray": 1})

    with pytest.raises(RuntimeError, match="unexpected font directories"):
        browser_render_smoke._check_fonts()


def test_a_missing_linux_group_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the lenient-subset mutant: dropping one linux group reds the probe."""
    groups = _every_linux_group()
    dropped = sorted(groups)[0]
    del groups[dropped]
    _staged(monkeypatch, tmp_path, groups)

    with pytest.raises(RuntimeError, match="lacks groups"):
        browser_render_smoke._check_fonts()


def test_an_empty_group_and_a_missing_groups_file_are_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the presence-only mutant: a group with no faces proves the bundle unreadable."""
    groups = _every_linux_group()
    emptied = sorted(groups)[-1]
    groups[emptied] = 0
    _staged(monkeypatch, tmp_path, groups)

    with pytest.raises(RuntimeError, match="carry no faces"):
        browser_render_smoke._check_fonts()

    _staged(monkeypatch, tmp_path / "second", _every_linux_group(), groups_json=False)
    with pytest.raises(RuntimeError, match="no groups.json"):
        browser_render_smoke._check_fonts()


def test_a_launch_that_wrote_no_fontconfig_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the cache-unchecked mutant: the P0 was a cache the launch could not write."""
    _staged(monkeypatch, tmp_path, _every_linux_group(), cached=False)

    with pytest.raises(RuntimeError, match="wrote no runtime fontconfig"):
        browser_render_smoke._check_fonts()


def test_the_report_counts_the_faces_the_bundle_carries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the group-count and ignore-shared-families mutants: Inter's faces count too."""
    groups = {**_every_linux_group(), "Inter": 9}
    _staged(monkeypatch, tmp_path, groups)

    report = browser_render_smoke._check_fonts()

    assert report.startswith(f"{sum(_every_linux_group().values()) + 9} linux font face(s)")
    assert "runtime fontconfig present" in report


def test_the_cache_home_is_camoucat_under_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills a stale camoufox cache path: the launch writes under ~/.cache/camoucat."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    assert browser_render_smoke._cache_home() == tmp_path / ".cache" / "camoucat"


def test_render_launches_camoucat_with_the_linux_smoke_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kills a stale camoufox import/option: the smoke drives AsyncCamoucat."""
    seen: dict[str, object] = {}

    class _Page:
        async def goto(self, url: str) -> None:
            seen["url"] = url

        async def title(self) -> str:
            return "smoke"

    class _Browser:
        def is_connected(self) -> bool:
            return True

        async def __aenter__(self) -> _Browser:
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

        async def new_page(self) -> _Page:
            return _Page()

    def _factory(**kwargs: object) -> _Browser:
        seen.update(kwargs)
        return _Browser()

    fake_api = types.ModuleType("camoucat.async_api")
    fake_api.__dict__["AsyncCamoucat"] = _factory
    monkeypatch.setitem(sys.modules, "camoucat.async_api", fake_api)

    assert asyncio.run(browser_render_smoke._render()) == "smoke"
    assert seen == {
        "headless": True,
        "humanize": True,
        "i_know_what_im_doing": True,
        "url": "data:text/html,<title>smoke</title><p>rendered</p>",
    }
