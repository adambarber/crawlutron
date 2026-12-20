"""The SDK's status table covers every status the service can emit: a hand mirror is only
safe while complete, so this derives the statuses from the live tree and fails on drift (#879 T4).
"""

from __future__ import annotations

import ast

import pytest

from crawlutron_sdk.errors import (
    CrawlutronClientError,
    CrawlutronError,
    CrawlutronServerError,
    error_from_response,
)
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

CORE_SOURCE = REPO_ROOT / "packages/core/src/crawlutron"


def _constant_int(node: ast.expr | None) -> int | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int):
        return node.value
    return None


def _constant_str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def refusal_statuses() -> dict[int, str | None]:
    """``{status: code}`` for every refusal class declared in ``service/errors.py``.

    A refusal whose code is computed at the raise site (``AuthRefusal``) contributes
    its status with ``code=None``: coverage still matters, the code is not fixed.
    """
    found: dict[int, str | None] = {}
    errors_source = next(
        iter(discovered_files(CORE_SOURCE / "service", "errors.py", include_content=True).values())
    )
    for cls in [node for node in ast.parse(errors_source).body]:
        if not isinstance(cls, ast.ClassDef):
            continue
        for call in ast.walk(cls):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "__init__"
                and isinstance(call.func.value, ast.Call)
                and isinstance(call.func.value.func, ast.Name)
                and call.func.value.func.id == "super"
            ):
                continue
            status = _constant_int(call.args[0]) if call.args else None
            if status is None:
                continue
            found.setdefault(status, _constant_str(call.args[1]) if len(call.args) > 1 else None)
    return found


def direct_statuses() -> dict[int, str | None]:
    """``{status: code}`` for every direct ``DomainError(<status>, <code>, ...)`` raise."""
    found: dict[int, str | None] = {}
    for source in discovered_files(CORE_SOURCE, "*.py", include_content=True).values():
        for node in ast.walk(ast.parse(source)):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id != "DomainError" or not node.args:
                continue
            status = _constant_int(node.args[0])
            if status is None:
                continue
            found.setdefault(status, _constant_str(node.args[1]) if len(node.args) > 1 else None)
    return found


def emitted_statuses() -> dict[int, str | None]:
    return {**refusal_statuses(), **direct_statuses()}


def test_the_derivation_finds_the_service_statuses() -> None:
    """Vacuity guard: an empty derivation would let the parity test pass on nothing."""
    statuses = emitted_statuses()
    assert {401, 404, 409, 422, 429, 502, 503, 504} <= set(statuses), sorted(statuses)


def _error_for(status: int, code: str | None):
    return error_from_response(status, {"code": code or "x", "message": "x"})


@pytest.mark.parametrize(("status", "code"), sorted(emitted_statuses().items()))
def test_every_emitted_status_has_an_explicit_sdk_class(status: int, code: str | None) -> None:
    error = _error_for(status, code)
    assert type(error) is not CrawlutronError, (
        f"status {status} ({code}) fell back to the base error: add a class for it"
    )
    assert error.status_code == status, (type(error).__name__, error.status_code)
    if code is not None:
        assert error.code == code, "the SDK must preserve the service's envelope code"


@pytest.mark.parametrize(("status", "code"), sorted(emitted_statuses().items()))
def test_every_emitted_status_is_catchable_by_family(status: int, code: str | None) -> None:
    error = _error_for(status, code)
    family = CrawlutronClientError if 400 <= status < 500 else CrawlutronServerError
    assert isinstance(error, family), (status, type(error).__name__, family.__name__)


def test_a_gateway_timeout_is_its_own_class_not_an_internal_error() -> None:
    """The service emits 504 ``effect_timeout`` (``service/effects.py``); reporting it
    as ``internal_server_error`` misstates a timeout as a server bug."""
    error = error_from_response(504, {"code": "effect_timeout", "message": "x"})
    assert type(error).code == "effect_timeout", (type(error).__name__, type(error).code)
    assert isinstance(error, CrawlutronServerError)
