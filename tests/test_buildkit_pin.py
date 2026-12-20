"""BuildKit pin governance: schema, upstream resolution, freshness and workflow budget."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

import scripts.pin_verify as pv
import scripts.upstream_pins as pins
from scripts import buildkit_pin
from scripts.walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_LIVE_REGISTRY = REPO_ROOT / ".github" / "versions.toml"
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


def _install_script(monkeypatch: pytest.MonkeyPatch, mapping: dict[str, object]) -> list[str]:
    calls: list[str] = []

    def gh_json(endpoint: str) -> object | None:
        calls.append(endpoint)
        return mapping.get(endpoint)

    def forbid_api(_endpoint: str) -> object | None:
        raise AssertionError("scripted resolver must not call gh_api")

    monkeypatch.setattr(pins, "gh_json", gh_json)
    monkeypatch.setattr(pins, "gh_api", forbid_api)
    return calls


def _valid_ref() -> dict[str, object]:
    return {"object": {"type": "tag", "sha": _TAG_SHA}}


def _valid_tag() -> dict[str, object]:
    return {"tag": "v0.35.2", "object": {"type": "commit", "sha": _COMMIT}}


def _valid_commit() -> dict[str, object]:
    return {"sha": _COMMIT, "commit": {"tree": {"sha": _TREE}}}


def test_resolve_annotated_tag_tree_success_scripts_three_gh_gets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Kills missing tag-object, commit and tree GETs; accepts v-prefixed version."""
    calls = _install_script(
        monkeypatch, {_REF_EP: _valid_ref(), _TAG_EP: _valid_tag(), _COMMIT_EP: _valid_commit()}
    )
    assert pins.resolve_annotated_tag_tree("moby/buildkit", "0.35.2") == (_TAG_SHA, _COMMIT, _TREE)
    assert calls == [_REF_EP, _TAG_EP, _COMMIT_EP]
    calls.clear()
    assert pins.resolve_annotated_tag_tree("moby/buildkit", "v0.35.2") == (
        _TAG_SHA,
        _COMMIT,
        _TREE,
    )
    assert calls == [_REF_EP, _TAG_EP, _COMMIT_EP]


@pytest.mark.parametrize(
    "ref",
    [
        None,
        {},
        {"object": None},
        {"object": {"type": "commit", "sha": _TAG_SHA}},
        {"object": {"type": "tag"}},
        {"object": {"type": "tag", "sha": "abc"}},
        {"object": {"type": "tag", "sha": "A" * 40}},
    ],
    ids=["null", "empty", "no-object", "lightweight", "no-sha", "short-sha", "uppercase-sha"],
)
def test_resolver_fails_closed_on_ref_shapes(monkeypatch: pytest.MonkeyPatch, ref: object) -> None:
    """Kills skip tag type/sha checks; a ref failure stops after one GET."""
    calls = _install_script(monkeypatch, {_REF_EP: ref})
    assert pins.resolve_annotated_tag_tree("moby/buildkit", "0.35.2") is None
    assert calls == [_REF_EP]


@pytest.mark.parametrize(
    "tag",
    [
        None,
        {},
        {"tag": "v9.9.9", "object": {"type": "commit", "sha": _COMMIT}},
        {"tag": "v0.35.2", "object": None},
        {"tag": "v0.35.2", "object": {"type": "tag", "sha": _COMMIT}},
        {"tag": "v0.35.2", "object": {"type": "commit"}},
        {"tag": "v0.35.2", "object": {"type": "commit", "sha": "zz" * 20}},
    ],
    ids=["null", "empty", "wrong-tag-name", "no-object", "tag-type", "no-sha", "bad-sha"],
)
def test_resolver_fails_closed_on_tag_object_shapes(monkeypatch: pytest.MonkeyPatch, tag: object) -> None:
    """Kills skip tag name/commit type/sha checks; a tag failure stops after two GETs."""
    calls = _install_script(monkeypatch, {_REF_EP: _valid_ref(), _TAG_EP: tag})
    assert pins.resolve_annotated_tag_tree("moby/buildkit", "0.35.2") is None
    assert calls == [_REF_EP, _TAG_EP]


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"sha": "x" * 40, "commit": {"tree": {"sha": _TREE}}},
        {"sha": _COMMIT},
        {"sha": _COMMIT, "commit": None},
        {"sha": _COMMIT, "commit": {}},
        {"sha": _COMMIT, "commit": {"tree": None}},
        {"sha": _COMMIT, "commit": {"tree": {}}},
        {"sha": _COMMIT, "commit": {"tree": {"sha": "abc"}}},
    ],
    ids=[
        "null",
        "empty",
        "sha-mismatch",
        "no-commit",
        "commit-null",
        "commit-empty",
        "tree-null",
        "tree-empty",
        "tree-bad-sha",
    ],
)
def test_resolver_fails_closed_on_commit_and_tree_shapes(
    monkeypatch: pytest.MonkeyPatch, payload: object
) -> None:
    """Kills skip commit sha/tree sha checks; a commit failure closes after three GETs."""
    calls = _install_script(
        monkeypatch,
        {_REF_EP: _valid_ref(), _TAG_EP: _valid_tag(), _COMMIT_EP: payload},
    )
    assert pins.resolve_annotated_tag_tree("moby/buildkit", "0.35.2") is None
    assert calls == [_REF_EP, _TAG_EP, _COMMIT_EP]


def test_verify_pins_appends_the_buildkit_schema_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills drop verify-call and skip-schema mutants in verify_pins."""
    text = read_file_text(_LIVE_REGISTRY).replace('version = "v0.35.2"', 'version = "0.35.2"')
    path = tmp_path / "versions.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(pv, "REGISTRY_PATH", path)
    assert pv.verify_pins() == [
        "versions.toml: [buildkit] version '0.35.2' must be vX.Y.Z without prerelease"
    ]


def test_load_buildkit_pin_wrapper_reads_the_patched_registry_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills a wrapper that bypasses REGISTRY_PATH."""
    path = tmp_path / "versions.toml"
    path.write_text(
        '[buildkit]\nversion = "v9.9.9"\n'
        f'tag_object = "{_TAG_SHA}"\ncommit = "{_COMMIT}"\ntree = "{_TREE}"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(pv, "REGISTRY_PATH", path)
    assert pv.load_buildkit_pin() == ("v9.9.9", _TAG_SHA, _COMMIT, _TREE)


def test_refresh_registry_appends_buildkit_upstream_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills drop upstream_errors call and wrong resolver wiring in refresh_registry."""
    live_pin = buildkit_pin.load_pin(_LIVE_REGISTRY)
    version = buildkit_pin.pin_version(live_pin)
    tag_object = buildkit_pin.pin_tag_object(live_pin)
    commit = buildkit_pin.pin_commit(live_pin)
    tree = buildkit_pin.pin_tree(live_pin)
    mapping: dict[str, object] = {
        f"repos/moby/buildkit/git/ref/tags/{version}": {"object": {"type": "tag", "sha": tag_object}},
        f"repos/moby/buildkit/git/tags/{tag_object}": {
            "tag": version,
            "object": {"type": "commit", "sha": commit},
        },
        f"repos/moby/buildkit/commits/{commit}": {
            "sha": commit,
            "commit": {"tree": {"sha": tree}},
        },
    }
    monkeypatch.setattr(pv, "REGISTRY_PATH", _LIVE_REGISTRY)
    monkeypatch.setattr(pv.shutil, "which", lambda _name: "/usr/bin/gh")
    registry = pv.load_registry()
    monkeypatch.setattr(pv, "peel_to_commit", lambda dep, _v: registry[dep][1])
    calls = _install_script(monkeypatch, mapping)
    assert pv.refresh_registry() == []
    assert calls == list(mapping)
    wrong = "f" * 40
    mapping[f"repos/moby/buildkit/commits/{commit}"] = {
        "sha": commit,
        "commit": {"tree": {"sha": wrong}},
    }
    calls.clear()
    assert pv.refresh_registry() == [
        f"versions.toml: moby/buildkit {version} tree upstream {wrong}, registry says {tree}"
    ]


def test_refresh_registry_schema_errors_stop_before_peeling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills skip-schema in refresh_registry: invalid registry returns before actions."""
    text = read_file_text(_LIVE_REGISTRY).replace('version = "v0.35.2"', 'version = "v0.35.2-rc1"')
    path = tmp_path / "versions.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(pv, "REGISTRY_PATH", path)
    monkeypatch.setattr(pv.shutil, "which", lambda _name: "/usr/bin/gh")
    monkeypatch.setattr(
        pv,
        "peel_to_commit",
        lambda _dep, _version: pytest.fail("peel must not run after a schema error"),
    )
    assert pv.refresh_registry() == [
        "versions.toml: [buildkit] version 'v0.35.2-rc1' must be vX.Y.Z without prerelease"
    ]


def test_outdated_pins_buildkit_schema_waiver_and_stale_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills skip-schema, ignore-waiver, unknown-dep waiver and wrong-line mutants."""
    bad = tmp_path / "bad" / "versions.toml"
    bad.parent.mkdir()
    bad.write_text(
        read_file_text(_LIVE_REGISTRY).replace('version = "v0.35.2"', 'version = "v0.35"'),
        encoding="utf-8",
    )
    monkeypatch.setattr(pv, "REGISTRY_PATH", bad)
    assert pv.outdated_pins(_explode) == [
        "versions.toml: [buildkit] version 'v0.35' must be vX.Y.Z without prerelease"
    ]
    monkeypatch.setattr(pv, "REGISTRY_PATH", _LIVE_REGISTRY)
    registry = pv.load_registry()
    live_pin = buildkit_pin.load_pin(_LIVE_REGISTRY)
    latest = {name: version for name, (version, _sha) in registry.items()}
    latest["moby/buildkit"] = buildkit_pin.pin_version(live_pin).removeprefix("v")
    assert pv.outdated_pins(lambda dependency: latest[dependency]) == []
    latest["moby/buildkit"] = "99.0.0"
    line = pv.registry_line("moby/buildkit")
    assert pv.outdated_pins(lambda dependency: latest[dependency]) == [
        f"versions.toml:{line}: moby/buildkit is outdated: "
        f"registry {buildkit_pin.pin_version(live_pin)}, latest 99.0.0"
    ]
    text = read_file_text(_LIVE_REGISTRY).replace(
        "[outdated_waivers]\n", '[outdated_waivers]\n"moby/buildkit" = "hold"\n'
    )
    waived = tmp_path / "waived" / "versions.toml"
    waived.parent.mkdir()
    waived.write_text(text, encoding="utf-8")
    monkeypatch.setattr(pv, "REGISTRY_PATH", waived)
    action = sorted(registry)[0]
    latest[action] = "99.0.0"
    assert pv.outdated_pins(lambda dependency: latest[dependency]) == [
        f"versions.toml:{pv.registry_line(action)}: {action} is outdated: "
        f"registry {registry[action][0]}, latest 99.0.0"
    ]


def test_main_summaries_include_the_exact_buildkit_version(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills summary lines dropping the buildkit version and summary formatting drift."""
    sites = sum(len(pv.extract_pins(path)) for path in pv.discover_sources())
    dependencies = len(pv.load_registry())
    assert pv.main(["check"]) == 0
    assert capsys.readouterr().out == (
        f"pins verified against registry: {sites} sites, {dependencies} dependencies, buildkit v0.35.2\n"
    )
    monkeypatch.setattr(pv, "refresh_registry", lambda: [])
    assert pv.main(["refresh"]) == 0
    assert capsys.readouterr().out == (
        f"registry verified upstream: {dependencies} dependencies, buildkit v0.35.2\n"
    )
    monkeypatch.setattr(pv, "outdated_pins", lambda _latest: [])
    assert pv.main(["outdated"]) == 0
    assert capsys.readouterr().out == (f"all pins current: {dependencies} dependencies, buildkit v0.35.2\n")


def test_weekly_registry_upstream_job_contract_and_budget() -> None:
    """Kills dropped run/env/permissions/checkout shape and raised timeout or call bound."""
    from tests.workflows._model import PermissionLevel, PermissionScope, workflow

    job = workflow("weekly").jobs["registry-upstream"]
    assert str(job.runs_on) == "ubuntu-24.04"
    assert job.timeout_minutes == 15
    assert job.permissions.get(PermissionScope.CONTENTS) == PermissionLevel.READ
    assert set(job.permissions) == {PermissionScope.CONTENTS}
    checkout = job.step_named("Checkout repository")
    assert checkout.with_.get("persist-credentials") is False
    assert checkout.with_.get("fetch-depth") == 1
    assert checkout.with_.get("fetch-tags") is False
    setup_python = job.step_named("Setup Python")
    assert setup_python.with_.get("python-version") == "3.12"
    setup_uv = job.step_named("Setup uv")
    assert setup_uv.with_.get("enable-cache") is False
    frozen = job.step_named("Install the frozen dev environment")
    assert frozen.run == "uv sync --frozen --extra dev"
    refresh = job.step_named("Verify every pinned tag upstream")
    assert refresh.run == ".venv/bin/python -m scripts.pin_verify refresh"
    assert dict(refresh.env) == {"GH_TOKEN": "${{ github.token }}"}
    assert all(step.continue_on_error is None for step in job.steps)
    calls = 3 * (len(pv.load_registry()) + 1)
    assert calls == 75
    worst_case = calls * pins.GH_API_TIMEOUT_SECONDS + 120
    assert pins.GH_API_TIMEOUT_SECONDS == 8
    assert worst_case == 720
    assert worst_case <= job.timeout_minutes * 60 == 900
