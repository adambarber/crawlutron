"""A caller quota field is declared as ``QuotaCount`` and as nothing else.

``QuotaCount`` is the one home for the grammar. The roster below names the caller-quota
modules and is load-bearing: a new quota-bearing module needs an entry here (#1955).
"""

from __future__ import annotations

import ast
from pathlib import Path

from crawlutron.models import quota_count
from tests._walk_primitives import read_file_text

_MODELS_DIR = Path(quota_count.__file__).resolve().parent
_QUOTA_SUFFIXES = ("_pages", "_concurrency")
_CALLER_QUOTA_MODULES = frozenset(
    {"caller_identity.py", "caller_key.py", "key_create_request.py", "key_summary.py"}
)


def _declared_quota_fields(tree: ast.Module) -> list[tuple[int, str, ast.expr]]:
    declared: list[tuple[int, str, ast.expr]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
            continue
        if node.target.id.endswith(_QUOTA_SUFFIXES):
            declared.append((node.lineno, node.target.id, node.annotation))
    return declared


def quota_field_offenders() -> list[str]:
    """Every caller quota field whose annotation is not exactly ``QuotaCount``."""
    offenders: list[str] = []
    for name in sorted(_CALLER_QUOTA_MODULES):
        tree = ast.parse(read_file_text(_MODELS_DIR / name))
        for lineno, field, annotation in _declared_quota_fields(tree):
            if not (isinstance(annotation, ast.Name) and annotation.id == "QuotaCount"):
                offenders.append(f"{name}:{lineno} {field}")
    return offenders


def test_the_roster_names_real_modules_that_declare_quota_fields() -> None:
    for name in sorted(_CALLER_QUOTA_MODULES):
        path = _MODELS_DIR / name
        assert path.is_file(), f"{name} is not a module under {_MODELS_DIR}"
        assert _declared_quota_fields(ast.parse(read_file_text(path))), f"{name} declares no quota field"


def test_no_caller_quota_field_is_declared_as_anything_but_quota_count() -> None:
    assert quota_field_offenders() == []
