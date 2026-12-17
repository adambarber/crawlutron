"""The site build: deterministic output, relative links, scratch-only writes, and named refusals."""

from __future__ import annotations

import os
import pathlib
import sys
from collections.abc import Callable
from html.parser import HTMLParser
from urllib.parse import urljoin

import pytest

from scripts.site import build, placement, render
from scripts.walk_primitives import files_on_disk, read_file_text
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.site.site_fixtures import site_root, write_asset, write_ledger, write_page
from utils.paths import file_bytes
from utils.site_model import RenderRefusal


class _Links(HTMLParser):
    """Collect every href and src attribute value from one built page."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del tag
        for name, value in attrs:
            if name in {"href", "src"} and value is not None:
                self.links.append(value)


def _snapshot(directory: pathlib.Path) -> dict[str, bytes]:
    """Every file under a built directory, keyed by relative path."""
    return {
        path.relative_to(directory).as_posix(): file_bytes(path) for path in files_on_disk(directory, "*")
    }


def _two_page_site(tmp_path: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path]:
    """A published index-plus-guide scratch site and its fresh output directory."""
    root = site_root(tmp_path / "tree")
    write_page(root, "guide.md", slug="guide", quadrant="how-to", order=1, title="Guide")
    write_ledger(root, ("site/index.md", "published"), ("site/guide.md", "published"))
    return root, tmp_path / "_site"


def _wide_site(tmp_path: pathlib.Path) -> pathlib.Path:
    """A published four-page scratch site spanning three quadrants."""
    root, _out = _two_page_site(tmp_path)
    write_page(root, "tutorial.md", slug="tutorial", quadrant="tutorials", order=1, title="Tutorial")
    write_page(root, "notes.md", slug="notes", quadrant="explanation", order=2, title="Notes")
    write_ledger(
        root,
        ("site/index.md", "published"),
        ("site/guide.md", "published"),
        ("site/tutorial.md", "published"),
        ("site/notes.md", "published"),
    )
    return root


def test_build_writes_every_page_and_asset_without_absolute_paths(tmp_path: pathlib.Path) -> None:
    """The control row: a classified site builds its page, stylesheet and second page."""
    root, out = _two_page_site(tmp_path)
    emitted = build.build_site(root, out)
    assert emitted == ("assets/site.css", "guide.html", "index.html")
    assert _snapshot(out)["assets/site.css"] == file_bytes(root / "site" / "assets" / "site.css")
    index_html = read_file_text(out / "index.html")
    guide_html = read_file_text(out / "guide.html")
    assert "<title>Home · crawlutron documentation</title>" in index_html
    assert '<h2 id="home">Home</h2>' in index_html
    assert index_html.count("<h1") == 1 and guide_html.count("<h1") == 1
    assert "Welcome." in index_html
    assert 'href="guide.html"' in index_html
    assert str(root) not in index_html and str(out) not in index_html


def test_build_twice_is_byte_identical(tmp_path: pathlib.Path) -> None:
    """Rebuilding the same tree produces the same file set and bytes."""
    root, out = _two_page_site(tmp_path)
    build.build_site(root, out)
    first = _snapshot(out)
    build.build_site(root, out)
    assert _snapshot(out) == first
    other = tmp_path / "_other"
    build.build_site(root, other)
    assert _snapshot(other) == first


def test_output_is_independent_of_pythonhashseed(tmp_path: pathlib.Path) -> None:
    """A fresh interpreter with another hash seed emits the same bytes for a four-page site."""
    root = _wide_site(tmp_path)
    outputs: list[dict[str, bytes]] = []
    code = (
        "import pathlib, sys; from scripts.site.build import build_site; "
        "build_site(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))"
    )
    for seed in ("1", "2"):
        out = tmp_path / f"_site_{seed}"
        result = run_cmd(
            [sys.executable, "-c", code, str(root), str(out)],
            cwd=REPO_ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed},
        )
        assert result.returncode == 0, result.stderr
        outputs.append(_snapshot(out))
        assert set(outputs[-1]) == {
            "assets/site.css",
            "guide.html",
            "index.html",
            "notes.html",
            "tutorial.html",
        }
    assert outputs[0] == outputs[1]


def test_stale_output_is_removed_on_rebuild(tmp_path: pathlib.Path) -> None:
    """A rebuild starts from an empty output directory, so vanished pages leave nothing behind."""
    root = site_root(tmp_path / "tree")
    out = tmp_path / "_site"
    (out / "assets").mkdir(parents=True)
    (out / "index.html").write_text("stale\n", encoding="utf-8")
    (out / "assets" / "old.css").write_text("old\n", encoding="utf-8")
    (out / "vanished.html").write_text("old\n", encoding="utf-8")
    emitted = build.build_site(root, out)
    assert not (out / "assets" / "old.css").exists()
    assert not (out / "vanished.html").exists()
    assert sorted(_snapshot(out)) == list(emitted)
    assert _snapshot(out)["index.html"] != b"stale\n"


def test_links_resolve_under_both_base_paths(tmp_path: pathlib.Path) -> None:
    """Every internal link is relative and resolves inside the output at /crawlutron/ and /."""
    root, out = _two_page_site(tmp_path)
    emitted = build.build_site(root, out)
    files = set(emitted)
    for page in ("index.html", "guide.html"):
        parser = _Links()
        parser.feed(read_file_text(out / page))
        assert parser.links
        for base in (render.BASE_PATH, "/"):
            origin = f"https://example.test{base}"
            for link in parser.links:
                if link.startswith("#"):
                    continue
                assert not link.startswith("/"), link
                resolved = urljoin(urljoin(origin, page), link)
                assert resolved.startswith(origin), (base, page, link, resolved)
                relative = resolved[len(origin) :]
                assert relative in files, (base, page, link, relative)


def _missing_asset_case(root: pathlib.Path) -> pathlib.Path:
    """A classified site whose required stylesheet is absent while another asset exists."""
    write_page(root, "index.md", slug="index", order=0, title="Home")
    write_asset(root, "logo.svg", "<svg/>\n")
    write_ledger(root, ("site/index.md", "published"))
    return root


def _missing_assets_dir_case(root: pathlib.Path) -> pathlib.Path:
    """A classified site whose site/assets directory is absent altogether."""
    write_page(root, "index.md", slug="index", order=0, title="Home")
    write_ledger(root, ("site/index.md", "published"))
    return root


def _unclassified_case(root: pathlib.Path) -> pathlib.Path:
    """A site page with no ledger row at all."""
    write_page(root, "index.md", slug="index", order=0, title="Home")
    write_asset(root)
    write_ledger(root, ("README.md", "published"))
    return root


def _internal_case(root: pathlib.Path) -> pathlib.Path:
    """A site page whose ledger row classifies it internal, not published."""
    write_page(root, "index.md", slug="index", order=0, title="Home")
    write_asset(root)
    write_ledger(root, ("site/index.md", "internal"))
    return root


def _collision_case(root: pathlib.Path) -> pathlib.Path:
    """Two pages whose output paths both resolve to index.html."""
    write_page(root, "index.md", slug="home", order=0, title="Home")
    write_page(root, "other.md", slug="index", order=1, title="Other")
    write_asset(root)
    write_ledger(root, ("site/index.md", "published"), ("site/other.md", "published"))
    return root


REFUSAL_CASES = (
    ("missing asset", _missing_asset_case, build.MISSING_ASSET),
    ("missing assets dir", _missing_assets_dir_case, build.MISSING_ASSET),
    ("unclassified page", _unclassified_case, build.UNCLASSIFIED_PAGE),
    ("internal page", _internal_case, build.UNCLASSIFIED_PAGE),
    ("output collision", _collision_case, build.OUTPUT_COLLISION),
)


@pytest.mark.parametrize(
    ("plant", "verdict"),
    [(plant, verdict) for _id, plant, verdict in REFUSAL_CASES],
    ids=[_id for _id, _plant, _verdict in REFUSAL_CASES],
)
def test_build_refuses_missing_assets_unclassified_pages_and_collisions(
    tmp_path: pathlib.Path,
    plant: Callable[[pathlib.Path], pathlib.Path],
    verdict: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each refusal raises its named verdict and exits with its own status, never a traceback."""
    root = plant(tmp_path / "tree")
    out = tmp_path / "_site"
    with pytest.raises(RenderRefusal) as refused:
        build.build_site(root, out)
    assert refused.value.verdict == verdict
    assert not (out / "index.html").exists()
    monkeypatch.setattr(build, "REPO_ROOT", root)
    monkeypatch.setattr(build, "OUTPUT", out)
    status = build.main([])
    printed = capsys.readouterr().out
    assert status == build.REFUSAL_STATUS[verdict]
    assert verdict in printed
    assert "Traceback" not in printed


def test_build_refuses_an_unsafe_output_directory(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An output outside the root and temp, or a misnamed root child, is refused untouched."""
    root, _out = _two_page_site(tmp_path)
    monkeypatch.setattr(build, "TEMP_ROOT", tmp_path / "empty-temp")
    for candidate in (tmp_path / "keep", root / "not-site"):
        candidate.mkdir(parents=True)
        marker = candidate / "marker.txt"
        marker.write_text("keep\n", encoding="utf-8")
        with pytest.raises(RenderRefusal) as refused:
            build.build_site(root, candidate)
        assert refused.value.verdict == build.UNSAFE_OUTPUT
        assert not (candidate / "index.html").exists()
        assert read_file_text(marker) == "keep\n"


def test_main_reports_a_site_refusal_with_the_refusal_status(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing ledger is a SiteRefusal: STATUS_REFUSAL, its verdict, no traceback."""
    root = tmp_path / "tree"
    write_page(root, "index.md", slug="index", order=0, title="Home")
    write_asset(root)
    out = tmp_path / "_site"
    monkeypatch.setattr(build, "REPO_ROOT", root)
    monkeypatch.setattr(build, "OUTPUT", out)
    assert build.main([]) == build.STATUS_REFUSAL
    printed = capsys.readouterr().out
    assert placement.MISSING_LEDGER in printed
    assert "Traceback" not in printed


def _explode(root: pathlib.Path, output: pathlib.Path) -> tuple[str, ...]:
    """A build_site double that raises an unexpected internal error."""
    raise RuntimeError(f"boom {root.name} {output.name}")


def test_main_reports_an_unexpected_crash_with_a_distinct_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unexpected exception exits with STATUS_CRASH, names its type, and prints no traceback."""
    monkeypatch.setattr(build, "build_site", _explode)
    status = build.main([])
    printed = capsys.readouterr().out
    assert status == build.STATUS_CRASH
    assert status != build.STATUS_REFUSAL
    assert "RuntimeError: boom" in printed
    assert "Traceback" not in printed


def test_refusal_verdicts_have_distinct_exit_statuses() -> None:
    """Every refusal class and status is distinct, including success, site refusal and crash."""
    verdicts = (
        build.MISSING_ASSET,
        build.UNCLASSIFIED_PAGE,
        build.OUTPUT_COLLISION,
        build.UNSAFE_OUTPUT,
    )
    assert len(set(verdicts)) == 4
    assert len(set(build.REFUSAL_STATUS.values())) == 4
    all_statuses = set(build.REFUSAL_STATUS.values()) | {0, build.STATUS_REFUSAL, build.STATUS_CRASH}
    assert len(all_statuses) == 7


def test_render_to_tmp_leaves_the_live_site_tree_byte_identical(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The live build runs into a scratch output; no tracked source file changes bytes."""
    tracked = [REPO_ROOT / "site/index.md", *files_on_disk(REPO_ROOT / "site/assets", "*")]
    before = {path: file_bytes(path) for path in tracked}
    out = tmp_path / "_site"
    monkeypatch.setattr(build, "OUTPUT", out)
    assert build.main([]) == 0
    assert render.BASE_PATH in capsys.readouterr().out
    assert (out / "index.html").is_file()
    assert (out / "assets" / "site.css").is_file()
    index_html = read_file_text(out / "index.html")
    assert "There is no HTML renderer yet" not in index_html
    assert "scripts.site.render" in index_html
    assert {path: file_bytes(path) for path in tracked} == before
