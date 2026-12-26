"""The one walk that names every environment knob a production reader consumes.

The fail-loud settings gate reads the committed render, so a name no reader consumes
never looks recognized; re-render with ``--render`` (#2275).
"""

from __future__ import annotations

import ast
import operator
import pathlib
from collections.abc import Iterable, Iterator, Mapping, Sequence

from crawlutron.config import env as config_env
from scripts.ast_scopes import is_body_owner
from scripts.generated_document import checker
from scripts.site.entry import run_as_program
from scripts.walk_primitives import canonical_tree, discovered_files
from utils.paths import APP_ROOTS, REPO_ROOT
from utils.site_model import SiteRefusal

#: Where the render lands by default: production imports it, so the walk cannot import tests.
#: A reader monkeypatches this name, so ``main`` reads it at call time, never at import.
DOC = REPO_ROOT / "packages/core/src/crawlutron/config/env_reader_keys.py"
#: The one line compare mode prints when the committed manifest is stale.
DRIFT_VERDICT = "committed manifest differs from the generated reader walk"
#: The prefix every knob shares: the census and the render agree by construction.
PREFIX = "CRAWLUTRON_"

#: Doors on the env surface that take no knob name: the bounds check and the write face.
_NON_READER_DOORS = frozenset({"in_range", "set_env_int", "set_env_text"})


def _declared_env_doors() -> frozenset[str]:
    """The reader faces ``crawlutron.config.env`` declares, minus its non-read faces."""
    return frozenset(config_env.__all__) - _NON_READER_DOORS


#: Every call whose arguments name the knob it reads, including the raw ``os.getenv`` form
READER_CALL_NAMES = frozenset({*_declared_env_doors(), "get", "getenv", "_setting_choice"})

#: The raw mapping forms that name their knob as a subscript key, not a call argument.
_RAW_MAPPING_NAMES = frozenset({"environ", "os.environ"})


def _parent_map(root: ast.AST) -> dict[int, ast.AST]:
    """Every node's parent by identity, so a string literal can walk outward."""
    return {id(child): node for node in ast.walk(root) for child in ast.iter_child_nodes(node)}


def _ancestors(node: ast.AST, parents: Mapping[int, ast.AST]) -> Iterator[ast.AST]:
    """Every ancestor of ``node``, nearest first."""
    current = parents.get(id(node))
    while current is not None:
        yield current
        current = parents.get(id(current))


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Local name -> imported name, so ``from ... import get_env_int as gei`` resolves."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                aliases[alias.asname or top] = alias.name.split(".")[-1]
    return aliases


def _first_statement(scope: ast.AST) -> ast.stmt | None:
    """The first statement of a body-owning node, or None when it owns no body."""
    if not is_body_owner(scope):
        return None
    return scope.body[0] if scope.body else None


def _call_name(call: ast.Call, aliases: Mapping[str, str]) -> str | None:
    """The call's final name, resolved through the module's import aliases."""
    func = call.func
    if isinstance(func, ast.Attribute):
        return aliases.get(func.attr, func.attr)
    if isinstance(func, ast.Name):
        return aliases.get(func.id, func.id)
    return None


def reader_reference(tree: ast.AST, node: ast.Constant) -> str | None:
    """The knob name ``node`` reaches through a reader call or subscript, or None.

    A bare string that opens a block is a docstring or an event label, never a read.
    """
    # The cheap prefix test comes first: a literal that is not a knob builds no index.
    if not isinstance(node.value, str) or not node.value.startswith(PREFIX):
        return None
    parents = _parent_map(tree)
    aliases = _aliases(tree)
    expression = parents.get(id(node))
    scope = parents.get(id(expression)) if expression is not None else None
    if isinstance(expression, ast.Expr) and expression.value is node and scope is not None:
        if _first_statement(scope) is expression:
            return None
    for ancestor in _ancestors(node, parents):
        if isinstance(ancestor, ast.Call) and _call_name(ancestor, aliases) in READER_CALL_NAMES:
            return node.value
        if (
            isinstance(ancestor, ast.Subscript)
            and ancestor.slice is node
            and ast.unparse(ancestor.value) in _RAW_MAPPING_NAMES
        ):
            return node.value
    return None


def consumed_names(trees: Iterable[tuple[pathlib.Path, ast.Module]]) -> frozenset[str]:
    """Every ``CRAWLUTRON_*`` name the given trees read from the environment."""
    names: set[str] = set()
    for _path, tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant):
                reference = reader_reference(tree, node)
                if reference is not None:
                    names.add(reference)
    return frozenset(names)


def app_trees() -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """``(path, tree)`` for every module under the uv workspace's app roots."""
    return tuple(
        (path, canonical_tree(path)) for root in APP_ROOTS for path in discovered_files(root, "*.py")
    )


def script_trees() -> tuple[tuple[pathlib.Path, ast.Module], ...]:
    """``(path, tree)`` for ``scripts``: the image-build readers that export a knob."""
    scripts = REPO_ROOT / "scripts"
    return tuple((path, canonical_tree(path)) for path in discovered_files(scripts, "*.py"))


def app_consumed_names() -> frozenset[str]:
    """Every knob name the app surface reads; an empty walk is a refusal, not a set."""
    return _refuse_empty(consumed_names(app_trees()))


def script_consumed_names() -> frozenset[str]:
    """Every knob name a build-time script reads, which is honoured but not served."""
    return _refuse_empty(consumed_names(script_trees()))


def _refuse_empty(names: frozenset[str]) -> frozenset[str]:
    """Refuse an empty walk: with no name, every key would look unknown."""
    if not names:
        raise RuntimeError("the reader walk found no knob: every key would look unknown")
    return names


#: One literal default read site: repo-relative path, 1-based line, evaluated default.
type EnvReadSite = tuple[str, int, object]

#: Constant arithmetic the default evaluator understands (``1 * 1024 * 1024 * 1024``).
_ARITH = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}

#: Sentinel: the expression is not a literal or constant-arithmetic default.
_UNRESOLVED = object()


def _literal(node: ast.expr | None, constants: Mapping[str, object]) -> object:
    """A literal/arithmetic default value, or ``_UNRESOLVED`` when it is not one."""
    if node is None:
        return _UNRESOLVED
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        return constants.get(node.id, _UNRESOLVED)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _literal(node.operand, constants)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return -value
        return _UNRESOLVED
    if isinstance(node, ast.BinOp) and type(node.op) in _ARITH:
        left = _literal(node.left, constants)
        right = _literal(node.right, constants)
        if (
            isinstance(left, (int, float))
            and isinstance(right, (int, float))
            and not isinstance(left, bool)
            and not isinstance(right, bool)
        ):
            return _ARITH[type(node.op)](left, right)
        return _UNRESOLVED
    if isinstance(node, ast.Tuple):
        values = tuple(_literal(item, constants) for item in node.elts)
        return values if not any(value is _UNRESOLVED for value in values) else _UNRESOLVED
    if isinstance(node, ast.Dict):
        keys = tuple(_literal(key, constants) for key in node.keys)
        values = tuple(_literal(value, constants) for value in node.values)
        if any(key is _UNRESOLVED or value is _UNRESOLVED for key, value in zip(keys, values, strict=True)):
            return _UNRESOLVED
        return dict(zip(keys, values, strict=True))
    return _UNRESOLVED


def _module_constants(tree: ast.Module) -> dict[str, object]:
    """Module-level literal constants, in source order so earlier names resolve."""
    constants: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target, value_node = node.targets[0].id, node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
            target, value_node = node.target.id, node.value
        else:
            continue
        value = _literal(value_node, constants)
        if value is not _UNRESOLVED:
            constants[target] = value
    return constants


def _reader_call_knob(call: ast.Call, constants: Mapping[str, object]) -> tuple[str, object] | None:
    """The knob named by a reader call's positional argument and its literal default, if any."""
    for index, arg in enumerate(call.args):
        if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
            continue
        if not arg.value.startswith(PREFIX):
            continue
        default_node = next((kw.value for kw in call.keywords if kw.arg == "default"), None)
        if default_node is None and len(call.args) > index + 1:
            default_node = call.args[index + 1]
        return arg.value, _literal(default_node, constants)
    return None


def _reader_calls(tree: ast.Module) -> Iterator[ast.Call]:
    """Every call node in ``tree`` that goes through an env reader face, aliases resolved."""
    aliases = _aliases(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _call_name(node, aliases) in READER_CALL_NAMES:
            yield node


def reader_knob_names(tree: ast.Module) -> frozenset[str]:
    """Every knob name a reader call in ``tree`` names directly in its positional arguments."""
    names: set[str] = set()
    for node in _reader_calls(tree):
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith(PREFIX):
                names.add(arg.value)
    return frozenset(names)


def _default_roots(root: pathlib.Path) -> tuple[pathlib.Path, ...]:
    """The app import roots plus ``scripts`` under ``root`` that default walks read."""
    names = tuple(path.relative_to(REPO_ROOT).as_posix() for path in APP_ROOTS)
    return tuple(root / name for name in names) + (root / "scripts",)


def default_site_index(
    root: pathlib.Path = REPO_ROOT,
    roots: Sequence[pathlib.Path] | None = None,
) -> dict[str, tuple[EnvReadSite, ...]]:
    """Every knob's literal default read sites ``(relative path, line, default)`` under ``roots``."""
    bases = _default_roots(root) if roots is None else roots
    index: dict[str, list[EnvReadSite]] = {}
    for base in bases:
        for path in discovered_files(base, "*.py"):
            tree = canonical_tree(path)
            constants = _module_constants(tree)
            relative = path.relative_to(root).as_posix()
            for node in _reader_calls(tree):
                found = _reader_call_knob(node, constants)
                if found is None:
                    continue
                knob, default = found
                if default is _UNRESOLVED or default is None:
                    continue
                index.setdefault(knob, []).append((relative, node.lineno, default))
    return {knob: tuple(sites) for knob, sites in index.items()}


def _manifest_doc() -> str:
    """The generated module's own docstring: what it is and how to re-render it."""
    return (
        "The environment knobs a production reader consumes, rendered by a scripts walk.\n\n"
        "Never hand-edited: the drift gate re-renders and compares; repair it with\n"
        "``.venv/bin/python -m scripts.env_knob_walk --render`` (#2275).\n"
    )


def _quoted(text: str) -> str:
    """The literal the project formatter leaves alone: double quotes unless the text has one."""
    if '"' in text:
        return f"'{text}'"
    return f'"{text}"'


def render() -> str:
    """The manifest module text: the sorted reader set plus the gate's own verdict line."""
    rows = "\n".join(f'        "{name}",' for name in sorted(app_consumed_names() | script_consumed_names()))
    return (
        f'"""{_manifest_doc()}"""\n'
        "\n"
        "from __future__ import annotations\n"
        "\n"
        "#: The drift gate quotes this text when the committed render is stale (#2275).\n"
        f"DRIFT_VERDICT = {_quoted(DRIFT_VERDICT)}\n"
        "\n"
        "#: The one prefix every knob shares: the census and the render agree by construction.\n"
        f"ENV_KEY_PREFIX = {_quoted(PREFIX)}\n"
        "\n"
        "#: Every ``CRAWLUTRON_*`` name a production reader passes to an environment door.\n"
        "RECOGNIZED_ENV_NAMES: frozenset[str] = frozenset(\n"
        "    {\n"
        f"{rows}\n"
        "    }\n"
        ")\n"
    )


main = checker(default=lambda: DOC, render=render, refusal=SiteRefusal, verdict=DRIFT_VERDICT)


run_as_program(globals())
