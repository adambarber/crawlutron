"""The anonymous-surface walk: the served set, the HEAD fold, and the claim checks.

Split from ``test_layer_exempt_ratchet`` to hold the 500-line ceiling.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from fastapi.routing import APIRoute

from crawlutron_rest.api.route_layer import ExemptRow
from crawlutron_rest.api.router_registry import ROUTER_MODULES
from tests.invariants._route_layer_helpers import (
    _route_carries_refusing_guard,
    _route_is_governed,
    _route_meter_only,
)

#: Why an anonymous row's claim can be contradicted by the app it describes.
_NOT_SERVED = "the app no longer serves this route"
_BEHIND_REFUSING_GUARD = "a credential-refusing guard protects this route"


def _keys_where(holds: Callable[[APIRoute], bool]) -> set[tuple[str, str]]:
    """The (method, path) pairs among the app's routers whose route satisfies ``holds``."""
    keys: set[tuple[str, str]] = set()
    for router in ROUTER_MODULES:
        for route in router.routes:
            if isinstance(route, APIRoute) and holds(route):
                keys.update((method.lower(), route.path) for method in route.methods or ())
    return keys


def _guarded_keys() -> set[tuple[str, str]]:
    """The (method, path) pairs a layer guard governs, read off the routers."""
    return _keys_where(_route_is_governed)


def _refusing_guarded_keys() -> set[tuple[str, str]]:
    """The (method, path) pairs a guard that refuses anonymous callers protects."""
    return _keys_where(_route_carries_refusing_guard)


def _meter_only_keys() -> set[tuple[str, str]]:
    """The (method, path) pairs a meter-only guard sits in front of, read off the routers."""
    return _keys_where(_route_meter_only)


def _head_folded(keys: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Folds every HEAD key onto its GET sibling; the tables declare GET, never HEAD."""
    return keys - {("head", path) for _, path in keys} | {
        ("get", path) for method, path in keys if method == "head"
    }


def _anonymous_overlap_offenders(rows: Sequence[ExemptRow]) -> set[tuple[str, str]]:
    """Anonymous rows a credential-refusing guard also protects: one door cannot be both."""
    return {(row.method, row.path) for row in rows} & _refusing_guarded_keys()


def _anonymous_claim_offenders(rows: Sequence[ExemptRow]) -> list[tuple[tuple[str, str], str]]:
    """Every anonymous row the router contradicts, with the half of its claim it contradicts.

    Subtracting the table from the served set would hide both halves (#1857).
    """
    served = _served_routes(include_foreign=True)
    guarded = _refusing_guarded_keys()
    offenders: list[tuple[tuple[str, str], str]] = []
    for row in rows:
        key = (row.method, row.path)
        if key not in served:
            offenders.append((key, _NOT_SERVED))
        elif key in guarded:
            offenders.append((key, _BEHIND_REFUSING_GUARD))
    return offenders


def _served_routes(*, include_foreign: bool = False) -> set[tuple[str, str]]:
    """Every the real app serves, factory routers included. ``include_foreign`` keeps framework-owned routes
    for EXISTENCE checks -- a declared metered surface must exist as a route even when its code is not
    ours; the package filter stays on for ownership tests.
    """
    keys: set[tuple[str, str]] = set()

    def collect(route: object) -> None:
        methods = getattr(route, "methods", None) or ()
        path = getattr(route, "path", None)
        if path and methods:
            keys.update((method.lower(), path) for method in methods)

    _walk_served(collect, include_foreign=include_foreign)
    return keys


def _walk_served(visit: Callable[[object], None], *, include_foreign: bool = False) -> None:
    """Depth-first over the real app's production routes. Test-added routes are pollution, not surface: only
    endpoints whose code lives inside a crawlutron PACKAGE count -- a Path comparison, not a
    checkout-path substring; ``include_foreign`` adds framework-owned routes for existence checks only.
    """
    import crawlutron
    import crawlutron_rest
    from tests._app_factory import service_app

    ours_roots: tuple[Path, ...] = ()
    for pkg in (crawlutron, crawlutron_rest):
        this_file = pkg.__file__
        if this_file is not None:
            ours_roots = (*ours_roots, Path(this_file).resolve().parent)

    app = service_app()
    assert app is not None

    def walk(routes: Sequence[object]) -> None:
        for route in routes:
            if type(route).__name__ == "_IncludedRouter":
                inner = getattr(route, "original_router", None)
                walk(getattr(inner, "routes", ()))
                continue
            endpoint = getattr(route, "endpoint", None)
            code = getattr(endpoint, "__code__", None)
            if code is None:
                continue
            ours = any(root in Path(code.co_filename).resolve().parents for root in ours_roots)
            if ours or include_foreign:
                visit(route)

    walk(app.router.routes)
