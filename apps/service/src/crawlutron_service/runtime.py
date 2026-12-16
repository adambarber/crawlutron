"""The service's runtime contract: one resolution of host, port, workers and logging.

Knobs come from CrawlerSettings (the one env home); explicit flags from the container.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import uvicorn.config

from crawlutron.config.env import get_env_int
from crawlutron.config.settings import CrawlerSettings
from crawlutron.vocabulary.log_levels import consumer_log_level

__all__ = [
    "DEFAULT_LOG_LEVEL",
    "LOG_CONFIG_PATH",
    "Runtime",
    "SERVICE_APP",
    "SERVICE_PORT",
    "default_log_config",
    "resolve_port",
    "resolve_workers",
    "runtime_from",
]

_LOGGER = logging.getLogger(__name__)

#: The ASGI application this app serves. The library owns the FastAPI app; the
#: deployable unit owns the address it is served under.
SERVICE_APP = "crawlutron_rest.main:app"

#: Where the image places the JSON log configuration uvicorn applies at startup.
LOG_CONFIG_PATH = "/app/uvicorn-log-config.json"

#: The container's fixed listen port (compose, the healthcheck and the ingress
#: relay's upstream all name it).
SERVICE_PORT = 8765

#: The log level the image runs at unless an operator says otherwise.
DEFAULT_LOG_LEVEL = "info"


@dataclass(frozen=True)
class Runtime:
    """One fully resolved uvicorn invocation for this process."""

    app: str
    host: str
    port: int
    workers: int
    log_config: str | None
    log_level: str
    reload: bool = False


def default_log_config() -> str | None:
    """The image's log config when the image installed it, else uvicorn's default logging.

    The path is container-only: outside the image it does not exist, and a
    requested-but-absent file must not stop the service from booting.
    """
    return LOG_CONFIG_PATH if Path(LOG_CONFIG_PATH).is_file() else None


def _resolve_string(value: str | None, fallback: str) -> str:
    """A knob value, with an empty string treated as unset (the shell's ``:-``)."""
    if value is None:
        return fallback
    stripped = value.strip()
    return stripped if stripped else fallback


def _resolve_log_config(explicit: str | None) -> str | None:
    """The caller's flag first, then the image's file, then uvicorn's own default."""
    chosen = _resolve_string(explicit, "")
    return chosen or default_log_config()


def _require_positive_fleet(workers: int) -> int:
    """The one fleet-size rule: a non-positive worker count is refused, never clamped."""
    if workers < 1:
        raise ValueError(f"--workers must be at least 1, not {workers}")
    return workers


def resolve_port(port: int) -> int:
    """The listen port: an integer in 1..65535, refused rather than clamped.

    A value outside the TCP range can never bind, so the usage door names the
    accepted range and a working example instead of failing inside uvicorn.
    """
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(
            f"--port must be an integer between 1 and 65535, not {port!r} (for example --port {SERVICE_PORT})"
        )
    return port


def resolve_workers(workers: int | None, *, reload: bool = False) -> int:
    """The fleet size to serve: one under ``reload``, else the flag, else the env home.

    ``reload`` pins one (uvicorn cannot fork a reloading process), so a dev
    ``--workers 8`` cannot size pools for eight; a non-positive size is refused, not clamped.
    """
    if reload:
        return 1
    if workers is not None:
        return _require_positive_fleet(workers)
    return get_env_int("CRAWLUTRON_WORKERS", 1, lo=1)


def _runtime_log_level(name: str) -> str:
    """The spelling uvicorn's own table holds for ``name``, naming any substitution.

    Read live from ``uvicorn.config.LOG_LEVELS``, so a spelling the installed uvicorn
    dropped resolves to ``info`` with an error naming the spelling and the accepted set.
    """
    honoured = name.strip().lower()
    spelling = consumer_log_level(honoured)
    accepted = uvicorn.config.LOG_LEVELS
    if spelling not in accepted:
        _LOGGER.error(
            "log_level_unaccepted for %s: uvicorn accepts %s, so info is used",
            honoured,
            sorted(accepted),
        )
        return DEFAULT_LOG_LEVEL
    if spelling != honoured:
        _LOGGER.warning(
            "log_level_alias for %s: reached uvicorn as %s",
            honoured,
            spelling,
        )
    return spelling


def runtime_from(
    settings: CrawlerSettings,
    *,
    workers: int | None = None,
    log_level: str | None = None,
    reload: bool = False,
    log_config: str | None = None,
    port: int = SERVICE_PORT,
) -> Runtime:
    """Resolve the runtime from settings and the command line's explicit flags.

    ``reload`` pins one worker: uvicorn refuses to reload a forked worker.
    """
    resolved_workers = resolve_workers(workers, reload=reload)
    resolved_port = resolve_port(port)
    return Runtime(
        app=SERVICE_APP,
        host=_resolve_string(settings.host, "127.0.0.1"),
        port=resolved_port,
        workers=resolved_workers,
        log_config=_resolve_log_config(log_config),
        log_level=_runtime_log_level(
            _resolve_string(log_level, _resolve_string(settings.log_level, DEFAULT_LOG_LEVEL))
        ),
        reload=reload,
    )
