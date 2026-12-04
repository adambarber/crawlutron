"""The ``ssrf_guard_required`` fixture: prove an SSRF test opted out of loopback."""

import os
import sys
import types
from collections.abc import Generator
from contextlib import contextmanager

import pytest

_RESOLVER = "resolve_and_pin_host"


def _modules_binding(name: str, target: object) -> list[types.ModuleType]:
    """Every loaded module whose own ``name`` slot holds ``target``.

    ``from m import name`` copies the object into the importer's namespace, so a
    patch on the definition site alone never reaches that importer's call site."""
    return [
        module
        for module in list(sys.modules.values())
        if isinstance(module, types.ModuleType) and module.__dict__.get(name) is target
    ]


@contextmanager
def recorded_resolver_calls(monkeypatch: pytest.MonkeyPatch) -> Generator[list[str], None, None]:
    """Patch every binding of the resolver and yield the calls it saw.

    Exit fails when it saw none: a test that never reached the resolver proved
    nothing about an opt-out, which is the silent false positive to prevent."""
    from crawlutron.transport import pinned_dns as pinned_mod

    original = getattr(pinned_mod, _RESOLVER)
    called: list[str] = []

    def tracked(*args, **kwargs):
        called.append(_RESOLVER)
        if os.environ.get("CRAWLUTRON_ALLOW_PRIVATE_TARGETS") != "0":
            pytest.fail(
                f"{_RESOLVER} was called but CRAWLUTRON_ALLOW_PRIVATE_TARGETS "
                f"is still enabled (value={os.environ.get('CRAWLUTRON_ALLOW_PRIVATE_TARGETS')!r}). "
                f"This test exercises the SSRF guard and must opt out via "
                f"_assertions.block_private_targets(monkeypatch) or "
                f"monkeypatch.setenv('CRAWLUTRON_ALLOW_PRIVATE_TARGETS', '0') "
                f"BEFORE invoking the SSRF helper."
            )
        return original(*args, **kwargs)

    for holder in _modules_binding(_RESOLVER, original):
        monkeypatch.setattr(holder, _RESOLVER, tracked)
    yield called
    if not called:
        pytest.fail(
            f"ssrf_guard_required: this test never reached {_RESOLVER}, so it proved nothing about "
            f"an opt-out; exercise the guard or drop the fixture"
        )


@pytest.fixture
def ssrf_guard_required(monkeypatch):
    """A test that opts out must prove it reached the resolver, at every binding."""
    with recorded_resolver_calls(monkeypatch) as called:
        yield called
