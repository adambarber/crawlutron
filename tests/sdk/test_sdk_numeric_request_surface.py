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
    NUMERIC_BASES,
    assert_bound_reaches_schema_standard,
    assert_door_declared,
    assert_omission_and_null_legal,
    assert_real_number_crosses,
    assert_refuses_boolean,
    base_type,
    door_kinds,
    models_in,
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


_declared_door = assert_door_declared
_refused_boolean = assert_refuses_boolean
_standard_bound = assert_bound_reaches_schema_standard
_crossed_number = assert_real_number_crosses
_legal_omission = assert_omission_and_null_legal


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


@pytest.mark.parametrize("model_name, field_name", _NUMERIC_ROWS, ids=_IDS)
def test_the_numeric_field_declares_a_door(model_name: str, field_name: str) -> None:
    _declared_door(_kinds, model_name, field_name)


@pytest.mark.parametrize("model_name, field_name", _NUMERIC_ROWS, ids=_IDS)
def test_the_door_refuses_a_boolean(model_name: str, field_name: str) -> None:
    _refused_boolean(_MODELS, _kinds, model_name, field_name, require_loc=True)


@pytest.mark.parametrize("model_name, field_name", _NUMERIC_ROWS, ids=_IDS)
def test_a_declared_bound_reaches_the_schema_standard(model_name: str, field_name: str) -> None:
    _standard_bound(_MODELS, model_name, field_name)


@pytest.mark.parametrize("model_name, field_name", _NUMERIC_ROWS, ids=_IDS)
def test_a_real_number_still_crosses(model_name: str, field_name: str) -> None:
    _crossed_number(_MODELS, model_name, field_name)


@pytest.mark.parametrize("model_name, field_name", _NUMERIC_ROWS, ids=_IDS)
def test_omission_and_null_stay_legal(model_name: str, field_name: str) -> None:
    _legal_omission(_MODELS, model_name, field_name)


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
