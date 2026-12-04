"""Invariant: every secret-redaction implementation lives in one module (#660). Direction analysis: the gate
seals the dangerous direction only -- masking implementation appearing OUTSIDE the home; pure delegation
stays legal, so caller growth cannot red -- the only red is a second implementation.
"""

import ast
from pathlib import Path

from tests._walk_primitives import string_constants
from tests.chokepoint_paths import APP_ROOTS, REPO_ROOT

#: The one sanctioned home for masking implementation (safe_url owns redaction).
HOME = Path("packages/safe-url/src/safe_url/url_redaction.py")

#: String-literal markers that betray a masking implementation.
MASKING_MARKERS = ("[REDACTED]", "[unparseable-webhook-url]")

#: A query-secret regex span shape, e.g. the [?&]name=value matcher.
_PARAM_SPAN_TOKEN = "[?&]"

#: Mask abbreviations a branchless implementation might reach for.
_MASK_ABBREVIATIONS = ("***", "…")

# Known blind shape (documented boundary, not closed): a marker built by
# string concatenation ("REDA" + "CTED") is invisible to ast.Constant.
_SPLIT_BOUNDS = ("?", "&", ";", "#")  # boundaries a branchless splitter cuts on


def _masking_violations(path: Path, tree: ast.AST) -> list[str]:
    findings: list[str] = []
    for lineno, value in string_constants(tree):
        if any(marker in value for marker in MASKING_MARKERS):
            findings.append(f"{path}:{lineno} masking marker literal {value!r}")
        if _PARAM_SPAN_TOKEN in value and "=" in value:
            findings.append(f"{path}:{lineno} secret-param span pattern {value!r}")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _has_own_masking_logic(node):
            findings.append(f"{path}:{node.lineno} {node.name}() carries its own masking logic")
    return findings


def _has_own_masking_logic(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the body itself masks: returns/yields a mask, substitutes one,
    or split-rebuilds with a mask abbreviation; delegating to the home is legal."""
    calls_home = any(
        "url_redaction" in ast.unparse(stmt) for stmt in ast.walk(ast.Module(body=func.body, type_ignores=[]))
    )
    if calls_home:
        return False
    return _returns_mask(func) or _split_rebuild_mask(func) or _substitutes_mask(func)


def _returns_mask(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the body returns or yields a mask-abbreviation constant."""
    for node in ast.walk(ast.Module(body=func.body, type_ignores=[])):
        if (
            isinstance(node, (ast.Return, ast.Yield))
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            and any(abbr in node.value.value for abbr in _MASK_ABBREVIATIONS)
        ):
            return True
    return False


def _substitutes_mask(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the body replaces a secret-bearing value with a mask abbreviation."""
    for node in ast.walk(ast.Module(body=func.body, type_ignores=[])):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "replace"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and any(abbr in node.args[1].value for abbr in _MASK_ABBREVIATIONS)
        ):
            return True
    return False


def _split_rebuild_mask(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Branchless masking: splits a query/URL boundary and joins a mask abbreviation."""
    body = func.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    splits = literals = False
    for node in ast.walk(ast.Module(body=body, type_ignores=[])):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "split"
            and any(isinstance(a, ast.Constant) and a.value in _SPLIT_BOUNDS for a in node.args)
        ):
            splits = True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            literals = literals or any(abbr in node.value for abbr in _MASK_ABBREVIATIONS)
    return splits and literals


def test_secret_redaction_is_single_homed_in_url_redaction():
    for root in APP_ROOTS:
        for path in sorted(root.rglob("*.py")):
            if path == REPO_ROOT / HOME:
                continue
            tree = ast.parse(path.read_text())
            for finding in _masking_violations(path.relative_to(REPO_ROOT), tree):
                raise AssertionError(f"{finding} -- secret redaction is single-homed in {HOME}")


def test_gate_names_a_masking_marker_planted_inside_safe_url():
    """A planted masking marker inside safe_url names file:line (#1074)."""
    src = 'def mask_url(url):\n    return "[REDACTED]"\n'
    violations = _masking_violations(Path("packages/safe-url/src/safe_url/_mask_probe.py"), ast.parse(src))
    assert any(
        v == "packages/safe-url/src/safe_url/_mask_probe.py:2 masking marker literal '[REDACTED]'"
        for v in violations
    )


def test_a_branchless_split_rebuild_mask_reds():
    src = 'def mask_url(u):\n    return u.split("?")[0] + "***"\n'
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations, "branchless split-rebuild mask must red"
    assert any("mask_url" in v for v in violations)


def test_a_branchless_delegator_stays_green():
    src = "def mask_url(u):\n    return redact_url(u)\n"
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []


def test_obscure_url_name_independent_reds():
    """Behaviour, not nomenclature: an innocent-named masker must red (#1682)."""
    src = 'def obscure_url(u):\n    return u.replace("secret", "***")\n'
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert any("obscure_url" in v for v in violations), "obscure_url() carries its own masking logic"


def test_three_innocent_names_all_red():
    """The same masking body under three innocent names all fire (name-independent, #1682)."""
    body = '    return u.replace("secret", "***")\n'
    for name in ("obscure_url", "hide_url", "cloak_url"):
        src = f"def {name}(u):\n{body}"
        violations = _masking_violations(Path("probe.py"), ast.parse(src))
        assert any(name in v for v in violations), f"{name}() carries its own masking logic"


def test_decoy_mention_only_stays_green():
    """Merely mentioning a secret (pass-through) is not masking -> green (#1682)."""
    src = "def pass_through(secret_value):\n    return secret_value\n"
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []
