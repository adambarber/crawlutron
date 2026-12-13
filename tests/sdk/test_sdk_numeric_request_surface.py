"""Gate: every numeric field the SDK sends refuses a boolean, and agrees with the service.

The SDK mirrors the wire without importing it, so it declares its own door; the surface is
``__all__`` filtered by the ``Request`` suffix rule, each mirrored knob checked both sides.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel

import crawlutron.models as core_models_package
import crawlutron_sdk.models as sdk_models
from tests._numeric_surface import (
    BOOLEAN_DOOR,
    NUMERIC_BASES,
    STRICT_DOOR,
    base_type,
    door_kinds,
    errors,
    models_in,
    nonstandard_bounds,
    nullable,
    payload,
    refusals,
    walk,
)

#: Census pins (2026-12-13): a dropped request model or numeric knob reds here.
_PINNED_REQUEST_MODEL_COUNT = 8
_PINNED_FIELD_COUNT = 3


def _request_models() -> dict[str, type[BaseModel]]:
    """Every SDK request model: the ``__all__`` surface filtered by the suffix rule."""
    return {
        name: model
        for name in sdk_models.__all__
        if isinstance(model := getattr(sdk_models, name), type)
        and issubclass(model, BaseModel)
        and name.endswith("Request")
        and model.__module__ == sdk_models.__name__
    }


_REQUESTS = _request_models()
_CORE_MODELS = models_in(core_models_package)
_MODELS, _NUMERIC_ROWS = walk(list(_REQUESTS.values()))
_IDS = [f"{model}.{field}" for model, field in _NUMERIC_ROWS]


def _kinds(model_name: str, field_name: str) -> frozenset[str]:
    return door_kinds(_MODELS[model_name].model_fields[field_name])


def _core_mirror(model_name: str) -> type[BaseModel] | None:
    return _CORE_MODELS.get(model_name)


def test_the_census_visits_every_request_model() -> None:
    """Kills a renamed request model: the suffix rule would drop it from the walk."""
    assert len(_REQUESTS) == _PINNED_REQUEST_MODEL_COUNT
    assert set(_REQUESTS) == set(_MODELS)


def test_the_census_covers_every_numeric_field() -> None:
    """Kills a partial walk: the pinned count, plus a direct scan of every request model."""
    expected = {
        (name, field_name)
        for name, model in _MODELS.items()
        for field_name, field in model.model_fields.items()
        if base_type(field.annotation) in NUMERIC_BASES
    }
    direct = {
        (name, field_name)
        for name, model in _REQUESTS.items()
        for field_name, field in model.model_fields.items()
        if base_type(field.annotation) in NUMERIC_BASES
    }
    assert len(_NUMERIC_ROWS) == _PINNED_FIELD_COUNT
    assert set(_NUMERIC_ROWS) == expected
    assert direct <= set(_NUMERIC_ROWS)


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_the_numeric_field_declares_a_door(model_name: str, field_name: str) -> None:
    """Kills a bare ``int`` field: a client could then send ``true`` as a count."""
    assert _kinds(model_name, field_name)


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_the_door_refuses_a_boolean(model_name: str, field_name: str) -> None:
    """Kills a door that is declared but does not fire: the loc and the message both red."""
    model = _MODELS[model_name]
    caught = refusals(model, field_name, True)
    assert caught, f"{model_name}.{field_name} accepted True"
    assert caught[0]["loc"][:1] == (field_name,)
    if BOOLEAN_DOOR in _kinds(model_name, field_name):
        assert "boolean" in " ".join(str(error["msg"]) for error in caught)
    else:
        assert STRICT_DOOR in _kinds(model_name, field_name)
        assert any(str(error["type"]).endswith("_type") for error in caught), caught


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_a_declared_bound_reaches_the_schema_standard(model_name: str, field_name: str) -> None:
    """Kills a bound declared after the door: it would land as ``ge``, not ``minimum``."""
    assert nonstandard_bounds(_MODELS[model_name], field_name) == []


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_a_real_number_still_crosses(model_name: str, field_name: str) -> None:
    """Kills an over-broad door: a legal number (not the boolean) must still validate."""
    field = _MODELS[model_name].model_fields[field_name]
    assert not refusals(_MODELS[model_name], field_name, 5.0 if base_type(field.annotation) is float else 5)


@pytest.mark.parametrize(("model_name", "field_name"), _NUMERIC_ROWS, ids=_IDS)
def test_omission_and_null_stay_legal(model_name: str, field_name: str) -> None:
    """Kills a door that turns an absent or explicit ``null`` knob into a client crash."""
    model = _MODELS[model_name]
    field = model.model_fields[field_name]
    body = payload(model, field_name, None)
    del body[field_name]
    named = [error["type"] for error in errors(model, body) if error["loc"][:1] == (field_name,)]
    assert named == (["missing"] if field.is_required() else []), named
    if nullable(field):
        assert not refusals(model, field_name, None)


def test_a_mirrored_numeric_knob_refuses_the_same_boolean_in_both_packages() -> None:
    """Kills one package tightening while the other lags: both must refuse the boolean."""
    pairs = [
        (model_name, field_name, mirror)
        for model_name in _REQUESTS
        if (mirror := _core_mirror(model_name)) is not None
        for field_name in mirror.model_fields
        if field_name in _REQUESTS[model_name].model_fields
        and base_type(mirror.model_fields[field_name].annotation) in NUMERIC_BASES
    ]
    assert pairs, "no mirrored numeric knob was found, so the parity row proves nothing"
    for model_name, field_name, mirror in pairs:
        assert refusals(_REQUESTS[model_name], field_name, True), f"sdk {model_name}.{field_name}"
        assert refusals(mirror, field_name, True), f"core {model_name}.{field_name}"
