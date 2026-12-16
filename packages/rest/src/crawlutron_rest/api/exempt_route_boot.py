"""Fail-closed boot validation of the layer-exempt ratchet (#818).

Every declared row must be a mounted, credential-free door whose claim holds,
or boot refuses naming the drifted rows.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.routing import APIRoute


def collect_mounted(
    routes: Sequence[object],
    mounted: dict[tuple[str, str], APIRoute],
    owners: dict[int, object] | None = None,
    owner: object | None = None,
) -> None:
    """Walk mounted routes, descending into included routers."""
    from fastapi.routing import APIRoute

    for route in routes:
        if type(route).__name__ == "_IncludedRouter":
            inner = getattr(route, "original_router", None)
            if inner is not None:
                collect_mounted(getattr(inner, "routes", ()), mounted, owners, inner)
            continue
        mounted_routes = getattr(route, "routes", None)
        if mounted_routes is not None and not isinstance(route, APIRoute):
            collect_mounted(mounted_routes, mounted, owners, None)
            continue
        if not isinstance(route, APIRoute):
            continue
        if owners is not None:
            owners[id(route)] = owner
        for method in route.methods or ():
            mounted.setdefault((method.lower(), route.path), route)


def validate_exempt_routes(app: FastAPI) -> None:
    """Fail closed when a declared exemption row has no mounted door or a false claim.

    A condition cannot narrow an exemption: a row naming a guard must actually
    carry it, and a row behind a credential-refusing guard reds the boot.
    """
    from crawlutron_rest.api import route_layer
    from crawlutron_rest.api.route_layer import LAYER_EXEMPT_RATCHET

    # Resolved from the layer's own roster of guard names: no second list to drift.
    guard_by_name: dict[str, object] = {}
    for name in sorted(route_layer.LAYER_GUARDS):
        guard = getattr(route_layer, name, None)
        if not callable(guard):
            raise RuntimeError(f"LAYER_GUARDS names {name}, which the layer does not export; refusing boot")
        guard_by_name[name] = guard

    # The layer's own partition, not a second roster of names that can drift (#1857).
    refusing = frozenset(guard_by_name[name] for name in sorted(route_layer.CREDENTIAL_REFUSING_GUARDS))

    def _guard_calls(route: APIRoute) -> frozenset[object]:
        return frozenset(dep.call for dep in route.dependant.dependencies if dep.call is not None)

    def _declared_guard(path: str) -> str:
        _, _, condition = path.partition(":")
        return condition.partition("=")[0].strip()

    def _claim_offender(label: str, path: str, calls: frozenset[object]) -> str | None:
        declared = _declared_guard(path)
        if not declared:
            return None if not (calls & refusing) else f"{label}: behind a credential-refusing guard"
        target = guard_by_name.get(declared)
        if target is None:
            return f"{label}: declares {declared}, which is not a layer guard"
        if target not in calls:
            return f"{label}: declares {declared}, which the route does not carry"
        return f"{label}: behind a layer guard ({declared}); a condition cannot narrow an exemption"

    mounted: dict[tuple[str, str], APIRoute] = {}
    collect_mounted(app.router.routes, mounted)

    offenders: list[str] = []
    for row in LAYER_EXEMPT_RATCHET:
        label = f"{row.method.upper()} {row.path}"
        route = mounted.get((row.method, row.path.partition(":")[0]))
        if route is None:
            offenders.append(f"{label}: no mounted route")
            continue
        offender = _claim_offender(label, row.path, _guard_calls(route))
        if offender is not None:
            offenders.append(offender)
    if offenders:
        raise RuntimeError(
            "LAYER_EXEMPT_RATCHET rows without a mounted credential-free door: " + "; ".join(offenders)
        )


__all__ = ["validate_exempt_routes"]
