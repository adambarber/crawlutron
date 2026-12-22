"""Every fetch double imports only through ``tests._fetch_doubles`` (#314, 3.3): one declaring home per name,
and the door's public surface is exactly the two constructions plus the route grammar. A re-export shim or
a new public constructor on the door is harness sprawl.
"""

from __future__ import annotations

import ast
import pathlib

from tests._door_imports import (
    TESTS_DIR_PATHS,
    TESTS_PROOF_PATH,
    governed_import_offenders,
    home_import_offenders,
    surface_import_offenders,
)
from tests.chokepoint_paths import TESTS_DIR
from tests.chokepoint_walks import tree_paths_under
from tests.rules import Registry, Rule

#: The one door every fetch double imports through.
_FETCH_DOUBLES_DOOR = "tests._fetch_doubles"

#: The sanctioned importable public surface of the door: the two constructions
#: plus the route grammar. A new public name here is a new constructor, refused.
DOOR_SURFACE = frozenset({"make_fetch", "FetcherDouble", "Route", "PageData", "PageMap"})

#: Every fetch-double name the chokepoint governs; one declaring home each.
FETCH_DOUBLE_NAMES = frozenset(
    {
        "make_fetch",
        "FetcherDouble",
        "scripted_fetcher",
        "routed_fetcher",
        "tap_fetcher",
        "request_fetcher",
        "sequenced_fetcher",
        "concurrent_fetcher",
        "hanging_fetcher",
        "site_fetcher",
        "ok_fetcher",
        "raise_fetcher",
        "failing_fetcher",
        "answer",
        "Route",
        "PageData",
        "PageMap",
    }
)


def _fetch_double_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A fetch-double name imported from anywhere but the door, file and line named.

    ``tests._fetch_doubles`` is the single import door; a from-import of a
    governed name off that module is a second home for one declaration."""
    return governed_import_offenders(
        tree, path, door=_FETCH_DOUBLES_DOOR, governed=FETCH_DOUBLE_NAMES, mention_module=True
    )


def _surface_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A public name off the door outside its sanctioned surface, file and line named: the door owns exactly
    two constructions and the route grammar, and a public name beyond that set is a new fetch constructor
    -- the proliferation the chokepoint forbids.
    """
    return surface_import_offenders(
        tree, path, door=_FETCH_DOUBLES_DOOR, surface=DOOR_SURFACE, list_surface=True
    )


FETCH_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR = Rule(
    name="fetch-doubles-import-only-through-the-door",
    find=_fetch_double_offenders,
    summary=(
        "imports a fetch double from a module other than tests._fetch_doubles; the "
        "door owns the behavior, so a new file importing from elsewhere is the "
        "harness-sprawl defect the chokepoint exists to make obvious"
    ),
    scope=lambda *, exclude: tree_paths_under(TESTS_DIR),
    surface=TESTS_DIR_PATHS,
    bite=lambda: (
        # A moved-away sibling module is still a second home.
        "from tests._fetch_scripted import routed_fetcher\n",
        # A re-export shim passing the name along is the same weld.
        "from tests._fetcher_factories import make_fetch\n",
        # A fetch double imported off an unrelated helper module is no better.
        "from tests._crawl_runners import tap_fetcher\n",
    ),
    clean=lambda: (
        # The door is the whole point: any governed name may import from it.
        "from tests._fetch_doubles import scripted_fetcher\n",
        "from tests._fetch_doubles import FetcherDouble, routed_fetcher\n",
        # A name the door does not govern is not this rule's business.
        "from tests._fetcher_factories import run_http_strategy\n",
        "from tests._crawl_runners import crawled_results\n",
    ),
    proof_path=TESTS_PROOF_PATH,
)

DOOR_SURFACE_IS_EXACTLY_THE_TWO_CONSTRUCTIONS = Rule(
    name="fetch-doubles-door-surface-is-exactly-the-two-constructions",
    find=_surface_offenders,
    summary=(
        "imports a public name off tests._fetch_doubles beyond its sanctioned "
        "surface; a new public constructor on the door is forbidden, so the small "
        "answer closure belongs at the site"
    ),
    scope=lambda *, exclude: tree_paths_under(TESTS_DIR),
    surface=TESTS_DIR_PATHS,
    bite=lambda: (
        "from tests._fetch_doubles import scripted_fetcher\n",
        "from tests._fetch_doubles import run_scoped_crawl\n",
    ),
    clean=lambda: (
        "from tests._fetch_doubles import make_fetch\n",
        "from tests._fetch_doubles import FetcherDouble, Route, PageData, PageMap\n",
        # A private name on the door is allowed, not a constructor.
        "from tests._fetch_doubles import _answer\n",
        "import tests._fetch_doubles as door\nru = door.make_fetch\n",
    ),
    proof_path=TESTS_PROOF_PATH,
)


def _staged_transport_offenders(tree: ast.Module, path: pathlib.Path) -> list[str]:
    """A staged-HTTP-answer double imported off its own module, file and line named."""
    return home_import_offenders(
        tree,
        path,
        homes=frozenset({"tests._transport_doubles", "tests._http_fetch_doubles"}),
        door="tests._fetcher_factories",
    )


STAGED_TRANSPORT_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR = Rule(
    name="staged-transport-doubles-import-only-through-the-door",
    find=_staged_transport_offenders,
    summary=(
        "imports a staged-HTTP-answer double (tests._transport_doubles or "
        "tests._http_fetch_doubles) directly; the fetch door re-exports those "
        "doubles, so the import names tests._fetcher_factories instead"
    ),
    scope=lambda *, exclude: tree_paths_under(TESTS_DIR),
    surface=TESTS_DIR_PATHS,
    # The door itself re-exports the staged doubles; its own body is not a caller.
    skip=frozenset({"tests/_fetcher_factories.py"}),
    bite=lambda: (
        "from tests._transport_doubles import MockResponse\n",
        "from tests._http_fetch_doubles import fake_fetcher\n",
    ),
    clean=lambda: (
        "from tests._fetcher_factories import MockResponse\n",
        "from tests._fetcher_factories import fake_fetcher, run_http_result\n",
        # A module importing itself is the door's own body, not a caller.
        "from tests._fetch_doubles import FetcherDouble\n",
    ),
    proof_path=TESTS_PROOF_PATH,
)


RULES = Registry(
    (
        FETCH_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR,
        DOOR_SURFACE_IS_EXACTLY_THE_TWO_CONSTRUCTIONS,
        STAGED_TRANSPORT_DOUBLES_IMPORT_ONLY_THROUGH_THE_DOOR,
    )
)
test_rules_clean, test_rules_bite = RULES.as_tests()
