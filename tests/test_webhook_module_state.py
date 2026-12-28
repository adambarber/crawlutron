"""Guards for ``crawlutron.service.webhooks`` after the dead-delivery-island deletion: the
crawl-plus-deliver story lives in ``async_crawl_runner``, and a second wiring
apparatus here would recreate the island -- so its absence is pinned.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path

from crawlutron.service import webhooks as wm
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import calls_named_leaf, nodes_of, trees_under

# The one delivery the POST funnel owns: a second caller means the size-cap and
# validation story can drift from the funnel.
PINNED_DELIVERY = frozenset({"deliver_pinned_webhook"})

ISLAND_NAMES = (
    "run_and_deliver_webhook",
    "deliver_webhook",
    "set_webhook_dependencies",
    "clear_webhook_dependencies",
    "_webhook_semaphore",
    "_shutdown_event",
    "_crawl_request_fn",
    "_pool_getter",
    "_get_metrics_fn",
)


def test_webhook_module_has_no_dependency_wiring_state():
    """The deleted island must not come back: every name it needed -- no globals, no
    setters, no second crawl-composing entry point -- is gone, leaving exactly the
    funnel plus the validator.
    """
    for name in ISLAND_NAMES:
        assert not hasattr(wm, name), f"dead-island name reappeared: {name}"
    assert set(wm.__all__) == {
        "DELIVERIES_CAP",
        "admit_webhook_target",
        "deliver_pinned_webhook",
        "ensure_https_webhook_url",
        "max_webhook_size",
        "post_webhook",
        "validate_webhook_url_async",
    }


def _pinned_delivery_callers(trees: Iterable[tuple[Path, ast.Module]]) -> set[str]:
    """Every ``file::function`` that calls the pinned delivery, either spelling.

    A bare name and ``module.name(...)`` are the same call; a ``Call.func.id``
    read sees only the first, so an aliased caller stayed invisible.
    """
    callers: set[str] = set()
    for path, tree in trees:
        for node in nodes_of(tree):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if next(calls_named_leaf(node, PINNED_DELIVERY), None) is not None:
                callers.add(f"{path.name}::{node.name}")
    return callers


def test_deliver_pinned_webhook_is_called_only_from_delivery_owners():
    """One POST funnel per owner: ``post_webhook`` (direct) and the durable outbox
    drain may invoke the pinned delivery -- the shape the deleted island violated by
    composing its own crawl; any other caller means the size-cap/validation story
    can drift from the funnel.
    """
    core = REPO_ROOT / "packages" / "core" / "src" / "crawlutron"
    assert _pinned_delivery_callers(trees_under(core)) == {
        "watch_deliveries.py::_post_delivery",
        "webhooks.py::post_webhook",
    }


def test_the_caller_scan_sees_both_a_bare_name_and_a_module_attribute() -> None:
    """A caller spelled ``wm.deliver_pinned_webhook(x)`` is a caller: the alias was
    the shape that hid one, and it is the shape ``Call.func.id`` cannot see.
    """
    bare = ast.parse("def funnel(x):\n    return deliver_pinned_webhook(x)\n")
    aliased = ast.parse("def funnel(wm, x):\n    return wm.deliver_pinned_webhook(x)\n")
    for name, tree in (("bare.py", bare), ("alias.py", aliased)):
        assert _pinned_delivery_callers([(Path(name), tree)]) == {f"{name}::funnel"}


def test_webhook_validation_has_only_the_async_twin():
    """The sync validate_webhook_url twin is deleted: it had zero callers (every
    webhook caller is async), and its sync getaddrinfo would stall the loop if a
    future caller picked it. Only the off-loop async twin remains.
    """
    assert not hasattr(wm, "validate_webhook_url"), "the sync twin came back"
    assert hasattr(wm, "validate_webhook_url_async")
