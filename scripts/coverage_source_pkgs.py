"""Regenerate [tool.coverage.run].source_pkgs from uv workspace members.
Derives import names from wheel metadata; rewrites static list and prose.
App stubs excluded by derived wheel truth."""

from __future__ import annotations

import re

from utils.paths import REPO_ROOT, member_import_names

PYPROJECT = REPO_ROOT / "pyproject.toml"


def _render_list(names: tuple[str, ...]) -> str:
    quoted = ",\n".join(f'    "{name}"' for name in names) + ","
    return f"source_pkgs = [\n{quoted}\n]"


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

    PYPROJECT.write_text(source, encoding="utf-8")
    return source


if __name__ == "__main__":
    regenerate()
