"""APP_ROOTS equals the derived import roots, never a hand-kept list (#1697).

The surface gates walk only APP_ROOTS through app_trees(), so any uv member
missing from it is scanned by nothing and greens by absence.
"""

from __future__ import annotations

from tests.invariants.test_read_door import OUTSIDE_APP_ROOTS
from utils.paths import APP_ROOTS, _app_roots, import_roots, relative_posix


def _app_root_rel_names() -> tuple[str, ...]:
    return tuple(sorted(relative_posix(path) for path in _app_roots()))


def test_app_roots_equal_derived_import_roots() -> None:
    """APP_ROOTS equals the derived import roots minus OUTSIDE_APP_ROOTS."""
    app_names = set(_app_root_rel_names())
    derived = set(import_roots())
    outside = {r for r in derived if r.rsplit("/", 1)[-1] in OUTSIDE_APP_ROOTS}
    missing = sorted((derived - outside) - app_names)
    foreign = sorted(app_names - (derived - outside))
    assert not missing and not foreign, (
        f"APP_ROOTS must equal derived roots minus OUTSIDE_APP_ROOTS: missing {missing}; foreign {foreign}"
    )


def test_every_derived_import_root_is_governed() -> None:
    """Removing a governed member must red here, naming it."""
    app_names = set(_app_root_rel_names())
    derived = set(import_roots())
    outside = {r for r in derived if r.rsplit("/", 1)[-1] in OUTSIDE_APP_ROOTS}
    missing = sorted((derived - outside) - app_names)
    assert not missing, f"import roots absent from APP_ROOTS: {missing}"


def test_no_governed_root_is_foreign_to_the_derivation() -> None:
    """Adding a bogus member must red here, naming it."""
    app_names = set(_app_root_rel_names())
    foreign = sorted(app_names - set(import_roots()))
    assert not foreign, f"APP_ROOTS roots not derived from import roots: {foreign}"


def test_app_roots_matches_public_attribute() -> None:
    """The public APP_ROOTS attribute is the same derivation as _app_roots()."""
    assert tuple(sorted(relative_posix(p) for p in APP_ROOTS)) == _app_root_rel_names()
