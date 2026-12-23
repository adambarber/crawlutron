"""Container, union and path resolution for the shared field-hint owner (#2305).

Every accepted set is derived from the live model: Optional[dict], Mapping, list,
tuple, Annotated and Union paths walk through the single typed annotation table.
"""

from __future__ import annotations

import json
import types
from collections.abc import Mapping
from typing import Annotated, Any, Literal, cast

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.render_options_request import RenderOptionsRequest
from crawlutron.models.render_request import RenderRequest
from crawlutron.service.field_hints import HintEntry, LocRoot, error_hint_for


class _HintItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


class _UnionA(BaseModel):
    model_config = ConfigDict(extra="forbid")
    a1: str


class _UnionB(BaseModel):
    model_config = ConfigDict(extra="forbid")
    b1: str


class _TagA(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["aa"]
    a1: str


class _TagB(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["bb"]
    b1: str


class _EightFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    f0: int = 0
    f1: int = 0
    f2: int = 0
    f3: int = 0
    f4: int = 0
    f5: int = 0
    f6: int = 0
    f7: int = 0


class _SmallModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str | None = None
    headers: dict[str, str] = {}


class _ContainerModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    optional_dict: dict[str, _HintItem] | None = None
    mapping: Mapping[str, _HintItem]
    items: list[_HintItem]
    pair: tuple[_HintItem, ...]
    deeper: dict[str, Annotated[_HintItem, "meta"]]
    annotated_list: list[Annotated[_HintItem, "meta"]]
    optional_annotated: Annotated[dict[str, _HintItem], "meta"] | None = None
    maybe: _HintItem | None = None
    nested: _HintItem | None = None
    u: _UnionA | _UnionB
    du: Annotated[_TagA | _TagB, Field(discriminator="kind")]


_Bare = create_model(
    "_Bare",
    __config__=ConfigDict(extra="forbid"),
    dict_field=(cast("Any", types.GenericAlias(dict, ())), ...),
    list_field=(cast("Any", types.GenericAlias(list, ())), ...),
    tuple_field=(cast("Any", types.GenericAlias(tuple, ())), ...),
)


_VALID = {
    "mapping": {},
    "items": [],
    "pair": [],
    "deeper": {},
    "annotated_list": [],
    "u": {"a1": "x"},
    "du": {"kind": "aa", "a1": "x"},
}


def _errors(**overrides: object) -> list[dict[str, object]]:
    """Real pydantic errors for the container model with valid siblings."""
    payload = {**_VALID, **overrides}
    try:
        _ContainerModel(**payload)
    except ValidationError as error:
        return [dict(err) for err in error.errors()]
    raise AssertionError("expected a validation error")


def _hint(
    err: Mapping[str, object], model: type[BaseModel] = _ContainerModel, root: LocRoot = LocRoot.MODEL
) -> HintEntry:
    return error_hint_for(err, model, root=root)


@pytest.mark.parametrize(
    ("field", "overrides", "key"),
    [
        ("optional_dict", {"optional_dict": {"https://example.com/": {"namex": 1}}}, "https://example.com/"),
        ("mapping", {"mapping": {"https://example.com/": {"namex": 1}}}, "https://example.com/"),
        ("items", {"items": [{"namex": 1}]}, 0),
        ("pair", {"pair": [{"namex": 1}]}, 0),
        ("deeper", {"deeper": {"k": {"namex": 1}}}, "k"),
        ("annotated_list", {"annotated_list": [{"namex": 1}]}, 0),
        ("optional_annotated", {"optional_annotated": {"k": {"namex": 1}}}, "k"),
    ],
)
def test_real_pydantic_container_error_resolves_inner_model(
    field: str, overrides: dict[str, object], key: object
):
    """Real ValidationError.errors() shape: map key str, list/tuple int index, nested Annotated."""
    err = next(e for e in _errors(**overrides) if e["type"] == "extra_forbidden")
    loc = cast("list[object]", err["loc"])
    assert loc[0] == field
    assert loc[1] == key
    assert type(loc[1]) is type(key)
    entry = _hint(err)
    assert entry == HintEntry("name", ("name",))


def test_real_pydantic_union_selects_each_class_name_branch():
    """Undiscriminated union loc carries the branch class name; each branch resolves itself."""
    errors = [e for e in _errors(u={"b1": "y", "b1x": "z"}) if e["type"] == "extra_forbidden"]
    by_branch: dict[str, dict[str, object]] = {}
    for error in errors:
        loc = cast("list[object]", error["loc"])
        if loc[-1] == "b1x":
            by_branch[cast(str, loc[1])] = error
    assert set(by_branch) == {"_UnionA", "_UnionB"}
    a_entry = _hint(by_branch["_UnionA"])
    b_entry = _hint(by_branch["_UnionB"])
    assert (a_entry.hint, a_entry.accepted) == (None, ("a1",))
    assert (b_entry.hint, b_entry.accepted) == ("b1", ("b1",))


def test_real_pydantic_discriminated_tag_label_returns_none_without_crashing():
    """A tagged branch loc uses the discriminator value; an unmapped tag leaves the surface."""
    error = next(e for e in _errors(du={"kind": "aa", "a1": "x", "zzz": 1}) if e["type"] == "extra_forbidden")
    assert error["loc"] == ("du", "aa", "zzz")
    assert _hint(error) == HintEntry(None, None)


def test_union_unknown_label_and_non_string_label_return_none():
    base: dict[str, object] = {"type": "extra_forbidden", "msg": "x", "loc": ["u", "_Missing", "zzz"]}
    assert _hint(base) == HintEntry(None, None)
    assert _hint({**base, "loc": ["u", 7, "zzz"]}) == HintEntry(None, None)
    assert _hint({**base, "loc": ["u", True, "zzz"]}) == HintEntry(None, None)


def test_union_without_model_bearing_member_is_other():
    error = {"type": "extra_forbidden", "loc": ["body", "policy", "scope", "somex"], "msg": "x"}
    assert error_hint_for(error, CrawlRequest, root=LocRoot.BODY) == HintEntry(None, None)
    assert error_hint_for(
        {**error, "loc": ["body", "policy", "scope", "x", "somex"]}, CrawlRequest, root=LocRoot.BODY
    ) == HintEntry(None, None)


def test_dict_with_non_model_value_is_other():
    error = {"type": "extra_forbidden", "loc": ["body", "policy", "headers", "x"], "msg": "x"}
    assert error_hint_for(error, CrawlRequest, root=LocRoot.BODY) == HintEntry(None, None)


def test_non_model_path_omits_parent_fallback_even_under_bound():
    error = {"type": "extra_forbidden", "loc": ["headers", "urll"], "msg": "x"}
    assert _hint(error, _SmallModel) == HintEntry(None, None)
    malformed = {"type": "extra_forbidden", "loc": ["body", ["x"], "urll"], "msg": "x"}
    assert error_hint_for(malformed, _SmallModel, root=LocRoot.BODY) == HintEntry(None, None)


def test_nested_model_field_and_optional_model_unwrap():
    nested_err = {"type": "extra_forbidden", "loc": ["nested", "namex"], "msg": "x"}
    optional_err = {"type": "extra_forbidden", "loc": ["maybe", "namex"], "msg": "x"}
    assert _hint(nested_err) == HintEntry("name", ("name",))
    assert _hint(optional_err) == HintEntry("name", ("name",))


def test_bare_typing_containers_are_other_not_index_error():
    for field in ("dict_field", "list_field", "tuple_field"):
        error = {"type": "extra_forbidden", "loc": ["body", field, "x"], "msg": "x"}
        assert error_hint_for(error, _Bare, root=LocRoot.BODY) == HintEntry(None, None)


def test_render_root_model_vs_body_picks_different_models():
    model_loc = ["options", "timeout_secondsx"]
    body_loc = ["body", *model_loc]
    model_hint = error_hint_for(
        {"type": "extra_forbidden", "loc": model_loc, "msg": "x"}, RenderRequest, root=LocRoot.MODEL
    )
    body_hint = error_hint_for(
        {"type": "extra_forbidden", "loc": body_loc, "msg": "x"}, RenderRequest, root=LocRoot.BODY
    )
    assert model_hint.hint == "timeout_seconds"
    assert model_hint.accepted == tuple(sorted(RenderOptionsRequest.model_fields))
    assert body_hint.hint == "timeout_seconds"
    assert body_hint.accepted == tuple(sorted(RenderOptionsRequest.model_fields))


@pytest.mark.parametrize("loc", [["wrapper", "urll"], ["body", "urll"]])
def test_typed_root_decides_one_leading_segment_strip(loc):
    """No path[0] == "body" heuristic: BODY strips one segment, MODEL never does."""
    error = {"type": "extra_forbidden", "loc": loc, "msg": "x"}
    assert error_hint_for(error, CrawlRequest, root=LocRoot.BODY).hint == "url"
    assert error_hint_for(error, CrawlRequest, root=LocRoot.MODEL) == HintEntry(None, None)


def test_over_bound_hint_keeps_full_key_set_but_omits_accepted():
    entry = _hint({"type": "extra_forbidden", "loc": ["urll"], "msg": "x"}, CrawlRequest)
    assert entry.hint == "url"
    assert entry.accepted is None


def test_exactly_eight_keys_render_but_nine_do_not():
    keys = tuple(sorted(_EightFields.model_fields))
    eight = _hint({"type": "extra_forbidden", "loc": ["f7x"], "msg": "x"}, _EightFields)
    assert eight.hint == "f7"
    assert eight.accepted == keys
    nine = _hint({"type": "extra_forbidden", "loc": ["urll"], "msg": "x"}, CrawlRequest)
    assert nine.hint == "url"
    assert nine.accepted is None


def test_malformed_locations_return_none_never_type_error():
    cases: list[dict[str, object]] = [
        {"type": "extra_forbidden", "loc": [], "msg": "x"},
        {"type": "extra_forbidden", "loc": None, "msg": "x"},
        {"type": "extra_forbidden", "loc": "body", "msg": "x"},
        {"type": "extra_forbidden", "loc": ["body", 5], "msg": "x"},
        {"type": "extra_forbidden", "loc": ["body", None], "msg": "x"},
        {"type": "extra_forbidden", "loc": ["body", ["x"], "y"], "msg": "x"},
        {"type": "extra_forbidden", "loc": [["x"], "y"], "msg": "x"},
        {"type": "extra_forbidden", "loc": [5, "y"], "msg": "x"},
        {"type": "extra_forbidden", "loc": ["items", "0", "namex"], "msg": "x"},
        {"type": "extra_forbidden", "loc": ["items", True, "namex"], "msg": "x"},
        {"type": "extra_forbidden", "loc": ["optional_dict", 1, "namex"], "msg": "x"},
        {"type": "extra_forbidden", "loc": ["items", "namex"], "msg": "x"},
        {"type": "extra_forbidden", "loc": ["unknown", "x"], "msg": "x"},
    ]
    for error in cases:
        loc = cast("list[object]", error["loc"])
        root = LocRoot.BODY if loc and loc[0] == "body" else LocRoot.MODEL
        assert _hint(error, _ContainerModel, root) == HintEntry(None, None)
    assert _hint({"type": "extra_forbidden", "loc": ["urll"], "msg": "x"}, _ContainerModel) == HintEntry(
        None, None
    )


def test_non_extra_and_model_none_return_none():
    assert _hint({"type": "missing", "loc": ["x"], "msg": "x"}) == HintEntry(None, None)
    assert error_hint_for(
        {"type": "extra_forbidden", "loc": ["body", "urll"], "msg": "x"}, None, root=LocRoot.BODY
    ) == HintEntry(None, None)


async def _validation_route_response(
    routes: Mapping[str, object], path: str, method: str, loc: tuple[str, ...]
) -> dict[str, object]:
    """Invoke the validation handler with one real APIRoute and extra-field error."""
    from fastapi.exceptions import RequestValidationError
    from starlette.requests import Request

    from crawlutron_rest.api.exceptions import validation_exception_handler

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "headers": [],
        "query_string": b"",
        "route": routes[path],
    }
    exc = RequestValidationError(
        errors=[{"loc": loc, "msg": "Extra inputs are not permitted", "type": "extra_forbidden"}]
    )
    response = await validation_exception_handler(Request(scope), exc)
    assert response.status_code == 422
    return cast("dict[str, object]", json.loads(bytes(response.body)))


async def _real_routes() -> Mapping[str, object]:
    """Real APIRoute leaves indexed by path from a fresh app."""
    from fastapi.routing import APIRoute

    from crawlutron_rest.api.route_walk import collect_leaves
    from tests._app_factory import serve_fresh_app

    async with serve_fresh_app() as (app, _client):
        return {
            route.path: route for route, _owner in collect_leaves(app.routes) if isinstance(route, APIRoute)
        }


async def test_rest_body_model_resolves_real_body_routes():
    """Real APIRoute endpoints: crawl and render resolve their single BaseModel body."""
    routes = await _real_routes()
    options_keys = tuple(sorted(RenderOptionsRequest.model_fields))

    crawler = await _validation_route_response(routes, "/v1/crawl", "POST", ("body", "urll"))
    assert crawler["message"] == (
        "Request validation failed: 'urll' is not a field of this request; did you mean 'url'?"
    )
    assert crawler["details"] == {
        "errors": [
            {
                "loc": ["body", "urll"],
                "msg": "Extra inputs are not permitted",
                "hint": "url",
            }
        ]
    }
    render = await _validation_route_response(
        routes, "/v1/render", "POST", ("body", "options", "timeout_secondsx")
    )
    assert render["message"] == (
        "Request validation failed: 'timeout_secondsx' is not a field of this request; "
        "did you mean 'timeout_seconds'?"
    )
    assert render["details"] == {
        "errors": [
            {
                "loc": ["body", "options", "timeout_secondsx"],
                "msg": "Extra inputs are not permitted",
                "hint": "timeout_seconds",
                "accepted": list(options_keys),
            }
        ]
    }


async def test_non_body_route_omits_accepted_while_model_route_lists_it():
    """Non-body route yields no accepted keys; the same loc on a model route lists them."""
    routes = await _real_routes()
    jobs = await _validation_route_response(routes, "/v1/jobs", "GET", ("body", "zzz_field"))
    assert jobs["message"] == (
        "Request validation failed: 'zzz_field' is not a field of this request; "
        "accepted fields are listed in the request schema."
    )
    assert jobs["details"] == {
        "errors": [
            {
                "loc": ["body", "zzz_field"],
                "msg": "Extra inputs are not permitted",
                "hint": None,
            }
        ]
    }
    accepted_render = await _validation_route_response(routes, "/v1/render", "POST", ("body", "zzz_field"))
    assert accepted_render["message"] == (
        "Request validation failed: 'zzz_field' is not a field of this request; "
        "accepted fields are listed in the request schema."
    )
    assert accepted_render["details"] == {
        "errors": [
            {
                "loc": ["body", "zzz_field"],
                "msg": "Extra inputs are not permitted",
                "hint": None,
                "accepted": ["options", "url", "urls"],
            }
        ]
    }
