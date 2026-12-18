"""The derived (method, path) -> RoutePolicy map the middleware will consume (#915).

Built in ``_build_app`` after ``_include_routers``; unknown paths default to
PUBLIC and meter, so the meter's oracle gap stays closed.
"""

from __future__ import annotations

import pytest

from crawlutron_rest.api.route_policy import RoutePolicy
from crawlutron_rest.api.throttle import Throttle
from tests._app_factory import fresh_app


def _postures() -> dict[tuple[str, str], RoutePolicy]:
    from tests._app_factory import close_fresh_app

    app = fresh_app()
    try:
        return dict(app.state.route_postures)
    finally:
        close_fresh_app(app)


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("post", "/v1/crawl", RoutePolicy.CALLER_WORK),
        ("get", "/v1/jobs", RoutePolicy.CALLER_WORK),
        ("get", "/v1/keys", RoutePolicy.OPERATOR),
        ("delete", "/v1/keys/{key_id}", RoutePolicy.OPERATOR),
        ("post", "/v1/keys/{key_id}/rotate", RoutePolicy.OPERATOR),
        ("get", "/health", RoutePolicy.PUBLIC),
        ("post", "/mcp", RoutePolicy.SELF_AUTH),
        ("get", "/metrics", RoutePolicy.OPERATOR_SOFT),
    ],
)
def test_named_routes_carry_their_posture(method: str, path: str, expected: RoutePolicy) -> None:
    """The one posture each named door serves, read off the mounted app."""
    assert _postures()[(method, path)] == expected


def test_the_framework_docs_routes_boot_public_in_the_posture_map() -> None:
    """Mutant killed: leaving default Starlette docs routes unpostured or unlisted."""
    postures = _postures()
    for path in ("/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"):
        assert postures[("get", path)] == RoutePolicy.PUBLIC, path
    assert postures[("head", "/docs")] == RoutePolicy.PUBLIC


def _resolve(method: str, path: str) -> RoutePolicy | None:
    from tests._app_factory import close_fresh_app

    app = fresh_app()
    try:
        return app.state.route_postures.get((method, path))
    finally:
        close_fresh_app(app)


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("get", "/v1/keys", RoutePolicy.OPERATOR),
        ("delete", "/v1/keys/abc123", RoutePolicy.OPERATOR),
        ("post", "/v1/keys/abc123/rotate", RoutePolicy.OPERATOR),
        ("get", "/v1/jobs/job-1", RoutePolicy.CALLER_WORK),
        ("get", "/v1/keys/abc123", None),
        ("delete", "/v1/keys/abc123/rotate", None),
        ("delete", "/v1/keys/", None),
        ("get", "/no-such-route", None),
    ],
)
def test_concrete_paths_resolve_through_their_route_templates(
    method: str, path: str, expected: RoutePolicy | None
) -> None:
    """A concrete request path resolves through its mounted route template."""
    assert _resolve(method, path) == expected


def test_parent_template_does_not_shadow_a_nested_literal_route() -> None:
    """A literal nested route wins over a parent template; nested templates still resolve."""
    from crawlutron_rest.api.route_layer import caller_work_router, operator_router
    from crawlutron_rest.api.route_postures import build_route_postures
    from tests._app_harnesses import harness_app

    operator = operator_router(prefix="/v1/items")

    @operator.get("/{item_id}")
    async def item() -> None:
        """A parameterized operator route."""

    nested = caller_work_router(prefix="/v1/items")

    @nested.get("/special")
    async def special() -> None:
        """A true literal nested route under the parent parameterized template."""

    @nested.get("/{item_id}/detail")
    async def detail() -> None:
        """A nested parameterized route under another parameterized template."""

    postures = build_route_postures(harness_app(operator, nested))
    assert postures[("get", "/v1/items/special")] == RoutePolicy.CALLER_WORK
    assert postures[("get", "/v1/items/{item_id}")] == RoutePolicy.OPERATOR
    assert postures.get(("get", "/v1/items/special")) == RoutePolicy.CALLER_WORK
    assert postures.get(("get", "/v1/items/a1")) == RoutePolicy.OPERATOR
    assert postures.get(("get", "/v1/items/a1/detail")) == RoutePolicy.CALLER_WORK


def test_posture_map_membership_is_exact_while_get_resolves_templates() -> None:
    """Membership and item access stay exact-key only; get alone resolves templates."""
    from tests._app_factory import close_fresh_app

    app = fresh_app()
    try:
        postures = app.state.route_postures
        assert ("delete", "/v1/keys/abc123") not in postures
        with pytest.raises(KeyError):
            _ = postures[("delete", "/v1/keys/abc123")]
        assert postures.get(("delete", "/v1/keys/abc123")) == RoutePolicy.OPERATOR
        assert postures[("delete", "/v1/keys/{key_id}")] == RoutePolicy.OPERATOR
    finally:
        close_fresh_app(app)


def _meter_spy() -> tuple[Throttle, list[str | None]]:
    metered: list[str | None] = []

    class _SpyThrottle(Throttle):
        async def acheck_anon(self, remote: str | None) -> None:
            metered.append(remote)

    return _SpyThrottle(), metered


def _posture_request(app, method: str, path: str):
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"host", b"test")],
            "client": ("198.51.100.7", 5000),
            "server": ("test", 80),
            "app": app,
        }
    )


async def _close_app(app) -> None:
    from crawlutron.service.store_shutdown import close_app_stores

    await close_app_stores(app)


async def test_parameterized_operator_routes_bypass_the_anonymous_meter() -> None:
    """Concrete paths for parameterized OPERATOR routes never consume anonymous budget."""
    from starlette.requests import Request
    from starlette.responses import Response

    from crawlutron_rest.api import anonymous_meter_middleware as mw

    app = fresh_app()
    try:
        seen_paths: list[str] = []

        async def forward(request: Request) -> Response:
            seen_paths.append(request.url.path)
            return Response(b"ok", status_code=200)

        meter, metered = _meter_spy()
        for method, path in (("DELETE", "/v1/keys/abc123"), ("POST", "/v1/keys/abc123/rotate")):
            response = await mw.throttle_anonymous_surfaces(
                _posture_request(app, method, path), forward, meter=meter
            )
            assert response.status_code == 200
        assert seen_paths == ["/v1/keys/abc123", "/v1/keys/abc123/rotate"]
        assert metered == []
    finally:
        await _close_app(app)


async def test_wrong_method_on_parameterized_operator_path_still_meters() -> None:
    """Template matching stays method-scoped: a wrong method is still anonymous-metered."""
    from starlette.requests import Request
    from starlette.responses import Response

    from crawlutron_rest.api import anonymous_meter_middleware as mw

    app = fresh_app()
    try:
        meter, metered = _meter_spy()

        async def call_next(_req: Request) -> Response:
            return Response(status_code=200)

        response = await mw.throttle_anonymous_surfaces(
            _posture_request(app, "POST", "/v1/keys/abc123"), call_next, meter=meter
        )
        assert response.status_code == 200
        assert len(metered) == 1
    finally:
        await _close_app(app)
