"""The service's OpenAPI tag groups, in the order the docs render them."""

from __future__ import annotations


def openapi_tags() -> list[dict[str, str]]:
    """The tag groups the service documents, health first, MCP last."""
    return [
        {
            "name": "Health",
            "description": "Liveness and crawl-capacity readiness endpoints for local orchestration.",
        },
        {
            "name": "Discovery",
            "description": "Machine-readable service capabilities and AI agent guidance.",
        },
        {
            "name": "Crawler",
            "description": "Browser render and universal policy-driven crawl execution endpoints.",
        },
        {
            "name": "Search",
            "description": "Web search front-end discovery via the configured provider.",
        },
        {
            "name": "MCP",
            "description": "Model Context Protocol 2026-07-28 endpoint exposing crawler tools.",
        },
    ]
