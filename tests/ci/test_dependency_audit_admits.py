"""Admitted advisories: exact (package, version, id) tuples, alias-matched, expiring loudly."""

from __future__ import annotations

import json
from datetime import timedelta

from scripts.dependency_audit import ADMIT_EXPIRY, ADVISORIES, CLEAN, FEED_UNAVAILABLE, verdict


def _report(entries: dict[str, list[dict[str, object]]]) -> str:
    """pip-audit's report shape for ``{name: advisories}``."""
    return json.dumps(
        {
            "dependencies": [
                {"name": name, "version": "1.0.0", "vulns": advisories}
                for name, advisories in entries.items()
            ]
        }
    )


def _orjson_report(*ids: str) -> str:
    """The orjson 3.13.0 report shape: advisories with no published fix."""
    return _report({"orjson": [{"id": advisory_id, "fix_versions": []} for advisory_id in ids]})


def test_admitted_orjson_advisories_read_clean_until_expiry() -> None:
    """The four admitted PYSECs on orjson 3.13.0 read clean, named in the evidence.

    Mutant: dropping the version from the admit tuple admits every orjson.
    """
    ids = ("PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406")
    marker, lines = verdict(
        {"orjson": "3.13.0"}, [("orjson", "3.13.0", "")], _orjson_report(*ids), today=ADMIT_EXPIRY
    )
    assert marker == CLEAN
    assert lines[1].startswith("4 admitted advisories until")
    assert "PYSEC-2026-4403" in lines[1]


def test_the_admit_expires_loudly() -> None:
    """One day past expiry the same rows report, and the evidence says why.

    Mutant: an admit with no date check stays clean forever.
    """
    marker, lines = verdict(
        {"orjson": "3.13.0"},
        [("orjson", "3.13.0", "")],
        _orjson_report("PYSEC-2026-4403"),
        today=ADMIT_EXPIRY + timedelta(days=1),
    )
    assert marker == ADVISORIES
    assert any(line.startswith("admit expired") for line in lines)


def test_the_admit_never_covers_another_version_or_package_or_id() -> None:
    """Other version, other package, new id: each reports on its own.

    Mutant: admitting by package name alone quiets all three rows.
    """
    cases = [
        ({"orjson": "3.12.0"}, [("orjson", "3.12.0", "")], _orjson_report("PYSEC-2026-4403")),
        (
            {"other": "1.0.0"},
            [("other", "1.0.0", "")],
            _report({"other": [{"id": "PYSEC-2026-4403", "fix_versions": []}]}),
        ),
        ({"orjson": "3.13.0"}, [("orjson", "3.13.0", "")], _orjson_report("PYSEC-2026-9999")),
    ]
    for locked, found, report in cases:
        marker, _lines = verdict(locked, found, report, today=ADMIT_EXPIRY)
        assert marker == ADVISORIES


def test_an_unadmitted_advisory_reports_beside_admitted_ones() -> None:
    """A new orjson advisory reports while the admitted four stay noted.

    Mutant: counting admitted rows in the headline hides the new one.
    """
    marker, lines = verdict(
        {"orjson": "3.13.0"},
        [("orjson", "3.13.0", "")],
        _orjson_report("PYSEC-2026-4403", "PYSEC-2026-9999"),
        today=ADMIT_EXPIRY,
    )
    assert marker == ADVISORIES
    assert lines[0] == "1 advisories inside the audited closure"
    assert lines[1].startswith("orjson==3.13.0: PYSEC-2026-9999")
    assert lines[2].startswith("1 admitted advisories until")


def test_a_non_dict_vuln_record_is_malformed_not_dropped() -> None:
    """A record pip-audit emitted but nobody can read must fail loud, never vanish.

    RED input: ``vulns`` carries a bare string beside clean dicts. Mutant: filtering
    non-dicts out of the list reads the closure CLEAN while an advisory went unseen.
    """
    report = json.dumps(
        {"dependencies": [{"name": "orjson", "version": "3.13.0", "vulns": ["PYSEC-2026-4403"]}]}
    )
    marker, lines = verdict({"orjson": "3.13.0"}, [("orjson", "3.13.0", "")], report)
    assert marker == FEED_UNAVAILABLE
    assert "missing or malformed" in lines[0]


def test_an_admitted_id_carried_only_as_an_alias_still_admits() -> None:
    """The feed may surface an advisory under its GHSA id with the PYSEC in aliases.

    RED input: id is the GHSA, PYSEC-2026-4403 only in ``aliases``. Mutant: matching
    the primary id alone reports a real admitted advisory as unadmitted.
    """
    marker, lines = verdict(
        {"orjson": "3.13.0"},
        [("orjson", "3.13.0", "")],
        _report(
            {"orjson": [{"id": "GHSA-8w9h-qcf8-jg86", "fix_versions": [], "aliases": ["PYSEC-2026-4403"]}]}
        ),
        today=ADMIT_EXPIRY,
    )
    assert marker == CLEAN
    assert lines[1].startswith("1 admitted advisories until")
