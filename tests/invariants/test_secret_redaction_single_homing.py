"""Invariant: every secret-redaction implementation lives in one module (#660). Direction analysis: the gate
seals the dangerous direction only -- masking implementation appearing OUTSIDE the home; pure delegation
stays legal, so caller growth cannot red -- the only red is a second implementation.
"""

import ast
from functools import cache
from pathlib import Path

from tests._walk_primitives import string_constants
from tests.chokepoint_paths import APP_ROOTS, REPO_ROOT

#: The one sanctioned home for masking implementation (safe_url owns redaction).
HOME = Path("packages/safe-url/src/safe_url/url_redaction.py")

#: The import name callers reach the home module by (``safe_url.url_redaction``).
HOME_MODULE = f"{HOME.parent.name}.{HOME.stem}"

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
    bindings = _home_bindings(tree)
    findings: list[str] = []
    for lineno, value in string_constants(tree):
        if any(marker in value for marker in MASKING_MARKERS):
            findings.append(f"{path}:{lineno} masking marker literal {value!r}")
        if _PARAM_SPAN_TOKEN in value and "=" in value:
            findings.append(f"{path}:{lineno} secret-param span pattern {value!r}")
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and _has_own_masking_logic(
            node, bindings
        ):
            findings.append(f"{path}:{node.lineno} {node.name}() carries its own masking logic")
    return findings


@cache
def _home_function_names() -> frozenset[str]:
    """The function names the home module itself defines: a delegate is an identity."""
    module = ast.parse((REPO_ROOT / HOME).read_text(encoding="utf-8"))
    return frozenset(
        node.name for node in module.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )


def _home_bindings(tree: ast.AST) -> tuple[frozenset[str], frozenset[str]]:
    """``(module handles, function names)`` this module binds to the home module."""
    modules: set[str] = set()
    functions: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == HOME_MODULE:
            functions.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module == HOME.parent.name:
            modules.update(alias.asname or alias.name for alias in node.names if alias.name == HOME.stem)
        elif isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name.split(".", 1)[0]
                for alias in node.names
                if alias.name == HOME_MODULE
            )
    return frozenset(modules), frozenset(functions)


def _own_return_values(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.expr]:
    """The values this function itself returns or yields; nested scopes excluded."""
    values: list[ast.expr] = []
    pending: list[ast.AST] = list(func.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(node, (ast.Return, ast.Yield)) and node.value is not None:
            values.append(node.value)
        pending.extend(ast.iter_child_nodes(node))
    return values


def _calls_home(callee: ast.expr, bindings: tuple[frozenset[str], frozenset[str]]) -> bool:
    """True when this callee expression names a function imported from the home."""
    modules, bound = bindings
    if isinstance(callee, ast.Name):
        return callee.id in bound
    if isinstance(callee, ast.Attribute) and callee.attr in _home_function_names():
        root: ast.expr = callee.value
        while isinstance(root, ast.Attribute):
            root = root.value
        return isinstance(root, ast.Name) and root.id in modules
    return False


def _delegates_to_home(
    func: ast.FunctionDef | ast.AsyncFunctionDef, bindings: tuple[frozenset[str], frozenset[str]]
) -> bool:
    """True only when EVERY value the body returns is a home call (#1943): one
    delegating branch cannot excuse a hand-rolled mask on another path."""
    values = _own_return_values(func)
    home_values = 0
    for value in values:
        while isinstance(value, ast.Await):
            value = value.value
        if isinstance(value, ast.Call) and _calls_home(value.func, bindings):
            home_values += 1
    return bool(values) and home_values == len(values)


def _has_own_masking_logic(
    func: ast.FunctionDef | ast.AsyncFunctionDef, bindings: tuple[frozenset[str], frozenset[str]]
) -> bool:
    """True when the body itself masks: returns/yields a mask, substitutes one,
    or split-rebuilds with a mask abbreviation; delegating to the home is legal."""
    if _delegates_to_home(func, bindings):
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


def test_a_home_mention_beside_a_mask_still_reds() -> None:
    """Importing the home is not delegating to it (#1880): the body still masks in place."""
    src = 'def mask_url(u):\n    import safe_url.url_redaction\n    return u.replace("secret", "***")\n'
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert any("mask_url" in v for v in violations), "a home import must not excuse an in-place mask"


def test_a_qualified_delegate_stays_green() -> None:
    """A module-handle call into the home is pure delegation, so it stays green."""
    src = "from safe_url import url_redaction\ndef mask_url(u):\n    return url_redaction.redact_url(u)\n"
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []


def test_an_aliased_delegate_stays_green() -> None:
    """A function imported under another name is still the home function by identity."""
    src = "from safe_url.url_redaction import redact_url as scrub\ndef mask_url(u):\n    return scrub(u)\n"
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []


def test_a_mixed_delegate_and_hand_rolled_mask_reds_naming_the_function() -> None:
    """One delegating branch does not excuse a second, hand-rolled mask (#1943)."""
    src = (
        "from safe_url import url_redaction\n"
        "def mask_url(u, ok):\n"
        "    if ok:\n"
        "        return url_redaction.redact_url(u)\n"
        "    return u.replace('secret', '***')\n"
    )
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:2 mask_url() carries its own masking logic"], violations


def test_every_return_delegating_stays_green() -> None:
    """Every branch returning the home call is pure delegation, not masking."""
    src = (
        "from safe_url import url_redaction\n"
        "def mask_url(u, ok):\n"
        "    if ok:\n"
        "        return url_redaction.redact_url(u)\n"
        "    return url_redaction.redact_url(u, mask_path=True)\n"
    )
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []


def test_a_delegating_branch_beside_an_innocent_return_stays_green() -> None:
    """A pass-through return beside a delegating one carries no masking logic."""
    src = (
        "from safe_url import url_redaction\n"
        "def mask_url(u, ok):\n"
        "    if not ok:\n"
        "        return u\n"
        "    return url_redaction.redact_url(u)\n"
    )
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []
