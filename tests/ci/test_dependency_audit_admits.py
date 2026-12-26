"""Admitted advisories: exact (package, version, id) tuples, alias-matched, expiring loudly.

With no live admits after the camoucat migration, the mechanism stays pinned by a
controlled fixture that patches the admit table in this module's own test scope.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest

import scripts.dependency_audit as audit
from scripts.dependency_audit import ADMIT_EXPIRY, ADVISORIES, CLEAN, FEED_UNAVAILABLE, verdict
from tests._dependency_audit_reports import pip_audit_report

_ADMIT_IDS = ("PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406")


def _fixture_report(*ids: str) -> str:
    """A report shape: advisories with no published fix."""
    return pip_audit_report({"fixturepkg": [{"id": advisory_id, "fix_versions": []} for advisory_id in ids]})


@pytest.fixture
def admitted_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    """Install four exact admits for one synthetic package, without touching live policy."""
    monkeypatch.setattr(
        audit,
        "ADMITTED_ADVISORIES",
        frozenset(("fixturepkg", "1.0.0", advisory_id) for advisory_id in _ADMIT_IDS),
    )


def test_no_live_advisories_are_admitted() -> None:
    """The camoucat migration left no admitted tuples, so nothing is quietly silenced."""
    assert audit.ADMITTED_ADVISORIES == frozenset()


@pytest.mark.usefixtures("admitted_fixture")
def test_admitted_advisories_read_clean_until_expiry() -> None:
    """The four admitted PYSECs on fixturepkg 1.0.0 read clean, named in the evidence.

    Mutant: dropping the version from the admit tuple admits every fixturepkg.
    """
    marker, lines = verdict(
        {"fixturepkg": "1.0.0"},
        [("fixturepkg", "1.0.0", "")],
        _fixture_report(*_ADMIT_IDS),
        today=ADMIT_EXPIRY,
    )
    assert marker == CLEAN
    assert lines[1].startswith("4 admitted advisories until")
    assert "PYSEC-2026-4403" in lines[1]


@pytest.mark.usefixtures("admitted_fixture")
def test_the_admit_expires_loudly() -> None:
    """One day past expiry the same rows report, and the evidence says why.

    Mutant: an admit with no date check stays clean forever.
    """
    marker, lines = verdict(
        {"fixturepkg": "1.0.0"},
        [("fixturepkg", "1.0.0", "")],
        _fixture_report("PYSEC-2026-4403"),
        today=ADMIT_EXPIRY + timedelta(days=1),
    )
    assert marker == ADVISORIES
    assert any(line.startswith("admit expired") for line in lines)


@pytest.mark.usefixtures("admitted_fixture")
def test_the_admit_never_covers_another_version_or_package_or_id() -> None:
    """Other version, other package, new id: each reports on its own.

    Mutant: admitting by package name alone quiets all three rows.
    """
    cases = [
        ({"fixturepkg": "0.9.0"}, [("fixturepkg", "0.9.0", "")], _fixture_report("PYSEC-2026-4403")),
        (
            {"other": "1.0.0"},
            [("other", "1.0.0", "")],
            pip_audit_report({"other": [{"id": "PYSEC-2026-4403", "fix_versions": []}]}),
        ),
        ({"fixturepkg": "1.0.0"}, [("fixturepkg", "1.0.0", "")], _fixture_report("PYSEC-2026-9999")),
    ]
    for locked, found, report in cases:
        marker, _lines = verdict(locked, found, report, today=ADMIT_EXPIRY)
        assert marker == ADVISORIES


@pytest.mark.usefixtures("admitted_fixture")
def test_an_unadmitted_advisory_reports_beside_admitted_ones() -> None:
    """A new advisory reports while the admitted four stay noted.

    Mutant: counting admitted rows in the headline hides the new one.
    """
    marker, lines = verdict(
        {"fixturepkg": "1.0.0"},
        [("fixturepkg", "1.0.0", "")],
        _fixture_report("PYSEC-2026-4403", "PYSEC-2026-9999"),
        today=ADMIT_EXPIRY,
    )
    assert marker == ADVISORIES
    assert lines[0] == "1 advisories inside the audited closure"
    assert lines[1].startswith("fixturepkg==1.0.0: PYSEC-2026-9999")
    assert lines[2].startswith("1 admitted advisories until")


def test_a_non_dict_vuln_record_is_malformed_not_dropped() -> None:
    """A record pip-audit emitted but nobody can read must fail loud, never vanish.

    RED input: ``vulns`` carries a bare string beside clean dicts. Mutant: filtering
    non-dicts out of the list reads the closure CLEAN while an advisory went unseen.
    """
    report = json.dumps(
        {"dependencies": [{"name": "fixturepkg", "version": "1.0.0", "vulns": ["PYSEC-2026-4403"]}]}
    )
    marker, lines = verdict({"fixturepkg": "1.0.0"}, [("fixturepkg", "1.0.0", "")], report)
    assert marker == FEED_UNAVAILABLE
    assert "missing or malformed" in lines[0]


@pytest.mark.usefixtures("admitted_fixture")
def test_an_admitted_id_carried_only_as_an_alias_still_admits() -> None:
    """The feed may surface an advisory under its GHSA id with the PYSEC in aliases.

    RED input: id is the GHSA, PYSEC-2026-4403 only in ``aliases``. Mutant: matching
    the primary id alone reports a real admitted advisory as unadmitted.
    """
    marker, lines = verdict(
        {"fixturepkg": "1.0.0"},
        [("fixturepkg", "1.0.0", "")],
        pip_audit_report(
            {
                "fixturepkg": [
                    {"id": "GHSA-8w9h-qcf8-jg86", "fix_versions": [], "aliases": ["PYSEC-2026-4403"]}
                ]
            }
        ),
        today=ADMIT_EXPIRY,
    )
    assert marker == CLEAN
    assert lines[1].startswith("1 admitted advisories until")
