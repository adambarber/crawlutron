"""Regenerate [tool.coverage.run] source_pkgs/source from uv workspace members.
Derives import names and migration dirs from wheel metadata; rewrites both lists."""

from __future__ import annotations

import re

from utils.paths import REPO_ROOT, member_import_names, yoyo_migration_dirs

PYPROJECT = REPO_ROOT / "pyproject.toml"


def _render_list(names: tuple[str, ...]) -> str:
    quoted = ",\n".join(f'    "{name}"' for name in names) + ","
    return f"source_pkgs = [\n{quoted}\n]"


def _render_source() -> str:
    """The path sources, relative to the repo root as coverage records them."""
    paths = [path.relative_to(REPO_ROOT).as_posix() for path in yoyo_migration_dirs()]
    quoted = ",\n".join(f'    "{path}"' for path in paths) + ","
    return f"source = [\n{quoted}\n]"


def regenerate() -> str:
    """Return the regenerated pyproject.toml text; write it back to disk."""
    names = member_import_names()
    source = PYPROJECT.open(encoding="utf-8").read()

    source = re.sub(
        r"source_pkgs = \[\n(?:    \"[^\"]*\",\n)*\]",
        _render_list(names),
        source,
    )

    source = re.sub(
        r"`source_pkgs` lists (?:\w+|all \w+) import names (?:derived )?from the uv workspace members\.",
        f"`source_pkgs` lists {len(names)} import names derived from the uv workspace members.",
        source,
    )

    source = re.sub(r'\nsource = \[\n(?:    "[^"]*",\n)*\]\n', "\n" + _render_source() + "\n", source)

    PYPROJECT.write_text(source, encoding="utf-8")
    return source


if __name__ == "__main__":
    regenerate()
