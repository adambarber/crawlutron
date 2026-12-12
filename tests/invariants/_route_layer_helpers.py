"""Shared doors for the route-governance invariants: guards, handler auth, and app mounts.

Both walks read these, so two of them can never disagree about what "governed" means.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dis import Instruction, get_instructions
from pathlib import Path
from types import CodeType

from fastapi.routing import APIRoute
from httpx import AsyncClient

from crawlutron_rest.api.caller_auth import get_caller_identity
from crawlutron_rest.api.route_layer import CREDENTIAL_REFUSING_GUARDS, METER_ONLY_GUARDS
from tests.chokepoint_paths import relative_posix

#: The identity door a handler awaits to learn who called.
_IDENTITY_DOOR = get_caller_identity.__name__

#: The statuses a credential refusal answers with; 404 is the table walk's business
#: and 429 is the throttle's, so neither counts as an authentication verdict.
_REFUSAL_STATUSES = frozenset({401, 403})

#: A 5xx is the door failing, never an anonymous verdict: it reds as its own class.
_BROKEN_FLOOR = 500

#: How a handler spells "caller": an attribute read, or a getattr/dict-key constant.
#: Whichever the op, the receiver must be ``state`` or the name proves nothing.
_CALLER_READ_OPS = frozenset({"LOAD_ATTR", "LOAD_CONST"})

#: The attribute a real caller read is reached through: ``request.state``.
_CALLER_STATE_ATTR = "state"

#: Instructions that load a name before a call: never an attribute read.
_NAME_LOAD_OPS = frozenset({"LOAD_NAME", "LOAD_GLOBAL", "LOAD_FAST", "LOAD_DEREF"})


def _offender_module(route: APIRoute) -> str:
    """The source file the route's endpoint lives in, relative to the repo root.

    Reads the endpoint's own code object: the file+line the defect is at.
    """
    filename = Path(route.endpoint.__code__.co_filename).resolve()
    try:
        return relative_posix(filename)
    except ValueError:
        return filename.as_posix()


def _mounted_router_copies() -> list[tuple[str, object]]:
    """Every mounted route's (identity module, backing router object), with repeats."""
    from crawlutron_rest.api.router_identity import router_module
    from tests._app_factory import service_app

    return [
        (router_module(inner), inner)
        for route in service_app().router.routes
        if (inner := getattr(route, "original_router", None)) is not None
    ]


def _guard_names(route: APIRoute) -> set[str]:
    """The dependency function names the route's dependant tree carries."""
    names: set[str] = set()
    for dep in route.dependant.dependencies:
        if dep.call is not None:
            names.add(dep.call.__name__)
    return names


def _route_carries_refusing_guard(route: APIRoute) -> bool:
    """Whether a guard in the route's dependency tree refuses anonymous callers."""
    return bool(_guard_names(route) & CREDENTIAL_REFUSING_GUARDS)


def _live_instructions(code: CodeType) -> tuple[Instruction, ...]:
    """The instructions the compiler kept; code it proved dead is not among them."""
    return tuple(get_instructions(code))


def _calls_and_awaits_the_identity_door(code: CodeType) -> bool:
    """The handler loads the identity door and the next CALL is awaited.

    The anchor is the first CALL after the name load, not the door's own call: a helper
    taking the door as an argument reads as auth. No live route does that (residual gap).
    """
    instructions = _live_instructions(code)
    for index, instruction in enumerate(instructions):
        if instruction.argval != _IDENTITY_DOOR or instruction.opname not in _NAME_LOAD_OPS:
            continue
        call = next(
            (
                offset
                for offset in range(index + 1, len(instructions))
                if instructions[offset].opname == "CALL"
            ),
            None,
        )
        if call is None or call + 1 >= len(instructions):
            continue
        if instructions[call + 1].opname == "GET_AWAITABLE":
            return True
    return False


def _route_authenticates_in_handler(route: APIRoute) -> bool:
    """Whether the endpoint itself awaits the identity door."""
    code = getattr(route.endpoint, "__code__", None)
    return code is not None and _calls_and_awaits_the_identity_door(code)


def _reads_the_caller(route: APIRoute) -> bool:
    """Whether the endpoint reads ``request.state.caller``: the name behind a ``state`` load.

    A bare ``policy.caller`` or a ``{"caller": ...}`` key proves the name exists, not that
    the meter's verdict was read; only an immediate ``state`` receiver counts.
    """
    code = getattr(route.endpoint, "__code__", None)
    if code is None:
        return False
    instructions = _live_instructions(code)
    for receiver, instruction in zip(instructions, instructions[1:], strict=False):
        if instruction.argval != "caller" or instruction.opname not in _CALLER_READ_OPS:
            continue
        if receiver.opname == "LOAD_ATTR" and receiver.argval == _CALLER_STATE_ATTR:
            return True
    return False


def _route_meter_only(route: APIRoute) -> bool:
    """Whether a meter-only guard is mounted alone: it records a verdict and refuses nobody."""
    guards = _guard_names(route)
    return bool(guards & METER_ONLY_GUARDS) and not (guards & CREDENTIAL_REFUSING_GUARDS)


def _route_meter_read(route: APIRoute) -> bool:
    """The meter-only gate governs only where the handler acts on the verdict it recorded."""
    return _route_meter_only(route) and _reads_the_caller(route)


def _route_is_governed(route: APIRoute) -> bool:
    """Whether a layer guard governs the route: a refusing guard, or a meter whose verdict is read."""
    return _route_carries_refusing_guard(route) or _route_meter_read(route)


def _keys_where(routes: list[APIRoute], holds: Callable[[APIRoute], bool]) -> set[tuple[str, str]]:
    """The (method, path) pairs among ``routes`` whose route satisfies ``holds``."""
    keys: set[tuple[str, str]] = set()
    for route in routes:
        if holds(route):
            keys.update((method.lower(), route.path) for method in route.methods or ())
    return keys


def _anonymous_verdict(status: int) -> str | None:
    """The verdict that contradicts an anonymous claim, or None when the door answered.

    A 5xx is broken, never "answered anonymously": the two must not share one band.
    """
    if status in _REFUSAL_STATUSES:
        return f"refused the credential-free caller ({status})"
    if status >= _BROKEN_FLOOR:
        return f"failed with {status} instead of answering the caller"
    return None


async def _anonymous_offenders(
    client: AsyncClient, keys: Sequence[tuple[str, str]]
) -> list[tuple[tuple[str, str], str]]:
    """Rows whose door refuses a credential-free caller or fails outright."""
    offenders: list[tuple[tuple[str, str], str]] = []
    for method, path in keys:
        response = await client.request(method.upper(), path)
        verdict = _anonymous_verdict(response.status_code)
        if verdict is not None:
            offenders.append(((method, path), verdict))
    return offenders
