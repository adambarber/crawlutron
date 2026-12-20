"""Regenerate [tool.coverage.run] source_pkgs/source from uv workspace members.

The --cov-args mode prints the derived CLI flags every coverage consumer passes.
"""

from __future__ import annotations

import pathlib
import re
import sys
import tomllib

from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT, member_import_names, own_code_roots, yoyo_migration_dirs

PYPROJECT = REPO_ROOT / "pyproject.toml"


def _render_list(names: tuple[str, ...]) -> str:
    quoted = ",\n".join(f'    "{name}"' for name in names) + ","
    return f"source_pkgs = [\n{quoted}\n]"


def _render_source(base: pathlib.Path = REPO_ROOT) -> str:
    """The path sources, relative to the repo root as coverage records them."""
    paths = [path.relative_to(base).as_posix() for path in yoyo_migration_dirs(base)]
    quoted = ",\n".join(f'    "{path}"' for path in paths) + ","
    return f"source = [\n{quoted}\n]"


def _declared_source_pkgs(pyproject: pathlib.Path) -> tuple[str, ...]:
    """The committed source_pkgs list from a root pyproject."""
    raw = tomllib.loads(read_file_text(pyproject))
    declared = raw["tool"]["coverage"]["run"]["source_pkgs"]
    if not isinstance(declared, list) or not all(isinstance(item, str) for item in declared):
        raise ValueError(f"{pyproject} [tool.coverage.run].source_pkgs must be a list of names")
    return tuple(declared)


def coverage_sources(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Every --cov source: declared packages, migration dirs and own-code roots."""
    packages = _declared_source_pkgs(base / "pyproject.toml")
    migrations = tuple(path.relative_to(base).as_posix() for path in yoyo_migration_dirs(base))
    own = own_code_roots(base)
    sources = (*packages, *migrations, *own)
    if len(sources) != len(set(sources)):
        raise AssertionError(f"duplicate coverage sources derived: {sources}")
    return sources


def cov_args(base: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """The --cov flags every coverage consumer passes."""
    return tuple(f"--cov={source}" for source in coverage_sources(base))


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


def main(argv: list[str] | None = None) -> int:
    """Print derived --cov flags with --cov-args, regenerate with no args, refuse the rest."""
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        regenerate()
        return 0
    if args == ["--cov-args"]:
        print(" ".join(cov_args()))
        return 0
    print("usage: python -m scripts.coverage_source_pkgs [--cov-args]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
