"""Minimal compose-document fixtures shared by the volume parser tests (#2467)."""

from __future__ import annotations

LOGS_SOURCE = "${COMPOSE_LOGS_DIR:-./logs}"
CACHE_SOURCE = "${COMPOSE_CACHE_DIR:-./cache}"
ALIAS_TARGETS = (
    ("/app/logs/", "/app/logs", LOGS_SOURCE, "./logs"),
    ("/app//logs", "/app/logs", LOGS_SOURCE, "./logs"),
    ("/app/./logs", "/app/logs", LOGS_SOURCE, "./logs"),
    ("/app/cache/../logs", "/app/logs", LOGS_SOURCE, "./logs"),
    ("/app/logs/.", "/app/logs", LOGS_SOURCE, "./logs"),
    ("//app/logs", "/app/logs", LOGS_SOURCE, "./logs"),
    ("///app/logs", "/app/logs", LOGS_SOURCE, "./logs"),
    ("/app/logs", "/app/logs", LOGS_SOURCE, "./logs"),
    ("/app/cache/", "/app/cache", CACHE_SOURCE, "./cache"),
    ("/app//cache", "/app/cache", CACHE_SOURCE, "./cache"),
    ("/app/./cache", "/app/cache", CACHE_SOURCE, "./cache"),
    ("/app/logs/../cache", "/app/cache", CACHE_SOURCE, "./cache"),
    ("/app/cache/.", "/app/cache", CACHE_SOURCE, "./cache"),
    ("//app/cache", "/app/cache", CACHE_SOURCE, "./cache"),
    ("///app/cache", "/app/cache", CACHE_SOURCE, "./cache"),
    ("/app/cache", "/app/cache", CACHE_SOURCE, "./cache"),
)


def compose_document(*volumes: object, service: str = "app") -> dict[str, object]:
    """A one-service compose document carrying the given volumes."""
    return {"services": {service: {"volumes": list(volumes)}}}


def one_document(*volumes: object) -> dict[str, object]:
    """A one-file compose mapping holding one compose document."""
    return {"docker-compose.yml": compose_document(*volumes)}
