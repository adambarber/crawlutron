"""Extraction and discovery reach the tree only through the content pipeline."""

from __future__ import annotations

import ast
import pathlib
from collections.abc import Callable
from typing import Any, cast

from tests._walk_assertions import assert_detector, assert_stays_clean
from tests._walk_resolution import resolved_call_name
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import (
    SANCTIONED,
    app_trees,
    call_nodes,
    functions,
    offender,
    offender_at,
)
from tests.rules import Bites, Registry, Rule

# --------------------------------------------------------------------------- The content pipeline: one
# dispatch, one discovery call, one projection The browser and HTTP strategies each carried the same

_CONTENT_PIPELINE_OWNER = frozenset({"content_pipeline.py"})  # owner: dispatches the raw extractors


# The terminal-result builders, not the model: result_helpers constructing EngineCrawlResult is where the
# discovered-links fields are DEFINED, which is a different thing from a call site spelling them.
_RESULT_BUILDERS = frozenset(
    {
        "binary_no_text_result",
        "engine_result_from_exception",
        "failed_engine_result",
        "build_engine_result",
        "skipped_engine_result",
        "terminal_engine_result",
    }
)


_DISCOVERY_RESULT_FIELDS = frozenset(
    {"discovered_link_count", "discovered_links", "discovered_links_truncated"}
)


_DISCOVERY_PROJECTION = "discovery_result_fields"


# The discovery projection's one-definition census sits with the rules it guards:
# a second definition would satisfy every structural guard while reintroducing the duplication.


_BUILDER_PARAM_ORDER: dict[str, tuple[str, ...]] | None = None


def _builder_param_order() -> dict[str, tuple[str, ...]]:
    """Declared parameter order per result builder, for binding positional args.

    Read from the live signatures so positional and keyword spellings agree."""
    global _BUILDER_PARAM_ORDER
    if _BUILDER_PARAM_ORDER is None:
        import inspect

        from crawlutron.models.result_factory import (
            binary_no_text_result,
            build_engine_result,
        )
        from crawlutron.transport.results import (
            engine_result_from_exception,
            failed_engine_result,
            skipped_engine_result,
            terminal_engine_result,
        )

        _BUILDER_PARAM_ORDER = {
            name: tuple(inspect.signature(cast("Callable[..., Any]", fn)).parameters)
            for name, fn in {
                "build_engine_result": build_engine_result,
                "binary_no_text_result": binary_no_text_result,
                "engine_result_from_exception": engine_result_from_exception,
                "failed_engine_result": failed_engine_result,
                "skipped_engine_result": skipped_engine_result,
                "terminal_engine_result": terminal_engine_result,
            }.items()
        }
    return _BUILDER_PARAM_ORDER


def _bound_arg_names(call: ast.Call, tree: ast.AST) -> set[str]:
    """The parameter names a call binds: positionally (declared order) and by keyword.

    Binding positionally to the target's declared order makes ``build_engine_result(a, b, c)``
    judge-identical to ``build_engine_result(x=a, y=b, z=c)``.
    """
    callee = resolved_call_name(tree, call).rsplit(".", 1)[-1]
    bound: set[str] = set()
    for index, _arg in enumerate(call.args):
        names = _builder_param_order().get(callee)
        if names and index < len(names):
            bound.add(names[index])
    for keyword in call.keywords:
        if keyword.arg is not None:
            bound.add(keyword.arg)
    return bound


def _respelled_discovery_result_fields_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """Flag discovery fields spelled at a builder call;

    callee names are import-resolved, positional args bind to declared order."""
    offenders: list[str] = []
    for call in call_nodes(tree):
        callee = resolved_call_name(tree, call).rsplit(".", 1)[-1]
        if callee not in _RESULT_BUILDERS:
            continue
        spelled = sorted({name for name in _bound_arg_names(call, tree) if name in _DISCOVERY_RESULT_FIELDS})
        if spelled:
            offenders.append(
                offender_at(
                    path,
                    call,
                    f"{callee} spells {', '.join(spelled)}; "
                    f"spread content_pipeline.discovery_result_fields instead",
                )
            )
    return offenders


DISCOVERED_LINK_RESULT_FIELDS_COME_FROM_THE_PIPELINE = Rule(
    name="discovered-link-result-fields-come-from-the-pipeline",
    find=_respelled_discovery_result_fields_offenders,
    summary=("project the discovery envelope through content_pipeline.discovery_result_fields"),
    excludes=SANCTIONED | _CONTENT_PIPELINE_OWNER,  # owner: projects the fields it defines
    bite=lambda: (
        # The historical shape: the block spelled at the result call.
        Bites(
            "def build(post_fetch, error):\n"
            "    return build_engine_result(\n"
            "        discovered_link_count=post_fetch['discovered_link_count'],\n"
            "        discovered_links=post_fetch['discovered_links'],\n"
            "        error=error,\n"
            "    )\n",
            "discovery_result_fields",
        ),
    ),
    clean=lambda: (
        # The sanctioned spread is not a spelling of individual fields.
        "def build(post_fetch, error):\n"
        "    return build_engine_result(\n"
        "        **discovery_result_fields(post_fetch, classification_evidence=[], error=error),\n"
        "        next_page_url=post_fetch['next_page_url'],\n"
        "    )\n",
        # A discovered-links field that is not a result field is somebody else's.
        "def count(post_fetch):\n"
        "    return stats(discovered_link_count=post_fetch['discovered_link_count'])\n",
    ),
)


def test_discovery_result_projection_has_exactly_one_definition():
    """The projection is one function, so it cannot be forked per strategy.

    Tree-wide for the same reason as the sweeps above: a second definition would
    satisfy every structural guard while reintroducing the exact duplication.
    """
    definitions = [
        offender(path, node.lineno)
        for path, tree in app_trees(exclude=frozenset())
        for node in functions(tree)
        if node.name == _DISCOVERY_PROJECTION
    ]
    assert len(definitions) == 1, f"the discovery projection was defined again: {definitions}"
    assert "packages/core/src/crawlutron/transport/content_pipeline.py" in definitions[0], definitions


# --------------------------------------------------------------------------- P1c: positional discovery fields

_PIPELINE_PATH = REPO_ROOT / "transport" / "rogue_pipeline.py"


def test_positional_discovery_fields_fire():
    """Positional discovery fields at the declared parameter order must offend."""
    source = (
        "def build(post_fetch, attempt, error):\n"
        "    return build_engine_result(\n"
        "        'http://example.com/', None, None, attempt, None, None, None, None, None, None, None,\n"
        "        None, None, None, None,\n"
        "        post_fetch['discovered_link_count'],\n"
        "        post_fetch['discovered_links_truncated'],\n"
        "        post_fetch['discovered_links'],\n"
        "        error=error,\n"
        "    )\n"
    )
    assert_detector(
        _respelled_discovery_result_fields_offenders,
        path=_PIPELINE_PATH,
        fires={source: "discovery_result_fields"},
    )


def test_alias_positional_discovery_fields_fire():
    """An aliased builder with positional discovery fields must offend too."""
    source = (
        "from crawlutron.models.result_factory import build_engine_result as ber\n"
        "def build(post_fetch, attempt, error):\n"
        "    return ber(\n"
        "        'http://example.com/', None, None, attempt, None, None, None, None, None, None, None,\n"
        "        None, None, None, None,\n"
        "        post_fetch['discovered_link_count'],\n"
        "        post_fetch['discovered_links_truncated'],\n"
        "        post_fetch['discovered_links'],\n"
        "        error=error,\n"
        "    )\n"
    )
    assert_detector(
        _respelled_discovery_result_fields_offenders,
        path=_PIPELINE_PATH,
        fires={source: "discovery_result_fields"},
    )


def test_sanctioned_spread_stays_clean():
    """The **discovery_result_fields spread is not a spelling of individual fields."""
    source = (
        "def build(post_fetch, error):\n"
        "    return build_engine_result(\n"
        "        **discovery_result_fields(post_fetch, classification_evidence=[], error=error),\n"
        "        next_page_url=post_fetch['next_page_url'],\n"
        "    )\n"
    )
    assert_stays_clean(_respelled_discovery_result_fields_offenders, (source,), _PIPELINE_PATH)


def test_non_builder_discovery_field_stays_clean():
    """A discovered-links field on a non-builder call is somebody else's."""
    source = (
        "def count(post_fetch):\n"
        "    return stats(discovered_link_count=post_fetch['discovered_link_count'])\n"
    )
    assert_stays_clean(_respelled_discovery_result_fields_offenders, (source,), _PIPELINE_PATH)


RULES = Registry((DISCOVERED_LINK_RESULT_FIELDS_COME_FROM_THE_PIPELINE,))


def test_no_rule_violations():
    """The three extraction modes are dispatched in one module, not per strategy."""
    RULES.check_all_clean()
