"""The derived (method, path) -> RoutePolicy map the middleware will consume (#915).

Built in ``_build_app`` after ``_include_routers``; unknown paths default to
PUBLIC and meter, so the meter's oracle gap stays closed.
"""

from __future__ import annotations

import pytest

from crawlutron_rest.api.route_policy import RoutePolicy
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
