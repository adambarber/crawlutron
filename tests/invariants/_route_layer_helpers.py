"""Shared predicates for the route-governance invariants: who guards a mounted route,
and whether its handler really authenticates.

Both detectors read these, so the two walks can never disagree about what "governed" means.
"""

from __future__ import annotations

from collections.abc import Callable
from dis import Instruction, get_instructions
from pathlib import Path
from types import CodeType

from fastapi.routing import APIRoute

from crawlutron_rest.api.caller_auth import get_caller_identity
from crawlutron_rest.api.route_layer import (
    ADMIN_GUARD_NAME,
    GUARD_NAME,
    OPERATOR_GUARD_NAME,
)
from tests.chokepoint_paths import relative_posix

#: The identity door a handler awaits to learn who called.
_IDENTITY_DOOR = get_caller_identity.__name__

#: Guards that refuse a credential-free caller before the request reaches the handler.
_HARD_GUARDS = frozenset({GUARD_NAME, ADMIN_GUARD_NAME})

#: The soft gate answers 200 on a miss, so it refuses nothing on its own.
_SOFT_GUARDS = frozenset({OPERATOR_GUARD_NAME})

#: Instructions inspected after an identity-door load: ``CALL`` then ``GET_AWAITABLE``.
_AWAIT_WINDOW = 6


def _offender_module(route: APIRoute) -> str:
    """The source file the route's endpoint lives in, relative to the repo root.

    Reads the endpoint's own code object: the file+line the defect is at.
    """
    filename = Path(route.endpoint.__code__.co_filename).resolve()
    try:
        return relative_posix(filename)
    except ValueError:
        return filename.as_posix()


def _guard_names(route: APIRoute) -> set[str]:
    """The dependency function names the route's dependant tree carries."""
    names: set[str] = set()
    for dep in route.dependant.dependencies:
        if dep.call is not None:
            names.add(dep.call.__name__)
    return names


def _route_carries_hard_guard(route: APIRoute) -> bool:
    """Whether a guard in the route's dependency tree refuses anonymous callers."""
    return bool(_guard_names(route) & _HARD_GUARDS)


def _live_instructions(code: CodeType) -> tuple[Instruction, ...]:
    """The instructions the compiler kept; code it proved dead is not among them."""
    return tuple(get_instructions(code))


def _calls_and_awaits_the_identity_door(code: CodeType) -> bool:
    """The handler awaits the identity door, so the call is live at request time.

    ``co_names`` is not evidence: it lists the names of dead branches too, and a
    mention that is never called authenticates nobody.
    """
    instructions = _live_instructions(code)
    for index, instruction in enumerate(instructions):
        if instruction.argval != _IDENTITY_DOOR:
            continue
        tail = instructions[index + 1 : index + _AWAIT_WINDOW]
        if any(step.opname == "CALL" for step in tail) and any(
            step.opname == "GET_AWAITABLE" for step in tail
        ):
            return True
    return False


def _route_authenticates_in_handler(route: APIRoute) -> bool:
    """Whether the endpoint itself awaits the identity door."""
    code = getattr(route.endpoint, "__code__", None)
    return code is not None and _calls_and_awaits_the_identity_door(code)


def _reads_the_caller(route: APIRoute) -> bool:
    """Whether the endpoint reads a caller value (``request.state.caller``)."""
    code = getattr(route.endpoint, "__code__", None)
    if code is None:
        return False
    return any(instruction.argval == "caller" for instruction in _live_instructions(code))


def _route_reads_the_soft_gate(route: APIRoute) -> bool:
    """The soft gate governs only where the handler acts on the verdict it recorded."""
    return bool(_guard_names(route) & _SOFT_GUARDS) and _reads_the_caller(route)


def _route_is_governed(route: APIRoute) -> bool:
    """Whether a layer guard governs the route: a hard guard, or a soft gate whose verdict is read."""
    return _route_carries_hard_guard(route) or _route_reads_the_soft_gate(route)


def _keys_where(routes: list[APIRoute], holds: Callable[[APIRoute], bool]) -> set[tuple[str, str]]:
    """The (method, path) pairs among ``routes`` whose route satisfies ``holds``."""
    keys: set[tuple[str, str]] = set()
    for route in routes:
        if holds(route):
            keys.update((method.lower(), route.path) for method in route.methods or ())
    return keys
