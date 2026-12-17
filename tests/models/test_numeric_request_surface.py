"""Gate: every numeric field the service parses from a caller body refuses a boolean.

The surface is DERIVED (MCP ``request_model`` roster union REST ``payload`` models, walked
through nested models); each numeric field gets the declared-door row and the fires row.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import types
from typing import Annotated

import pytest
from pydantic import BaseModel, BeforeValidator, create_model
from pydantic.fields import FieldInfo

import crawlutron_rest.api as rest_api
from crawlutron.models.numeric_knob import refuse_boolean_numeric
from crawlutron_mcp.registry import TOOL_SPECS
from tests._numeric_surface import (
    BOOLEAN_DOOR,
    NUMERIC_BASES,
    STRICT_DOOR,
    base_type,
    door_kinds,
    errors,
    nonstandard_bounds,
    nullable,
    payload,
    refusals,
    walk,
)

#: Census pins (2026-12-13): a walk that loses a root or a field reds against these.
_PINNED_TOOL_COUNT = 18
#: 22 = 21 + CrawlChunkingConfig reached via CrawlPolicy.chunking (#783); it adds no numeric field.
_PINNED_MODEL_COUNT = 22
_PINNED_FIELD_COUNT = 18
#: A DECLARED table, so the walk is compared against a hand-kept source rather than
#: against its own output: pydantic fields of the 18 request models reached from both doors.
_PINNED_ROWS: frozenset[tuple[str, str]] = frozenset(
    {
        ("CrawlPolicyLimits", "challenge_wait_seconds"),
        ("CrawlPolicyLimits", "max_content_length_bytes"),
        ("CrawlPolicyLimits", "max_depth"),
        ("CrawlPolicyLimits", "max_discovered_links"),
        ("CrawlPolicyLimits", "max_pages"),
        ("CrawlPolicyLimits", "max_retries"),
        ("CrawlPolicyLimits", "max_rps"),
        ("CrawlPolicyLimits", "timeout_seconds"),
        ("CrawlPolicyLimits", "total_url_budget_seconds"),
        ("CrawlRequest", "changed_since"),
        ("JobListRequest", "limit"),
        ("JobListRequest", "offset"),
        ("KeyCreateRequest", "max_concurrency"),
        ("KeyCreateRequest", "max_pages"),
        ("RenderOptionsRequest", "max_retries"),
        ("RenderOptionsRequest", "timeout_seconds"),
        ("SearchRequest", "limit"),
        ("WatchCreateRequest", "interval_seconds"),
    }
)
#: A request model the REST door reaches only through Query params, so only the
#: MCP roster derives it -- its presence proves the roster half is load-bearing.
_ROSTER_ONLY_MODEL = "JobListRequest"


def _mcp_request_models() -> dict[str, type[BaseModel]]:
    """The models the MCP roster declares as each tool's ``request_model``."""
    return {spec.request_model.__name__: spec.request_model for spec in TOOL_SPECS}


def _resolve_annotation(module: types.ModuleType, node: ast.expr) -> object:
    """Resolve a ``payload`` annotation node in its own module's namespace."""
    if isinstance(node, ast.Name):
        return getattr(module, node.id, None)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return getattr(getattr(module, node.value.id, None), node.attr, None)
    raise AssertionError(f"unreadable payload annotation {ast.dump(node)} in {module.__name__}")


def _rest_payload_models() -> dict[str, type[BaseModel]]:
    """The models the REST routers parse from a body, read off their ``payload`` args."""
    found: dict[str, type[BaseModel]] = {}
    for info in pkgutil.walk_packages(rest_api.__path__, prefix="crawlutron_rest.api."):
        module = importlib.import_module(info.name)
        for node in ast.walk(ast.parse(inspect.getsource(module))):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for argument in [*node.args.args, *node.args.kwonlyargs]:
                if argument.arg != "payload" or argument.annotation is None:
                    continue
                model = _resolve_annotation(module, argument.annotation)
                if not (isinstance(model, type) and issubclass(model, BaseModel)):
                    raise AssertionError(f"payload on {info.name} is not a model: {model!r}")
                found[model.__name__] = model
    return found


_ROOTS = _rest_payload_models()
_ROOTS.update(_mcp_request_models())
_MODELS, _NUMERIC_ROWS = walk(list(_ROOTS.values()))
_IDS = [f"{model}.{field}" for model, field in _NUMERIC_ROWS]


def _field(model_name: str, field_name: str) -> tuple[type[BaseModel], FieldInfo]:
    model = _MODELS[model_name]
    return model, model.model_fields[field_name]


def _kinds(model_name: str, field_name: str) -> frozenset[str]:
    return door_kinds(_MODELS[model_name].model_fields[field_name], refuse_boolean_numeric)


def test_the_roster_pins_every_mcp_tool() -> None:
    """Kills a dropped roster entry: the tool count and the Query-only model both red."""
    assert len(TOOL_SPECS) == _PINNED_TOOL_COUNT
    assert _ROSTER_ONLY_MODEL in _mcp_request_models()


def test_the_census_visits_every_derived_model() -> None:
    """Kills a walk that silently stops early: every seed is visited and the count is pinned."""
    assert len(_MODELS) == _PINNED_MODEL_COUNT
    assert set(_ROOTS) <= set(_MODELS)


def test_the_census_covers_every_numeric_field() -> None:
    """Kills a partial walk: compared against a DECLARED table, never its own output."""
    assert set(_NUMERIC_ROWS) == set(_PINNED_ROWS)
    assert len(_NUMERIC_ROWS) == _PINNED_FIELD_COUNT
    direct = {
        (model.__name__, field_name)
        for model in _ROOTS.values()
        for field_name, field in model.model_fields.items()
        if base_type(field.annotation) in NUMERIC_BASES
    }
    assert direct <= set(_NUMERIC_ROWS), direct - set(_NUMERIC_ROWS)


def test_response_and_state_models_stay_outside_the_request_surface() -> None:
    """Kills a walk that follows a response model: we write those, callers do not."""
    assert "WatchState" not in _MODELS
    assert not [name for name in _MODELS if name.endswith(("Response", "State"))]


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_the_numeric_field_declares_a_door(model_name: str, field_name: str) -> None:
    """Kills a bare ``int`` field: no declared door means no yes/no refusal at all."""
    assert _kinds(model_name, field_name)


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_the_door_refuses_a_boolean(model_name: str, field_name: str) -> None:
    """Kills a door that is declared but does not fire: the loc and the message both red."""
    model, _ = _field(model_name, field_name)
    caught = refusals(model, field_name, True)
    assert caught, f"{model_name}.{field_name} accepted True"
    if BOOLEAN_DOOR in _kinds(model_name, field_name):
        assert "boolean" in " ".join(str(error["msg"]) for error in caught)
    else:
        assert STRICT_DOOR in _kinds(model_name, field_name)
        assert any(str(error["type"]).endswith("_type") for error in caught), caught


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_a_declared_bound_reaches_the_schema_standard(model_name: str, field_name: str) -> None:
    """Kills a bound declared after the door: it would land as ``ge``, not ``minimum``."""
    model, _ = _field(model_name, field_name)
    assert nonstandard_bounds(model, field_name) == []


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_a_real_number_still_crosses(model_name: str, field_name: str) -> None:
    """Kills an over-broad door: a legal number (not the boolean) must still validate."""
    model, field = _field(model_name, field_name)
    assert not refusals(model, field_name, 5.0 if base_type(field.annotation) is float else 5)


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_omission_and_null_stay_legal(model_name: str, field_name: str) -> None:
    """Kills a door that turns an absent or explicit ``null`` knob into a crash."""
    model, field = _field(model_name, field_name)
    body = payload(model, field_name, None)
    del body[field_name]
    named = [error["type"] for error in errors(model, body) if error["loc"][:1] == (field_name,)]
    assert named == (["missing"] if field.is_required() else []), named
    if nullable(field):
        assert not refusals(model, field_name, None)


@pytest.mark.parametrize(
    ("model_name", "field_name"),
    [row for row in _NUMERIC_ROWS if BOOLEAN_DOOR in _kinds(*row)],
    ids=[f"{model}.{field}" for model, field in _NUMERIC_ROWS if BOOLEAN_DOOR in _kinds(model, field)],
)
def test_a_numeric_string_still_crosses_a_boolean_door(model_name: str, field_name: str) -> None:
    """Kills a door that refuses every string: the boolean is the only refused kind."""
    model, _ = _field(model_name, field_name)
    assert not refusals(model, field_name, "5")


def test_a_door_inside_the_union_branch_is_still_seen() -> None:
    """The trap the walk is built around: ``Optional[NumericInt]`` hides it from ``metadata``."""
    field = UnionShaped.model_fields["limit"]
    assert not any(isinstance(item, BeforeValidator) for item in field.metadata)
    assert door_kinds(field, refuse_boolean_numeric) == frozenset({BOOLEAN_DOOR})


UnionShaped = create_model(
    "UnionShaped",
    __doc__="A door written INSIDE the union branch, the shape the metadata list cannot see.",
    limit=(Annotated[int, BeforeValidator(refuse_boolean_numeric)] | None, None),
)
