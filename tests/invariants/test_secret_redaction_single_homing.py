"""Masking outside the one home is the only red (#660), in the shapes read below: returns,
``.replace``/``re.sub``, split-rebuilds and f-string value slots; delegation stays quiet, and
``.format``/``%`` masks are recorded blind shapes this gate does not claim (#1943).
"""

import ast
from collections.abc import Iterator
from pathlib import Path

from tests._walk_primitives import string_constants
from tests.chokepoint_paths import APP_ROOTS, REPO_ROOT
from tests.chokepoint_walks import call_leaf_name

#: The one sanctioned homes: masking implementation and its output-only marker vocabulary.
HOME = Path("packages/safe-url/src/safe_url/url_redaction.py")
OUTCOME_HOME = Path("packages/safe-url/src/safe_url/redaction_outcome.py")

#: String-literal markers that betray a masking implementation. Known blind shape,
#: documented and not closed: a marker built as ("REDA" + "CTED") is no ast.Constant.
MASKING_MARKERS = ("[REDACTED]", "[unparseable-webhook-url]")

#: A query-secret regex span shape, e.g. the [?&]name=value matcher.
_PARAM_SPAN_TOKEN = "[?&]"

#: Mask abbreviations a branchless implementation might reach for.
_MASK_ABBREVIATIONS = ("***", "…")

#: Characters a mask is spelled with; an f-string literal made only of these is a mask.
_MASK_CHARS = frozenset("".join(_MASK_ABBREVIATIONS))

#: Separators that introduce a value slot: ``k=***`` masks a value, ``k=v***`` decorates one.
_VALUE_SLOT_SEPARATORS = ("=", ":")

#: Every call shape that substitutes a mask for a secret: `.replace`, `re.sub`, `re.subn`.
#: The value says where the replacement sits -- `re.sub(pattern, mask, s)` but `pattern.sub(mask, s)`.
_MASK_ARG_POSITIONS: dict[str, tuple[int, ...]] = {
    "replace": (1,),
    "sub": (0, 1),
    "subn": (0, 1),
}

#: Boundaries a branchless splitter cuts on.
_SPLIT_BOUNDS = ("?", "&", ";", "#")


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


def _nodes_outside_nested_scopes(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """Every node in these statements; a nested ``def``/``class`` BODY is its own scope and is
    skipped, while its defaults, decorators and bases are evaluated here and are walked."""
    pending: list[ast.AST] = list(body)
    while pending:
        node = pending.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending.extend(_enclosing_scope_children(node))
            continue
        pending.extend(ast.iter_child_nodes(node))


def _enclosing_scope_children(node: ast.AST) -> Iterator[ast.AST]:
    """Sub-expressions a nested scope evaluates in the scope that writes it, not its own body."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        yield from node.decorator_list
        yield from node.args.defaults
        for default in node.args.kw_defaults:
            if default is not None:
                yield default
    elif isinstance(node, ast.ClassDef):
        yield from node.decorator_list
        yield from node.bases
        for keyword in node.keywords:
            yield keyword.value


def _own_scope_nodes(func: ast.FunctionDef | ast.AsyncFunctionDef) -> Iterator[ast.AST]:
    """Every node in this function's own body, nested scopes excluded."""
    return _nodes_outside_nested_scopes(func.body)


def _has_own_masking_logic(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the body itself masks: returns/yields a mask, substitutes one, or
    split-rebuilds with a mask abbreviation. A home call is no excuse (#1943)."""
    return _returns_mask(func) or _split_rebuild_mask(func) or _substitutes_mask(func)


def _is_mask_literal(text: str) -> bool:
    """True when a literal part is a mask and nothing else (``"***"``, ``" … "``)."""
    stripped = text.strip()
    return bool(stripped) and all(char in _MASK_CHARS for char in stripped)


def _is_value_slot_mask(text: str) -> bool:
    """True when a literal puts a mask where a value belongs (``=***``, ``token: ***``).

    A separator followed by a field is prose; the same separator followed by the mask
    is a value slot, which is the canonical ``key=***`` redaction shape.
    """
    cut = max(text.rfind(separator) for separator in _VALUE_SLOT_SEPARATORS)
    return cut >= 0 and _is_mask_literal(text[cut + 1 :])


def _carries_mask(text: str) -> bool:
    """True when a literal is a mask itself, or a mask in a value slot after a separator."""
    return _is_mask_literal(text) or _is_value_slot_mask(text)


def _is_mask_value(value: ast.expr | None) -> bool:
    """True for a mask constant, or an f-string built from mask parts and fields only.

    A mask replaces a value; it does not decorate a prose line: ``f"{k}={v}***"`` stays quiet.
    """
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return any(abbr in value.value for abbr in _MASK_ABBREVIATIONS)
    if isinstance(value, ast.JoinedStr):
        literals = [
            part.value
            for part in value.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        ]
        masks = [text for text in literals if _carries_mask(text)]
        prose = [text for text in literals if text.strip() and not _carries_mask(text)]
        return bool(masks) and not prose
    return False


def _returns_mask(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the body returns or yields a mask: a constant, or an f-string part."""
    return any(
        isinstance(node, (ast.Return, ast.Yield)) and _is_mask_value(node.value)
        for node in _own_scope_nodes(func)
    )


def _is_mask_substitution(node: ast.AST) -> bool:
    """True for ``.replace(old, mask)``, ``re.sub(pattern, mask, s)`` and ``pattern.sub(mask, s)``."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    positions = _MASK_ARG_POSITIONS.get(node.func.attr)
    if positions is None:
        return False
    for position in positions:
        if position >= len(node.args):
            continue
        argument = node.args[position]
        if (
            isinstance(argument, ast.Constant)
            and isinstance(argument.value, str)
            and any(abbr in argument.value for abbr in _MASK_ABBREVIATIONS)
        ):
            return True
    return False


def _substitutes_mask(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """True when the body replaces a secret-bearing value with a mask abbreviation."""
    return any(_is_mask_substitution(node) for node in _own_scope_nodes(func))


def _split_rebuild_mask(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Branchless masking: splits a query/URL boundary and joins a mask abbreviation."""
    body = func.body
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    splits = literals = False
    for node in _nodes_outside_nested_scopes(body):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and call_leaf_name(node) == "split"
            and any(isinstance(arg, ast.Constant) and arg.value in _SPLIT_BOUNDS for arg in node.args)
        ):
            splits = True
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            literals = literals or any(abbr in node.value for abbr in _MASK_ABBREVIATIONS)
    return splits and literals


def test_secret_redaction_is_single_homed_in_url_redaction():
    for root in APP_ROOTS:
        for path in sorted(root.rglob("*.py")):
            if path in (REPO_ROOT / HOME, REPO_ROOT / OUTCOME_HOME):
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


def test_a_delegated_body_beside_its_own_mask_reds() -> None:
    """Every return delegating is still no excuse when the body masks on the way (#1943)."""
    src = (
        "from safe_url import url_redaction\n"
        "def mask_url(u):\n"
        "    masked = u.replace('secret', '***')\n"
        "    return url_redaction.redact_url(masked)\n"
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


def test_an_awaited_delegate_stays_green() -> None:
    """An ``await`` of the home call is the same delegation; nothing is hidden by the await."""
    src = (
        "from safe_url import url_redaction\n"
        "async def mask_url(u):\n"
        "    return await url_redaction.redact_url(u)\n"
    )
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []


def test_a_mask_reached_through_await_reds() -> None:
    """A mask in an awaited call's arguments is still this function's own masking."""
    src = "async def mask_url(u, sink):\n    return await sink(u.replace('secret', '***'))\n"
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:1 mask_url() carries its own masking logic"], violations


def test_a_nested_masker_reds_on_the_inner_function_only() -> None:
    """A nested scope is its own function: its mask reds it, and the outer body stays quiet."""
    src = (
        "def mask_url(u):\n"
        "    def inner(value):\n"
        "        return value.replace('secret', '***')\n"
        "    return inner(u)\n"
    )
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:2 inner() carries its own masking logic"], violations


def test_a_mask_in_a_nested_default_reds_the_enclosing_function() -> None:
    """A default expression is evaluated in the ENCLOSING scope, so its mask is the outer's (#1943)."""
    src = (
        "def mask_url(u):\n"
        "    def inner(x=lambda: u.replace('secret', '***')):\n"
        "        return x\n"
        "    return inner()\n"
    )
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:1 mask_url() carries its own masking logic"], violations


def test_a_mask_in_a_nested_decorator_reds_the_enclosing_function() -> None:
    """A decorator expression is evaluated in the enclosing scope too (#1943)."""
    src = (
        "def mask_url(u):\n"
        "    @guard(u.replace('secret', '***'))\n"
        "    def inner():\n"
        "        return u\n"
        "    return inner()\n"
    )
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:1 mask_url() carries its own masking logic"], violations


def test_a_mask_in_a_nested_class_base_reds_the_enclosing_function() -> None:
    """A class base expression is evaluated in the enclosing scope too (#1943)."""
    src = (
        "def mask_url(u):\n"
        "    class Inner(Base(u.replace('secret', '***'))):\n"
        "        pass\n"
        "    return Inner\n"
    )
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:1 mask_url() carries its own masking logic"], violations


def test_a_regex_substitution_mask_reds() -> None:
    """``re.sub`` masks a secret exactly as ``.replace`` does, so it reds the same way."""
    src = 'import re\ndef mask_url(u):\n    return re.sub("secret=[^&]+", "secret=***", u)\n'
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:2 mask_url() carries its own masking logic"], violations


def test_a_compiled_pattern_substitution_mask_reds() -> None:
    """A pre-compiled pattern's ``.sub`` is the same substitution, reached by attribute."""
    src = "def mask_url(pattern, u):\n    return pattern.sub('***', u)\n"
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:1 mask_url() carries its own masking logic"], violations


def test_a_constant_mask_return_reds() -> None:
    """A constant mask is the baseline shape the f-string rule must match (#1943)."""
    src = 'def mask_url(u):\n    return "***"\n'
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:1 mask_url() carries its own masking logic"], violations


def test_an_fstring_mask_return_reds() -> None:
    """``return f"***{secret}"`` masks as surely as the constant does (#1943)."""
    for body in ('    return f"***{secret}"\n', '    return f"{secret}***"\n'):
        src = f"def mask_url(u, secret):\n{body}"
        violations = _masking_violations(Path("probe.py"), ast.parse(src))
        expected = ["probe.py:1 mask_url() carries its own masking logic"]
        assert violations == expected, (body, violations)


def test_a_key_equals_mask_fstring_reds() -> None:
    """The mask sits in the value slot after ``=``, so ``f"{k}=***"`` masks (#1943)."""
    src = 'def mask_url(k):\n    return f"{k}=***"\n'
    violations = _masking_violations(Path("probe.py"), ast.parse(src))
    assert violations == ["probe.py:1 mask_url() carries its own masking logic"], violations


def test_a_non_masking_fstring_return_stays_quiet() -> None:
    """An f-string that only formats is not a mask: the rule reads literals, not values."""
    src = 'def describe(host, port):\n    return f"{host}:{port}"\n'
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []


def test_a_formatted_suffix_is_not_a_mask() -> None:
    """A mask suffix on a prose formatting line decorates it; it is not masking (#1943)."""
    src = 'def describe(k, v):\n    return f"{k}={v}***"\n'
    assert _masking_violations(Path("probe.py"), ast.parse(src)) == []


def test_a_mask_inside_a_lambda_reds() -> None:
    """A lambda body is part of this function, so its mask is this function's mask (#1943)."""
    src = 'def f(u, s):\n    scrub = lambda x: x.replace(x, "***")\n    return scrub(u)\n'
    violations = _masking_violations(Path("p.py"), ast.parse(src))
    assert violations == ["p.py:1 f() carries its own masking logic"], violations


def test_format_and_percent_masks_are_a_documented_blind_shape() -> None:
    """``"***{}".format(x)`` and ``"***%s" % x`` are quiet today; recorded, not closed (#1943)."""
    for src in (
        'def mask_url(u):\n    return "***{}".format(u)\n',
        'def mask_url(u):\n    return "***%s" % u\n',
    ):
        assert _masking_violations(Path("probe.py"), ast.parse(src)) == [], src
