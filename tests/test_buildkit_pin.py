"""BuildKit pin governance: schema, upstream resolution, freshness and workflow budget."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

import scripts.pin_verify as pv
from scripts import buildkit_pin

_TAG_SHA = "a" * 40
_COMMIT = "b" * 40
_TREE = "c" * 40
_REF_EP = "repos/moby/buildkit/git/ref/tags/v0.35.2"
_TAG_EP = f"repos/moby/buildkit/git/tags/{_TAG_SHA}"
_COMMIT_EP = f"repos/moby/buildkit/commits/{_COMMIT}"


def _valid_table(**overrides: object) -> dict[str, object]:
    table: dict[str, object] = {
        "version": "v0.35.2",
        "tag_object": _TAG_SHA,
        "commit": _COMMIT,
        "tree": _TREE,
    }
    table.update(overrides)
    return table


def _pin() -> buildkit_pin.BuildKitPin:
    return ("v0.35.2", _TAG_SHA, _COMMIT, _TREE)


def _explode(_dependency: str) -> str | None:
    raise AssertionError("latest resolver must not run")


def _latest_value(value: str) -> Callable[[str], str]:
    def latest_of(_dependency: str) -> str:
        return value

    return latest_of


def test_buildkit_pin_accessors_read_the_four_tuple_fields() -> None:
    """Kills a swapped accessor index on the BuildKit pin tuple."""
    pin = _pin()
    assert buildkit_pin.pin_version(pin) == "v0.35.2"
    assert buildkit_pin.pin_tag_object(pin) == _TAG_SHA
    assert buildkit_pin.pin_commit(pin) == _COMMIT
    assert buildkit_pin.pin_tree(pin) == _TREE


def test_registry_errors_accept_valid_tables_and_report_root_and_table_errors() -> None:
    """Kills skip-schema, unknown-table, missing-table and table-type mutants."""
    assert buildkit_pin.registry_errors({"buildkit": _valid_table()}) == []
    assert buildkit_pin.registry_errors([]) == ["versions.toml: registry root must be a table"]
    assert buildkit_pin.registry_errors({"extra": {}}) == [
        "versions.toml: unexpected top-level table [extra]",
        "versions.toml: missing [buildkit] table",
    ]
    assert buildkit_pin.registry_errors({"buildkit": "bad"}) == ["versions.toml: [buildkit] must be a table"]
    assert buildkit_pin.registry_errors({"buildkit": {}}) == [
        "versions.toml: [buildkit] missing field version",
        "versions.toml: [buildkit] missing field tag_object",
        "versions.toml: [buildkit] missing field commit",
        "versions.toml: [buildkit] missing field tree",
    ]


def test_registry_errors_report_extra_fields_types_versions_and_shas() -> None:
    """Kills extra-field, wrong-type, wrong-version and wrong-SHA schema mutants."""
    extra = buildkit_pin.registry_errors({"buildkit": _valid_table(extra_field="x")})
    assert extra == ["versions.toml: [buildkit] has unknown field extra_field"]
    typed = {"version": 1, "tag_object": None, "commit": 2, "tree": 3}
    assert buildkit_pin.registry_errors({"buildkit": typed}) == [
        "versions.toml: [buildkit] field version must be a string",
        "versions.toml: [buildkit] field tag_object must be a string",
        "versions.toml: [buildkit] field commit must be a string",
        "versions.toml: [buildkit] field tree must be a string",
    ]
    for version in ("0.35.2", "v0.35.2-rc1", "v0.35", "v0.35.x"):
        expected = f"versions.toml: [buildkit] version {version!r} must be vX.Y.Z without prerelease"
        assert buildkit_pin.registry_errors({"buildkit": _valid_table(version=version)}) == [expected]
    bad_values = {"tag_object": "A" * 40, "commit": "abc", "tree": "g" * 40}
    for field, bad in bad_values.items():
        expected = f"versions.toml: [buildkit] {field} {bad!r} must be a 40-hex commit SHA"
        assert buildkit_pin.registry_errors({"buildkit": _valid_table(**{field: bad})}) == [expected]


def test_load_pin_reads_valid_file_and_raises_first_schema_error(tmp_path: Path) -> None:
    """Kills load_pin returning an unvalidated tuple or swallowing a schema error."""
    path = tmp_path / "versions.toml"
    path.write_text(
        '[buildkit]\nversion = "v0.35.2"\n'
        f'tag_object = "{_TAG_SHA}"\ncommit = "{_COMMIT}"\ntree = "{_TREE}"\n',
        encoding="utf-8",
    )
    assert buildkit_pin.load_pin(path) == _pin()
    path.write_text("[actions]\n", encoding="utf-8")
    with pytest.raises(ValueError) as refusal:
        buildkit_pin.load_pin(path)
    assert str(refusal.value) == "versions.toml: missing [buildkit] table"
    assert buildkit_pin.pin_version(pv.load_buildkit_pin()) == "v0.35.2"


def test_upstream_errors_unresolved_and_matching_resolution() -> None:
    """Kills unresolved-tolerated and exact-tuple-compare mutants."""
    calls: list[tuple[str, str]] = []

    def unresolved(dependency: str, version: str) -> tuple[str, str, str] | None:
        calls.append((dependency, version))
        return None

    assert buildkit_pin.upstream_errors(_pin(), unresolved) == [
        "versions.toml: moby/buildkit v0.35.2: cannot resolve annotated tag upstream"
    ]
    assert calls == [("moby/buildkit", "0.35.2")]
    assert buildkit_pin.upstream_errors(_pin(), lambda _dependency, _version: _pin()[1:]) == []


def test_upstream_errors_each_field_mismatch_has_its_own_message() -> None:
    """Kills skipped tag_object, commit and tree mismatch branches."""
    tag_object, commit, tree = _pin()[1:]
    wrong_tag, wrong_commit, wrong_tree = "d" * 40, "e" * 40, "f" * 40
    base = "versions.toml: moby/buildkit v0.35.2"
    assert buildkit_pin.upstream_errors(_pin(), lambda _dependency, _version: (wrong_tag, commit, tree)) == [
        f"{base} tag_object upstream {wrong_tag}, registry says {tag_object}"
    ]
    assert buildkit_pin.upstream_errors(
        _pin(), lambda _dependency, _version: (tag_object, wrong_commit, tree)
    ) == [f"{base} commit upstream {wrong_commit}, registry says {commit}"]
    assert buildkit_pin.upstream_errors(
        _pin(), lambda _dependency, _version: (tag_object, commit, wrong_tree)
    ) == [f"{base} tree upstream {wrong_tree}, registry says {tree}"]
    assert buildkit_pin.upstream_errors(
        _pin(), lambda _dependency, _version: (wrong_tag, wrong_commit, wrong_tree)
    ) == [
        f"{base} tag_object upstream {wrong_tag}, registry says {tag_object}",
        f"{base} commit upstream {wrong_commit}, registry says {commit}",
        f"{base} tree upstream {wrong_tree}, registry says {tree}",
    ]


def test_outdated_errors_schema_first_and_waiver_suppresses_freshness_only() -> None:
    """Kills ignore-waiver and waiver-suppresses-schema mutants."""
    assert buildkit_pin.outdated_errors({}, _explode, waived=(), line=5) == [
        "versions.toml: missing [buildkit] table"
    ]
    assert buildkit_pin.outdated_errors({}, _explode, waived=("moby/buildkit",), line=5) == [
        "versions.toml: missing [buildkit] table"
    ]
    assert (
        buildkit_pin.outdated_errors(
            {"buildkit": _valid_table()}, _explode, waived=("moby/buildkit",), line=5
        )
        == []
    )


def test_outdated_errors_freshness_messages_carry_registry_line() -> None:
    """Kills latest-None, unparseable and stale message/line mutants."""
    data = {"buildkit": _valid_table()}
    where = "versions.toml:7: moby/buildkit"
    assert buildkit_pin.outdated_errors(data, lambda _dependency: None, waived=(), line=7) == [
        f"{where} cannot determine latest stable version"
    ]
    for latest in ("not-a-version", "v0.36.0-rc1", "v1..2", "v١.٢", "1" * 65):
        expected = f"{where} has unparseable version pair 'v0.35.2'/{latest!r}"
        assert buildkit_pin.outdated_errors(data, _latest_value(latest), waived=(), line=7) == [expected]
    assert buildkit_pin.outdated_errors(data, lambda _dependency: "0.36.0", waived=(), line=7) == [
        f"{where} is outdated: registry v0.35.2, latest 0.36.0"
    ]
    assert buildkit_pin.outdated_errors(data, lambda _dependency: "0.35.2", waived=(), line=7) == []
    assert buildkit_pin.outdated_errors(data, lambda _dependency: "v0.35.2", waived=(), line=7) == []
