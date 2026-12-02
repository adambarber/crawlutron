"""Constraint parity: the SDK's hand-kept wire mirrors must bound what the service bounds.

The shape gate compares types and vocabularies; this one compares the numeric and
length bounds, so an SDK mirror cannot accept a body the service refuses with 422.
"""

from __future__ import annotations

import importlib
import pkgutil

import pytest
from pydantic import BaseModel, ValidationError

import crawlutron.models as core_models_package
import crawlutron_sdk.models as sdk_models

#: The constraint names a mirror can drift on; anything else is the shape gate's job.
_BOUNDS = ("max_length", "min_length", "ge", "le", "gt", "lt")


def _core_models() -> dict[str, type[BaseModel]]:
    """Every model the service's models package defines, keyed by class name."""
    found: dict[str, type[BaseModel]] = {}
    for info in pkgutil.walk_packages(core_models_package.__path__, prefix="crawlutron.models."):
        module = importlib.import_module(info.name)
        for attribute in dir(module):
            value = getattr(module, attribute)
            if isinstance(value, type) and issubclass(value, BaseModel) and value.__module__ == info.name:
                found.setdefault(attribute, value)
    return found


def _bound_values(model: type[BaseModel], field_name: str) -> tuple[object, ...]:
    """Declared values of every bound name in ``_BOUNDS`` order; None means undeclared."""
    values: list[object] = []
    for bound in _BOUNDS:
        found: object = None
        for constraint in model.model_fields[field_name].metadata:
            if hasattr(constraint, bound):
                found = getattr(constraint, bound)
                break
        values.append(found)
    return tuple(values)


def _describe(model: type[BaseModel], field_name: str) -> str:
    """Readable bound summary for an assertion message."""
    return ", ".join(
        f"{bound}={value!r}" for bound, value in zip(_BOUNDS, _bound_values(model, field_name), strict=True)
    )


def _mirror_pairs() -> list[tuple[str, type[BaseModel], type[BaseModel]]]:
    """(name, sdk model, core model) for every mirror the two packages both name."""
    cores = _core_models()
    return [(name, getattr(sdk_models, name), cores[name]) for name in sdk_models.__all__ if name in cores]


_PAIRS = _mirror_pairs()


def test_the_mirror_corpus_is_derived_and_not_empty():
    """A silently empty discovery would pass every assertion below it."""
    assert len(_PAIRS) >= 20, f"only {len(_PAIRS)} SDK models matched a service model by name"


@pytest.mark.parametrize(("name", "sdk_model", "core_model"), _PAIRS, ids=[name for name, _, _ in _PAIRS])
def test_every_mirrored_field_declares_the_service_bound(name, sdk_model, core_model):
    for field_name in core_model.model_fields:
        if field_name not in sdk_model.model_fields:
            continue
        assert _bound_values(sdk_model, field_name) == _bound_values(core_model, field_name), (
            f"{name}.{field_name}: the SDK mirror declares [{_describe(sdk_model, field_name)}] but the "
            f"service model declares [{_describe(core_model, field_name)}]; mirror the bound so the SDK "
            f"refuses what the service refuses (#879)"
        )


def test_the_sdk_reaches_the_wire_url_ceiling_the_service_enforces():
    from crawlutron_sdk.models import CrawlRequest

    too_many = [f"https://example.com/{index}" for index in range(501)]
    with pytest.raises(ValidationError):
        CrawlRequest(urls=too_many)
    assert len(CrawlRequest(urls=too_many[:500]).urls or []) == 500


def test_the_sdk_refuses_a_non_positive_watch_interval():
    from crawlutron_sdk.models import WatchState

    row = {
        "watch_id": "w1",
        "url": "https://example.com/",
        "interval_seconds": 0,
        "next_check_at": 0.0,
        "created_at": 0.0,
        "updated_at": 0.0,
    }
    with pytest.raises(ValidationError):
        WatchState(**row)
