"""The oracle tiers and forwarding doors of the double-fidelity gate, branch by branch.

Kept beside ``test_double_fidelity.py`` so each module stays under the file ceiling.
"""

from __future__ import annotations

import pathlib

import tests._double_fidelity as fidelity

_SCHEDULER = "crawlutron.transport.scheduler.DomainScheduler"


def test_a_non_constructible_class_admits_its_static_instance_state() -> None:
    """Kills dir(Cls)-only on a non-constructible row: DomainScheduler sets
    ``self.circuit_threshold``, so a double carrying it is honest and one
    inventing ``guess`` is still named."""
    source = (
        "class Planted(DomainScheduler):\n"
        "    def __init__(self):\n"
        "        self.circuit_threshold = 3\n"
        "        self.guess = True\n"
    )
    assert fidelity.invented_members(source, "Planted", _SCHEDULER) == frozenset({"guess"})


def test_a_forwarding_base_is_followed_in_the_local_module() -> None:
    """Kills the mutant that reads only the double's own body: a ``__getattr__``
    inherited from a local base still forwards."""
    source = (
        "class Base:\n"
        "    def __getattr__(self, name):\n"
        "        return getattr(object(), name)\n"
        "class Planted(Base):\n"
        "    pass\n"
    )
    assert fidelity._forwards_unknown(source, "Planted")


def test_a_forwarding_row_naming_a_non_class_is_named(monkeypatch) -> None:
    """Kills the mutant that trusts a forwarding row's target: a name that is not
    a real class cannot be judged, so it is reported rather than resolved."""
    source = "class Planted:\n    def __getattr__(self, name):\n        return getattr(object(), name)\n"
    monkeypatch.setattr(fidelity, "_FORWARDING", {"Planted": "nope.Ghost"})
    findings = list(
        fidelity._forwarding_findings(
            {"Planted": [(pathlib.Path("x.py"), source)]}, {"Planted": "pathlib.Path"}
        )
    )
    assert findings == ["Planted forwards to 'nope.Ghost', which is not a real class"]


def test_a_forwarding_row_with_no_census_class_is_named(monkeypatch) -> None:
    """Kills the mutant that never stale-checks the forwarding table: a row no
    double backs is dead classification, not an exemption."""
    monkeypatch.setattr(fidelity, "_FORWARDING", {"Ghost": "httpx.AsyncClient"})
    for table in ("_DOUBLE_REAL", "_ADMITTED", "_HELPERS", "_CONSTRUCTIBLE"):
        monkeypatch.setattr(fidelity, table, {})
    for ceiling in ("_DOUBLE_REAL_CEILING", "_ADMITTED_CEILING", "_HELPERS_CEILING", "_FORWARDING_CEILING"):
        monkeypatch.setattr(fidelity, ceiling, 1 if ceiling == "_FORWARDING_CEILING" else 0)
    assert list(fidelity._table_findings({}, {})) == ["forwarding row but not in the census: Ghost"]
