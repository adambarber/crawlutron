"""Build the documentation site into a fresh, deterministic output directory.

The registry decides what publishes; this module refuses a page the ledger has not
classified as published, a required asset the tree lacks, and colliding output paths.
"""

from __future__ import annotations

import pathlib
import shutil
import tempfile
from collections.abc import Mapping

from scripts.site import model, placement, render
from scripts.site.entry import run_as_program
from scripts.walk_primitives import files_on_disk
from utils.paths import REPO_ROOT, file_bytes
from utils.site_model import RenderRefusal, SiteRefusal

OUTPUT = REPO_ROOT / "_site"
OUTPUT_NAME = "_site"
TEMP_ROOT = pathlib.Path(tempfile.gettempdir()).resolve()
ASSET_ROOT = "site/assets"
ASSET_PREFIX = "assets"
MISSING_ASSET = "the site is missing an asset the template requires"
UNCLASSIFIED_PAGE = "a page under site/ has no published ledger row"
OUTPUT_COLLISION = "two built outputs claim the same path"
UNSAFE_OUTPUT = "the build refuses to replace an output outside the site root and not named _site"
REFUSAL_STATUS: Mapping[str, int] = {
    MISSING_ASSET: 3,
    UNCLASSIFIED_PAGE: 4,
    OUTPUT_COLLISION: 5,
    UNSAFE_OUTPUT: 6,
}
STATUS_REFUSAL = 2
STATUS_CRASH = 7


def _classification(root: pathlib.Path) -> dict[str, str]:
    """Every ledger row's path and status, as the build's classification view."""
    return {row["path"]: row["status"] for row in placement.rows(root)}


def _asset_files(root: pathlib.Path) -> tuple[tuple[str, pathlib.Path], ...]:
    """Every file under the site assets root, sorted by relative path."""
    base = root / ASSET_ROOT
    if not base.is_dir():
        return ()
    return tuple(sorted((path.relative_to(base).as_posix(), path) for path in files_on_disk(base, "*")))


def _claim(seen: dict[str, str], relative: str, source: str) -> None:
    """Claim one output path, refusing a second owner with the collision verdict."""
    if relative in seen:
        raise RenderRefusal(OUTPUT_COLLISION, f"{relative}: claimed by both {seen[relative]} and {source}")
    seen[relative] = source


def _collect(
    root: pathlib.Path, registry: model.Registry, classified: Mapping[str, str]
) -> list[tuple[str, bytes]]:
    """Every output file's relative path and bytes, refusing before anything is written."""
    assets = _asset_files(root)
    required = render.STYLESHEET
    if required not in {f"{ASSET_PREFIX}/{name}" for name, _ in assets}:
        raise RenderRefusal(MISSING_ASSET, f"site/{required}: the template links it, so add it")
    seen: dict[str, str] = {}
    files: list[tuple[str, bytes]] = []
    for page in registry.pages:
        status = classified.get(page.path)
        if status != "published":
            reason = "no ledger row" if status is None else f"ledger status is {status!r}"
            raise RenderRefusal(UNCLASSIFIED_PAGE, f"{page.path}: {reason}; publish it in the ledger")
        relative = render.output_path(page)
        _claim(seen, relative, page.path)
        files.append((relative, render.render_page(registry, page).encode("utf-8")))
    for name, source in assets:
        relative = f"{ASSET_PREFIX}/{name}"
        _claim(seen, relative, f"{ASSET_ROOT}/{name}")
        files.append((relative, file_bytes(source)))
    return sorted(files, key=lambda item: item[0])


def _check_output(root: pathlib.Path, output: pathlib.Path) -> None:
    """Refuse an output path the build may not replace: ``root/_site`` or a temp directory."""
    resolved = output.resolve()
    in_root = resolved.is_relative_to(root.resolve()) and resolved.name == OUTPUT_NAME
    if not (in_root or resolved.is_relative_to(TEMP_ROOT.resolve())):
        raise RenderRefusal(
            UNSAFE_OUTPUT, f"{output}: choose {root}/{OUTPUT_NAME} or a directory under {TEMP_ROOT}"
        )


def build_site(root: pathlib.Path = REPO_ROOT, output: pathlib.Path = OUTPUT) -> tuple[str, ...]:
    """Render the registry into a fresh ``output`` and return every emitted relative path."""
    _check_output(root, output)
    registry = model.load_registry(root)
    classified = _classification(root)
    files = _collect(root, registry, classified)
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)
    for relative, data in files:
        target = output / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return tuple(relative for relative, _ in files)


def main(argv: list[str]) -> int:
    """Build the live tree into the module output, printing a crash or a named refusal verdict."""
    del argv
    try:
        emitted = build_site(REPO_ROOT, OUTPUT)
    except RenderRefusal as refused:
        print(f"{OUTPUT.name}: {refused.verdict}: {refused.detail}")
        return REFUSAL_STATUS.get(refused.verdict, STATUS_REFUSAL)
    except SiteRefusal as refused:
        print(f"{OUTPUT.name}: {refused}")
        return STATUS_REFUSAL
    except Exception as crash:
        print(f"{OUTPUT.name}: {type(crash).__name__}: {crash}")
        return STATUS_CRASH
    print(f"built {len(emitted)} files into {OUTPUT.name} under {render.BASE_PATH}")
    return 0


run_as_program(globals())
