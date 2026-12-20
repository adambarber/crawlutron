"""Regenerate [tool.coverage.run] source_pkgs/source from uv workspace members.

The --cov-args mode prints the derived CLI flags every coverage consumer passes.
"""

from __future__ import annotations

import pathlib
import sys
import tomllib

from scripts.toml_document import (
    KeyPath,
    TextEdit,
    TextSpan,
    TomlArray,
    TomlDocument,
    apply_edits,
    lex_document,
)
from scripts.walk_primitives import read_file_text
from utils.paths import REPO_ROOT, file_bytes, member_import_names, own_code_roots, yoyo_migration_dirs
from utils.text_lines import split_line_records

PYPROJECT = REPO_ROOT / "pyproject.toml"
_LABEL = "pyproject.toml"
_SOURCE_PKGS = KeyPath(("tool", "coverage", "run", "source_pkgs"))
_SOURCE = KeyPath(("tool", "coverage", "run", "source"))
_PROSE_PREFIX = "# `source_pkgs` lists "
_PROSE_SUFFIX = " import names derived from the uv workspace members."


def _render_array(values: tuple[str, ...], newline: str) -> str:
    quoted = f",{newline}".join(f'    "{value}"' for value in values) + ","
    return f"[{newline}{quoted}{newline}]"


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


def _array_edit(document: TomlDocument, path: KeyPath, rendered: str) -> TextEdit:
    kvs = document.find(path)
    if len(kvs) != 1 or not isinstance(kvs[0].value, TomlArray):
        raise ValueError(f"{_LABEL}: expected one {path.segments} array statement")
    return TextEdit(kvs[0].value.span, rendered)


def _prose_edits(source: str, names: tuple[str, ...]) -> list[TextEdit]:
    edits: list[TextEdit] = []
    offset = 0
    for record in split_line_records(source):
        content = record.content
        if content.startswith(_PROSE_PREFIX) and content.endswith(_PROSE_SUFFIX):
            start = offset + len(_PROSE_PREFIX)
            end = offset + len(content) - len(_PROSE_SUFFIX)
            edits.append(TextEdit(TextSpan(start, end), str(len(names))))
        offset += len(content) + (len(record.ending.text) if record.ending is not None else 0)
    return edits


def regenerate(base: pathlib.Path = REPO_ROOT) -> str:
    """Return the regenerated pyproject.toml text; write it back to disk."""
    pyproject = base / "pyproject.toml"
    names = member_import_names(base)
    original = file_bytes(pyproject).decode("utf-8")
    document = lex_document(original, _LABEL)
    newline = document.line_ending.text
    migrations = tuple(path.relative_to(base).as_posix() for path in yoyo_migration_dirs(base))
    edits = [
        _array_edit(document, _SOURCE_PKGS, _render_array(names, newline)),
        _array_edit(document, _SOURCE, _render_array(migrations, newline)),
        *_prose_edits(original, names),
    ]
    rendered = apply_edits(original, edits, _LABEL)
    pyproject.write_bytes(rendered.encode("utf-8"))
    return rendered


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
