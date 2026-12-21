"""BuildKit pin route tests: upstream resolver, refresh and main through the gh seam."""

from __future__ import annotations

import os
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


def _explode(_dependency: str) -> str | None:
    raise AssertionError("latest resolver must not run")


def _install_script(monkeypatch: pytest.MonkeyPatch, mapping: dict[str, object]) -> list[str]:
    calls: list[str] = []

    def gh_json(endpoint: str) -> object | None:
        calls.append(endpoint)
        return mapping.get(endpoint)

    monkeypatch.setattr(pins, "gh_json", gh_json)
    monkeypatch.setattr(pins, "gh_api", gh_json)
    return calls


def _dummy_gh_on_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bin_dir = tmp_path / "gh-bin"
    bin_dir.mkdir(exist_ok=True)
    executable = bin_dir / "gh"
    executable.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")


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
    registry = pv.load_registry()
    mapping: dict[str, object] = {}
    expected: list[str] = []
    for dependency, (pin_version, pin_sha) in sorted(registry.items()):
        ref_ep = f"repos/{dependency}/git/ref/tags/v{pin_version}"
        commit_ep = f"repos/{dependency}/commits/{pin_sha}"
        mapping[ref_ep] = {"object": {"type": "commit", "sha": pin_sha}}
        mapping[commit_ep] = {"sha": pin_sha}
        expected.extend([ref_ep, commit_ep])
    buildkit_routes = [
        f"repos/moby/buildkit/git/ref/tags/{version}",
        f"repos/moby/buildkit/git/tags/{tag_object}",
        f"repos/moby/buildkit/commits/{commit}",
    ]
    mapping[buildkit_routes[0]] = {"object": {"type": "tag", "sha": tag_object}}
    mapping[buildkit_routes[1]] = {
        "tag": version,
        "object": {"type": "commit", "sha": commit},
    }
    mapping[buildkit_routes[2]] = {"sha": commit, "commit": {"tree": {"sha": tree}}}
    expected.extend(buildkit_routes)
    monkeypatch.setattr(pv, "REGISTRY_PATH", _LIVE_REGISTRY)
    _dummy_gh_on_path(monkeypatch, tmp_path)
    calls = _install_script(monkeypatch, mapping)
    assert pv.refresh_registry() == []
    assert calls == expected
    wrong = "f" * 40
    mapping[buildkit_routes[2]] = {"sha": commit, "commit": {"tree": {"sha": wrong}}}
    calls.clear()
    assert pv.refresh_registry() == [
        f"versions.toml: moby/buildkit {version} tree upstream {wrong}, registry says {tree}"
    ]
    assert calls == expected


def test_refresh_registry_schema_errors_stop_before_peeling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills skip-schema in refresh_registry: invalid registry returns before actions."""
    text = read_file_text(_LIVE_REGISTRY).replace('version = "v0.35.2"', 'version = "v0.35.2-rc1"')
    path = tmp_path / "versions.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(pv, "REGISTRY_PATH", path)
    _dummy_gh_on_path(monkeypatch, tmp_path)
    calls = _install_script(monkeypatch, {})
    assert pv.refresh_registry() == [
        "versions.toml: [buildkit] version 'v0.35.2-rc1' must be vX.Y.Z without prerelease"
    ]
    assert calls == []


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
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Kills summary lines dropping the buildkit version and summary formatting drift."""
    sites = sum(len(pv.extract_pins(path)) for path in pv.discover_sources())
    registry = pv.load_registry()
    dependencies = len(registry)
    live_pin = buildkit_pin.load_pin(_LIVE_REGISTRY)
    buildkit_version = buildkit_pin.pin_version(live_pin)
    assert pv.main(["check"]) == 0
    assert capsys.readouterr().out == (
        f"pins verified against registry: {sites} sites, {dependencies} dependencies, buildkit v0.35.2\n"
    )
    _dummy_gh_on_path(monkeypatch, tmp_path)
    tag_object = buildkit_pin.pin_tag_object(live_pin)
    commit = buildkit_pin.pin_commit(live_pin)
    tree = buildkit_pin.pin_tree(live_pin)
    refresh_mapping: dict[str, object] = {}
    refresh_routes: list[str] = []
    for name, (version, sha) in sorted(registry.items()):
        ref_ep = f"repos/{name}/git/ref/tags/v{version}"
        commit_ep = f"repos/{name}/commits/{sha}"
        refresh_mapping[ref_ep] = {"object": {"type": "commit", "sha": sha}}
        refresh_mapping[commit_ep] = {"sha": sha}
        refresh_routes.extend([ref_ep, commit_ep])
    buildkit_routes = [
        f"repos/moby/buildkit/git/ref/tags/{buildkit_version}",
        f"repos/moby/buildkit/git/tags/{tag_object}",
        f"repos/moby/buildkit/commits/{commit}",
    ]
    refresh_mapping[buildkit_routes[0]] = {"object": {"type": "tag", "sha": tag_object}}
    refresh_mapping[buildkit_routes[1]] = {
        "tag": buildkit_version,
        "object": {"type": "commit", "sha": commit},
    }
    refresh_mapping[buildkit_routes[2]] = {"sha": commit, "commit": {"tree": {"sha": tree}}}
    refresh_routes.extend(buildkit_routes)
    calls = _install_script(monkeypatch, refresh_mapping)
    assert pv.main(["refresh"]) == 0
    assert capsys.readouterr().out == (
        f"registry verified upstream: {dependencies} dependencies, buildkit {buildkit_version}\n"
    )
    assert calls == refresh_routes
    outdated_mapping: dict[str, object] = {
        "repos/moby/buildkit/tags?per_page=100": [{"name": buildkit_version}]
    }
    outdated_routes = ["repos/moby/buildkit/tags?per_page=100"]
    for name, (version, _sha) in sorted(registry.items()):
        endpoint = f"repos/{name}/tags?per_page=100"
        outdated_mapping[endpoint] = [{"name": f"v{version}"}]
        outdated_routes.append(endpoint)
    outdated_calls = _install_script(monkeypatch, outdated_mapping)
    assert pv.main(["outdated"]) == 0
    assert capsys.readouterr().out == (
        f"all pins current: {dependencies} dependencies, buildkit {buildkit_version}\n"
    )
    assert outdated_calls == outdated_routes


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
