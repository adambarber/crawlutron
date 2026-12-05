"""One fleet size for every reader: `--workers N` publishes the env a fork re-reads (#1925)."""

from __future__ import annotations

import os

import pytest
import uvicorn

from crawlutron.config.settings import CrawlerSettings
from crawlutron.runtime.resource_budget import worker_count
from crawlutron_service import __main__ as service_main
from crawlutron_service.runtime import resolve_workers

EXIT_USAGE = 2


@pytest.fixture(autouse=True)
def _no_ambient_workers(monkeypatch) -> None:
    """Every case owns the knob, so a published value cannot order-depend."""
    monkeypatch.delenv("CRAWLUTRON_WORKERS", raising=False)


def _start_uvicorn(monkeypatch) -> dict[str, object]:
    """Record the kwargs `main` hands uvicorn instead of forking real workers."""
    recorded: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: recorded.update(kwargs, app=app))
    return recorded


def test_the_workers_flag_reaches_capacity_sizing(monkeypatch) -> None:
    """`--workers 4` must reach settings, whose HTTP ceiling is RAM divided by it."""
    _start_uvicorn(monkeypatch)
    published_at: list[str | None] = []
    build = service_main.get_cached_settings

    def _probe() -> CrawlerSettings:
        published_at.append(os.environ.get("CRAWLUTRON_WORKERS"))
        return build()

    monkeypatch.setattr(service_main, "get_cached_settings", _probe)
    assert service_main.main(["--workers", "4"]) == 0
    assert published_at == ["4"], "settings were built before the fleet size was published"
    assert worker_count() == 4


def test_the_flag_and_the_pools_agree_on_one_fleet_size(monkeypatch) -> None:
    """uvicorn and capacity sizing read one number, never 3 and 4."""
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main(["--workers", "3"]) == 0
    assert recorded["workers"] == 3
    assert worker_count() == 3


def test_an_ambient_worker_count_survives_a_flagless_start(monkeypatch) -> None:
    """QUIET: with the knob already set, a flagless start keeps serving that shape."""
    monkeypatch.setenv("CRAWLUTRON_WORKERS", "3")
    _start_uvicorn(monkeypatch)
    assert service_main.main([]) == 0
    assert worker_count() == 3


def test_reload_pins_one_worker_everywhere(monkeypatch) -> None:
    """A dev `--reload --workers 8` cannot fork, so sizing must not budget for 8."""
    monkeypatch.setenv("CRAWLUTRON_WORKERS", "8")
    _start_uvicorn(monkeypatch)
    assert service_main.main(["--reload", "--workers", "8"]) == 0
    assert worker_count() == 1


@pytest.mark.parametrize("flag", ["0", "-2"])
def test_a_non_positive_workers_flag_is_refused(monkeypatch, flag, capsys) -> None:
    """DISTINGUISH: refusing is EXIT_USAGE with no uvicorn start, never a clamp."""
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main(["--workers", flag]) == EXIT_USAGE
    assert recorded == {}
    assert "--workers" in capsys.readouterr().err


@pytest.mark.parametrize("flag", [0, -2])
def test_the_fleet_size_rule_refuses_below_one(flag: int) -> None:
    """The flag's refusal IS the rule's: `resolve_workers` never clamps a fleet of zero."""
    with pytest.raises(ValueError, match=rf"--workers must be at least 1, not {flag}"):
        resolve_workers(flag)


@pytest.mark.parametrize(("flag", "fleet"), [(1, 1), (4, 4)])
def test_the_fleet_size_rule_returns_a_legal_fleet_unchanged(flag: int, fleet: int) -> None:
    """QUIET: a legal size comes back exactly as asked, neither clamped up nor down."""
    assert resolve_workers(flag) == fleet
