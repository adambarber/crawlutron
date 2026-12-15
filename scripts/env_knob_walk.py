"""The one walk that names every environment knob a production reader consumes.

The fail-loud settings gate reads the committed render, so a name no reader consumes
never looks recognized; re-render with ``--render`` (#2275).
"""

from __future__ import annotations

import ast
import pathlib
import sys
from collections.abc import Iterable, Iterator, Mapping

from crawlutron.config import env as config_env
from scripts.ast_scopes import is_body_owner
from scripts.generated_doc import run
from scripts.walk_primitives import canonical_tree, discovered_files
from utils.paths import APP_ROOTS, REPO_ROOT

#: Where the render lands by default: production imports it, so the walk cannot import tests.
#: A reader monkeypatches this name, so ``main`` reads it at call time, never at import.
DOC = REPO_ROOT / "packages/core/src/crawlutron/config/env_reader_keys.py"
#: The one line compare mode prints when the committed manifest is stale.
DRIFT_VERDICT = "committed manifest differs from the generated reader walk"
#: The prefix every knob shares: the census and the render agree by construction.
PREFIX = "CRAWLUTRON_"

#: Doors on the env surface that take no knob name: the bounds check and the write face.
_NON_READER_DOORS = frozenset({"in_range", "set_env_int"})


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


def main(argv: list[str], document: pathlib.Path | None = None) -> int:
    """Rewrite the manifest with ``--render``, or report whether the given path is live."""
    return run(document or DOC, render, argv, verdict=DRIFT_VERDICT, live="matches the generated reader walk")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
