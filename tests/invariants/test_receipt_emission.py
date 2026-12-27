"""Single emission lock for signed receipts: one construction owner, one signing caller."""

from __future__ import annotations

import ast
import pathlib

import pytest

from tests._walk_resolution import call_leaf_name, resolved_call_name
from tests.chokepoint_paths import REPO_ROOT, relative_posix
from tests.chokepoint_walks import (
    app_python_files,
    call_nodes,
    canonical_tree,
    enclosing_function,
    offender_at,
    parent_map,
)

_RECEIPTS_OWNER = "packages/core/src/crawlutron/service/receipts.py"
_SHAPING_OWNER = "packages/core/src/crawlutron/service/response_shaping.py"


def _construction_violations(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """ProvenanceReceipt(...) may be constructed only by the receipts owner."""
    if relative_posix(path) == _RECEIPTS_OWNER:
        return []
    return [
        offender_at(path, node, "ProvenanceReceipt built outside service/receipts.py")
        for node in call_nodes(tree)
        if resolved_call_name(tree, node) == "ProvenanceReceipt"
    ]


def _sign_violations(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """The signer's sign_receipt() may be invoked only from response_shaping._shape_all."""
    parents = parent_map(tree)
    offenders = []
    for node in call_nodes(tree):
        if resolved_call_name(tree, node) != "sign_receipt" and call_leaf_name(node) != "sign_receipt":
            continue
        if relative_posix(path) == _SHAPING_OWNER:
            enclosing = enclosing_function(node, parents)
            if enclosing is not None and enclosing.name == "_shape_all":
                continue
        offenders.append(
            offender_at(path, node, "receipt signing invoked outside response_shaping._shape_all")
        )
    return offenders


def _verify_symbol_violations(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """No server-side receipt verifier symbol exists; verification is offline only."""
    offenders: list[str] = []
    for node in ast.walk(tree):
        name: str | None = None
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = node.name
        elif isinstance(node, ast.Assign):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            name = names[0] if names else None
        if name is None:
            continue
        lowered = name.lower()
        if "verify" in lowered and ("receipt" in lowered or "receipt" in relative_posix(path).lower()):
            offenders.append(offender_at(path, node, f"server-side receipt verifier symbol {name}"))
    return offenders


def _all_offenders(detector) -> list[str]:
    offenders: list[str] = []
    for path in app_python_files():
        offenders.extend(detector(canonical_tree(path), path))
    return offenders


def test_provenance_receipt_is_constructed_only_in_the_receipts_owner():
    """Scanning the whole app tree finds one construction owner and no rogue builder."""
    owner_tree = canonical_tree(REPO_ROOT / _RECEIPTS_OWNER)
    assert _construction_violations(owner_tree, REPO_ROOT / _RECEIPTS_OWNER) == []
    assert _all_offenders(_construction_violations) == []


def test_construction_rule_bites_a_rogue_builder():
    """A planted construction outside the owner is named with file and line."""
    rogue = REPO_ROOT / "packages/rest/src/crawlutron_rest/api/rogue_receipt.py"
    source = "def f(claims):\n    return ProvenanceReceipt(**claims)\n"
    offenders = _construction_violations(ast.parse(source), rogue)
    assert offenders == [
        "packages/rest/src/crawlutron_rest/api/rogue_receipt.py:2 "
        "ProvenanceReceipt built outside service/receipts.py"
    ]


def test_signing_is_invoked_only_from_the_shaping_seam():
    """Only response_shaping._shape_all calls sign_receipt; kills a second signing site."""
    assert _sign_violations(canonical_tree(REPO_ROOT / _SHAPING_OWNER), REPO_ROOT / _SHAPING_OWNER) == []
    assert _all_offenders(_sign_violations) == []


def test_sign_rule_bites_a_rogue_signer_call():
    """A planted sign_receipt call outside shaping is named with file and line."""
    rogue = REPO_ROOT / "packages/core/src/crawlutron/service/rogue_signing.py"
    source = "async def f(response):\n    return response.sign_receipt(receipt_id='r', provenance=None)\n"
    assert _sign_violations(ast.parse(source), rogue) == [
        "packages/core/src/crawlutron/service/rogue_signing.py:2 "
        "receipt signing invoked outside response_shaping._shape_all"
    ]


def test_sign_rule_bites_a_second_call_in_shaping_file_outside_shape_all():
    """A second sign_receipt call in response_shaping.py outside _shape_all is caught."""
    rogue = REPO_ROOT / _SHAPING_OWNER
    source = (
        "def _shape_all():\n"
        "    sign_receipt(receipt_id='r', provenance=None)\n"
        "\n"
        "def rogue_sign():\n"
        "    sign_receipt(receipt_id='r', provenance=None)\n"
    )
    offenders = _sign_violations(ast.parse(source), rogue)
    assert len(offenders) == 1
    assert "response_shaping._shape_all" in offenders[0]


def test_no_server_side_receipt_verifier_symbol_exists():
    """Offline verification only; kills a verify_receipt helper or endpoint symbol."""
    assert _all_offenders(_verify_symbol_violations) == []
    source = "def verify_receipt(signature):\n    return True\n"
    rogue = REPO_ROOT / "packages/core/src/crawlutron/service/rogue.py"
    assert _verify_symbol_violations(ast.parse(source), rogue) == [
        "packages/core/src/crawlutron/service/rogue.py:1 server-side receipt verifier symbol verify_receipt"
    ]
    clean = "def sign_receipt(receipt_id):\n    return receipt_id\n"
    assert _verify_symbol_violations(ast.parse(clean), rogue) == []


def test_router_module_names_no_verify_route():
    """The served routes include the receipt read and no verification endpoint."""
    router_tree = canonical_tree(REPO_ROOT / "packages/rest/src/crawlutron_rest/api/receipts_router.py")
    paths = [
        node.value
        for node in ast.walk(router_tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith("/v1/receipts")
    ]
    assert paths == ["/v1/receipts/{request_id}"]
    assert all("verify" not in value for value in paths)


@pytest.mark.parametrize("owner", [_RECEIPTS_OWNER, _SHAPING_OWNER])
def test_owner_files_stay_nonempty_so_the_exemptions_are_load_bearing(owner):
    """The exemptions are path-scoped to real owners; a moved seam would fail this row."""
    tree = canonical_tree(REPO_ROOT / owner)
    assert tree.body
