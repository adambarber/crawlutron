"""Every quota-shaped model field is declared ``QuotaCount``, or is the one policy cap.

The walk covers the whole ``crawlutron.models`` tree, so a new module declaring one of
these names cannot escape by omission from a hand-kept roster (#1955).
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import crawlutron.models.quota_count as quota_count
from tests._walk_primitives import read_file_text

_MODELS_DIR = Path(quota_count.__file__).resolve().parent
_QUOTA_SUFFIXES = ("_pages", "_concurrency")

#: ``CrawlPolicyLimits.max_pages`` and the explain response's echoed cap/page count
#: are policy accounting, not caller quotas: they escape ``QuotaCount`` by name.
_POLICY_CAP_DECLARATIONS = frozenset(
    {
        ("crawl_policy_limits.py", "max_pages"),
        ("explain_run_response.py", "max_pages"),
        ("explain_run_response.py", "total_pages"),
    }
)

#: Live caller-quota fields the walk must see; an empty walk is a broken walk, not a clean tree.
_REQUIRED_FIELDS = frozenset({"max_pages", "max_concurrency"})


def _quota_annotations(models_dir: Path) -> Iterator[tuple[str, int, str, ast.expr]]:
    """Every quota-shaped field declaration, as its module, line, name, annotation."""
    for path in sorted(models_dir.rglob("*.py")):
        tree = ast.parse(read_file_text(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
                continue
            if node.target.id.endswith(_QUOTA_SUFFIXES):
                yield str(path.relative_to(models_dir)), node.lineno, node.target.id, node.annotation


def _is_quota_count(annotation: ast.expr) -> bool:
    """Whether an annotation is ``QuotaCount``, directly or as an Annotated base."""
    if isinstance(annotation, ast.Name):
        return annotation.id == "QuotaCount"
    if (
        isinstance(annotation, ast.Subscript)
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id == "Annotated"
    ):
        items = annotation.slice.elts if isinstance(annotation.slice, ast.Tuple) else [annotation.slice]
        return bool(items) and _is_quota_count(items[0])
    return False


def quota_field_offenders(models_dir: Path = _MODELS_DIR) -> list[str]:
    """Quota-shaped fields that are neither ``QuotaCount`` nor the named policy cap."""
    return [
        f"{module}:{lineno} {field}"
        for module, lineno, field, annotation in _quota_annotations(models_dir)
        if not _is_quota_count(annotation) and (module, field) not in _POLICY_CAP_DECLARATIONS
    ]


def test_the_walk_sees_the_live_quota_fields_it_judges() -> None:
    quota_annotations = _quota_annotations(_MODELS_DIR)
    found = {field for _m, _line, field, annotation in quota_annotations if _is_quota_count(annotation)}
    assert _MODELS_DIR.is_dir(), f"{_MODELS_DIR} is not a directory"
    assert list(_MODELS_DIR.rglob("*.py")), f"{_MODELS_DIR} holds no modules to walk"
    assert _REQUIRED_FIELDS <= found, f"the walk found {sorted(found)}: a broken walk is not a clean tree"


def test_the_policy_cap_exception_names_a_live_declaration() -> None:
    declared = {(module, field) for module, _lineno, field, _annotation in _quota_annotations(_MODELS_DIR)}
    assert _POLICY_CAP_DECLARATIONS <= declared, "a stale policy-cap exception silently widens the gate"


def test_no_quota_field_is_declared_as_anything_but_quota_count() -> None:
    assert quota_field_offenders() == []


def test_a_new_module_declaring_a_bare_int_quota_field_is_an_offender(tmp_path: Path) -> None:
    (tmp_path / "new_key.py").write_text("class NewKey:\n    max_pages: int = 0\n", encoding="utf-8")
    assert quota_field_offenders(tmp_path) == ["new_key.py:2 max_pages"]


def test_a_new_module_declaring_quota_count_is_quiet(tmp_path: Path) -> None:
    (tmp_path / "new_key.py").write_text(
        "class NewKey:\n    max_pages: QuotaCount\n    timeout_seconds: int = 5\n", encoding="utf-8"
    )
    assert quota_field_offenders(tmp_path) == []
