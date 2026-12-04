"""Every funnel is implemented once: a second inlined copy is a finding.

An exemption is a ``(tests path, funnel)`` pair derived from the owner FUNNELS names.
"""

import ast

import pytest

from tests._clone_funnel_detectors import DETECTORS, FUNCTION_TYPES
from tests._clone_funnel_table import FUNNELS
from tests.chokepoint_paths import TESTS_DIR
from tests.chokepoint_walks import file_tree, trees_under

NESTABLE_TYPES = (*FUNCTION_TYPES, ast.ClassDef)

#: A ``blocking-route`` body and a ``webhook-delivery`` body, planted by the matrix below.
BLOCKING_ROUTE = (
    "def planted():\n import threading\n import time\n threading.get_ident()\n time.sleep(0.05)\n"
)
WEBHOOK_DELIVERY = 'def planted(records):\n return poll_until(done, json.loads(records[0].decode("utf-8")))\n'


def _scopes(nodes):
    """Every function in ``nodes``, at any nesting depth: recursion continues through
    a function body, and a walk that stops at the first ``def`` reports a clean tree
    while the caught shape has moved one indent in.
    """
    for node in nodes:
        if isinstance(node, NESTABLE_TYPES):
            yield node
        yield from _scopes(ast.iter_child_nodes(node))


def _scopes_outside_owners(nodes, owners, inside_owner=False):
    """Yield ``(node, exempt)`` for every function, tracking owner ancestry: a funnel
    is exempt by name and is usually a factory whose body is the closure it returns,
    so exemption is lexical -- a function nested in a named owner is its own body.
    """
    for node in nodes:
        child_inside = inside_owner
        if isinstance(node, NESTABLE_TYPES):
            yield node, inside_owner
            child_inside = inside_owner or node.name in owners
        yield from _scopes_outside_owners(list(ast.iter_child_nodes(node)), owners, child_inside)


def _detector_bites(name, tree):
    return any(DETECTORS[name](node) for node in _scopes(tree.body))


def _funnel_homes(trees):
    """Funnel name -> the relative tests modules that DECLARE its owner.

    A module may implement the funnels whose owner it defines and no others, which
    is why the key carries the path: a same-named file elsewhere is still a caller.
    """
    owners = {owner: name for name, owner, _source in FUNNELS}
    homes: dict[str, set[str]] = {}
    for path, tree in trees:
        relative = path.relative_to(TESTS_DIR).as_posix()
        for node in tree.body:
            funnel = owners.get(getattr(node, "name", ""))
            if funnel is not None:
                homes.setdefault(relative, set()).add(funnel)
    return homes


def _clone_funnel_offenders(trees=None):
    """Every inlined funnel outside the module that owns it, path and funnel named."""
    live = list(trees_under(TESTS_DIR))
    homes = _funnel_homes(live)
    owners = {owner for _name, owner, _source in FUNNELS}
    offenders = []
    for path, tree in live if trees is None else trees:
        relative = path.relative_to(TESTS_DIR).as_posix()
        homed = homes.get(relative, frozenset())
        scopes = [(node, exempt) for node, exempt in _scopes_outside_owners(tree.body, owners) if not exempt]
        for index, (node, _) in enumerate(scopes):
            for name, owner, _source in FUNNELS:
                if name in homed or node.name == owner or not DETECTORS[name](node):
                    continue
                # Only the innermost scope that matches is reported.
                if any(DETECTORS[name](inner) for inner, _ in scopes[index + 1 :]):
                    continue
                offenders.append(f"{relative}:{node.lineno}:{name}")
    return offenders


def _planted(*entries):
    """Offenders over exactly the planted trees, keyed against the live home census."""
    planted = [(TESTS_DIR / relative, ast.parse(source)) for relative, source in entries]
    return _clone_funnel_offenders(planted)


@pytest.mark.parametrize(("name", "owner", "source"), FUNNELS)
def test_clone_funnel_detector_bites(name, owner, source):
    assert _detector_bites(name, ast.parse(source))


def test_extracted_test_funnels_stay_extracted():
    offenders = _clone_funnel_offenders()
    assert not offenders, "test clone funnel inlined: " + "; ".join(offenders)


def test_a_clone_in_a_home_module_under_a_funnel_it_does_not_own_reds():
    """``_assertions.py`` homes its own funnels and no others: a third one is a copy."""
    offenders = _planted(("_assertions.py", BLOCKING_ROUTE))
    assert offenders == ["_assertions.py:1:blocking-route"], offenders


def test_a_clone_in_a_home_module_under_a_funnel_it_owns_stays_quiet():
    assert _planted(("_assertions.py", WEBHOOK_DELIVERY)) == []


def test_a_same_named_file_outside_the_home_path_is_not_exempt():
    """The key is the path: a second ``_assertions.py`` elsewhere is scanned as a caller."""
    offenders = _planted(("nested/_assertions.py", WEBHOOK_DELIVERY))
    assert offenders == ["nested/_assertions.py:1:webhook-delivery"], offenders


def test_every_home_module_declares_the_owner_of_every_funnel_it_homes():
    """The census reads the owner declaration itself, so no path is exempt on its name alone."""
    homes = _funnel_homes(list(trees_under(TESTS_DIR)))
    assert homes, "the home census is empty; the exemption would be a basename table again"
    owner_of = {name: owner for name, owner, _source in FUNNELS}
    for relative, funnels in sorted(homes.items()):
        declared = {getattr(node, "name", "") for node in file_tree(f"tests/{relative}")[1].body}
        for funnel in sorted(funnels):
            assert owner_of[funnel] in declared, f"{relative} homes {funnel} without declaring its owner"
