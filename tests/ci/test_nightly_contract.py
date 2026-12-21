"""Residual contract tests for nightly.yml not covered by the typed workflow rules."""

from __future__ import annotations

import pathlib
import tomllib

import pytest

from tests._coverage_contract import (
    action_coverage_flags,
    action_literal_cov_flags,
    derived_flags,
)
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from utils.paths import member_import_names

SERVICE_ROOT = REPO_ROOT
WORKFLOW_PATH = SERVICE_ROOT / ".github" / "workflows" / "nightly.yml"
CODEOWNERS_PATH = SERVICE_ROOT / ".github" / "CODEOWNERS"
PYPROJECT_PATH = SERVICE_ROOT / "pyproject.toml"
RUN_TESTS_ACTION_PATH = WORKFLOW_PATH.parent.parent / "actions" / "run-tests" / "action.yml"


def committed_source_pkgs() -> list[str]:
    """The committed [tool.coverage.run].source_pkgs from pyproject.toml."""
    with PYPROJECT_PATH.open("rb") as handle:
        data = tomllib.load(handle)
    source_pkgs = data.get("tool", {}).get("coverage", {}).get("run", {}).get("source_pkgs", [])
    assert isinstance(source_pkgs, list), "source_pkgs must be a list"
    return [str(pkg) for pkg in source_pkgs]


def derived_source_pkgs() -> tuple[str, ...]:
    """The import names derived from uv workspace member wheel metadata."""
    return member_import_names()


def workflow_document() -> dict[object, object]:
    """Load and parse the nightly workflow."""
    import yaml

    document = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(document, dict), "nightly.yml is not a workflow"
    return document


def test_nightly_workflow_exists() -> None:
    """nightly.yml must exist."""
    assert WORKFLOW_PATH.exists(), "nightly.yml does not exist"


def test_nightly_xvfb_prepare_browser_camoufox() -> None:
    """nightly.yml has prepare-browser; the door action handles camoufox/fpgen/xvfb."""
    doc = workflow_document()
    jobs = doc.get("jobs")
    assert isinstance(jobs, dict), "jobs must be a mapping"

    test_job = jobs.get("test")
    assert isinstance(test_job, dict), "test job required"

    steps = test_job.get("steps")
    assert isinstance(steps, list), "test job must have steps"

    prepare_browser = any(
        "prepare-browser" in str(step.get("uses", "")) for step in steps if isinstance(step, dict)
    )
    door = any("run-tests" in str(step.get("uses", "")) for step in steps if isinstance(step, dict))
    assert prepare_browser, "prepare-browser action required"
    assert door, "nightly test job must call the run-tests door"

    action = RUN_TESTS_ACTION_PATH.read_text(encoding="utf-8")
    assert "cache" in action and "camoufox" in action, "the door must cache camoufox"
    assert "camoufox fetch" in action, "the door must fetch camoufox"
    assert "ensure_fpgen_model" in action, "the door must install the fpgen model"
    assert "xvfb-run" in action, "the door must run pytest under xvfb-run"


def test_nightly_env_no_proxy_headless_false() -> None:
    """nightly.yml must set NO_PROXY and CRAWLUTRON_HEADLESS=false for browser tests."""
    action = RUN_TESTS_ACTION_PATH.read_text(encoding="utf-8")
    assert "NO_PROXY: 127.0.0.1,localhost" in action, "bad NO_PROXY in door action"
    assert 'CRAWLUTRON_HEADLESS: "false"' in action, "bad headless in door action"


def test_nightly_coverage_source_pkgs_not_overridden() -> None:
    """Mutant: a dropped migrations flag or copied argv reds this action exact-set row."""
    import yaml

    expected_source_pkgs = committed_source_pkgs()
    assert isinstance(expected_source_pkgs, list), "source_pkgs must be a list"
    derived = list(derived_source_pkgs())
    assert len(expected_source_pkgs) == len(derived), (
        f"committed source_pkgs count {len(expected_source_pkgs)} != derived member count {len(derived)}: "
        f"{expected_source_pkgs} vs {derived}"
    )

    action = RUN_TESTS_ACTION_PATH.read_text(encoding="utf-8")
    expected_cov = derived_flags()
    assert action_coverage_flags() == expected_cov
    assert not action_literal_cov_flags(), action_literal_cov_flags()
    assert "--cov-source" not in action, "must not override --cov-source"
    assert "--cov-config" not in action, "must not override --cov-config"
    steps = yaml.safe_load(action)["runs"]["steps"]
    pytest_step = next(step for step in steps if step.get("name") == "Run pytest")
    exec_lines = [
        line for line in str(pytest_step["run"]).splitlines() if "pytest" in line and "--cov-report=" in line
    ]
    assert len(exec_lines) == 2, f"expected two pytest exec lines, got {len(exec_lines)}"
    for line in exec_lines:
        assert '"${COV_ARGS[@]}"' in line, line


def test_coverage_source_pkgs_match_derived_members() -> None:
    """Drift gate: committed source_pkgs must equal the derived member import names.

    Regenerate with scripts/coverage_source_pkgs.py; app stubs excluded by derived truth.
    """
    committed = set(committed_source_pkgs())
    derived = set(derived_source_pkgs())
    missing = derived - committed
    extra = committed - derived
    assert not missing and not extra, (
        f"pyproject.toml [tool.coverage.run].source_pkgs drift: "
        f"missing {sorted(missing)}, extra {sorted(extra)}; "
        f"regenerate with scripts/coverage_source_pkgs.py"
    )


def test_nightly_codeowners_entry_exists() -> None:
    """nightly.yml must have a CODEOWNERS entry."""
    content = CODEOWNERS_PATH.read_text(encoding="utf-8")
    assert ".github/workflows/nightly.yml" in content, "nightly.yml missing from CODEOWNERS"
    line = [ln for ln in content.splitlines() if ".github/workflows/nightly.yml" in ln][0]
    assert "@adambarber" in line, "nightly.yml must have @adambarber owner"


def _service_dockerfile() -> pathlib.Path:
    """The image definition owned by the app whose wheel it deploys."""
    from tests._ci_contract import service_dockerfile

    return REPO_ROOT / service_dockerfile()


def test_egress_default_deny_contract() -> None:
    """Compose/CI contract: egress is default-deny; only the loopback proxy is the
    sanctioned dial path. Required exceptions: proxy DNS resolution, loopback
    healthcheck, published local ports are exempted and sinkholed."""

    compose_path = REPO_ROOT / "docker-compose.yml"
    dockerfile_path = _service_dockerfile()

    compose = compose_path.read_text(encoding="utf-8")
    dockerfile = dockerfile_path.read_text(encoding="utf-8")

    # Service binds to loopback only; exact mapping with COMPOSE_HOST_PORT
    assert "127.0.0.1:${COMPOSE_HOST_PORT-8765}:8765" in compose, (
        "compose must bind the service port to loopback only with COMPOSE_HOST_PORT"
    )
    assert "0.0.0.0:8765:8765" not in compose, "compose must not bind the service port to all interfaces"
    assert '\n      - "8765:8765"' not in compose, (
        "compose must not expose the service port without a loopback bind"
    )

    # Private targets are blocked by default: the secure default is on.
    assert 'CRAWLUTRON_ALLOW_PRIVATE_TARGETS: "0"' in compose, "compose must block private targets by default"

    # Telemetry sinkholes are declared for the sinks that have no opt-out flag.
    assert "extra_hosts:" in compose, "compose must declare telemetry sinkholes"
    for sink in (
        "mobile.events.data.microsoft.com",
        "browser.events.data.microsoft.com",
        "dc.services.visualstudio.com",
    ):
        assert sink in compose, f"compose must sinkhole telemetry host {sink}"

    # Healthcheck targets loopback only, never 0.0.0.0 or an external host.
    assert "http://localhost:8765/health" in compose, "healthcheck must reference the loopback address"
    assert "0.0.0.0:8765/health" not in compose, "healthcheck must not target all interfaces"
    assert "http://localhost:8888/" in compose, "the egress sidecar's probe must target its own port"

    # The probe is the shipped stdlib script: any HTTP answer counts, so a 4xx
    # cannot false-red the sidecar and a wedged loop cannot false-green it.
    assert "scripts/healthcheck.py" in dockerfile, "the image must ship the healthcheck script"
    assert "CMD curl" not in dockerfile, "the baked probe must not be a 2xx-only curl client"
    assert '"curl", "-f"' not in compose, "the probe must not depend on a 2xx-only client"
    # curl stays installed for the egress runtime proof, which execs it inside the
    # app container to show no direct egress path exists; the probe no longer uses it.
    assert "curl=" in dockerfile, "the egress runtime proof execs curl in the app container"

    # No baked-outbound proxy: the proxy is runtime-managed through the egress door,
    # not baked into the image as an ambient proxy that could bypass the door.
    for line in dockerfile.splitlines():
        stripped = line.strip()
        if stripped.startswith(("ARG ", "ENV ")) and "proxy" in stripped.lower():
            assert "CRAWLUTRON_BASE_IMAGE" in stripped or "PYTHON" in stripped, (
                f"Dockerfile bakes a proxy setting that could bypass the egress door: {stripped}"
            )


_TOPOLOGY_SERVICES = frozenset({"crawlutron", "egress-proxy", "api-ingress", "origin"})
_TOPOLOGY_NETWORKS = frozenset({"internal", "egress", "ingress"})
_ROLE_NETWORKS = {
    "crawlutron": frozenset({"internal"}),
    "egress-proxy": frozenset({"internal", "egress"}),
    "api-ingress": frozenset({"internal", "ingress"}),
    "origin": frozenset({"egress"}),
}


def _compose_files() -> tuple[pathlib.Path, ...]:
    """Every compose layer the fast topology gate owns, derived not hand-listed."""
    from tests._walk_primitives import discovered_files

    return discovered_files(REPO_ROOT, "docker-compose*.yml")


def test_topology_contract_covers_every_discovered_compose_file() -> None:
    """The fast topology gate names every overlay, not just base + egress."""
    from tests._walk_primitives import discovered_files

    attached = getattr(test_egress_topology_contract, "pytestmark", ())
    marks = [mark for mark in attached if mark.name == "parametrize"]
    covered = {path.relative_to(REPO_ROOT).as_posix() for mark in marks for path in mark.args[1]}
    discovered = {
        path.relative_to(REPO_ROOT).as_posix() for path in discovered_files(REPO_ROOT, "docker-compose*.yml")
    }
    assert covered == discovered, f"topology gate misses {sorted(discovered - covered)}"


@pytest.mark.parametrize(
    "compose_path", _compose_files(), ids=lambda path: path.relative_to(REPO_ROOT).as_posix()
)
def test_egress_topology_contract(compose_path: pathlib.Path) -> None:
    """Each discovered layer independently obeys the default-deny topology."""
    import yaml

    document = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = document.get("services", {})
    networks = document.get("networks", {})
    assert services, f"{compose_path.name}: no services declared"
    assert set(services) <= _TOPOLOGY_SERVICES, f"{compose_path.name}: unknown service declared"
    assert set(networks) <= _TOPOLOGY_NETWORKS, f"{compose_path.name}: unknown network declared"

    for name, definition in services.items():
        declared = definition.get("networks")
        if name == "crawlutron" and declared == []:
            continue  # the dev layer detaches the app for standalone use
        if declared:
            assert set(declared) == _ROLE_NETWORKS[name], (
                f"{compose_path.name}: {name} on {declared}, not {sorted(_ROLE_NETWORKS[name])}"
            )
        if name in {"crawlutron", "origin"}:
            assert "ports" not in definition, f"{compose_path.name}: {name} must not publish ports"
        env = definition.get("environment", {})
        if name == "crawlutron" and env.get("CRAWLUTRON_EGRESS_PROXY_URL"):
            assert env["CRAWLUTRON_EGRESS_PROXY_URL"] == "http://egress-proxy:8888"
        if name == "api-ingress" and "ports" in definition:
            assert definition["ports"] == ["127.0.0.1:${COMPOSE_HOST_PORT-8765}:8765"]

    for name, definition in networks.items():
        if "internal" in definition:
            assert (definition["internal"] is True) is (name == "internal"), (
                f"{compose_path.name}: {name} carries the wrong internal flag"
            )


AGENT_DOOR_OVERLAY_NAME = "docker-compose.agentdoor.yml"
AGENT_DOOR_OVERLAY_PATH = REPO_ROOT / AGENT_DOOR_OVERLAY_NAME
BASE_COMPOSE_PATH = REPO_ROOT / "docker-compose.yml"


def _compose_document(path: pathlib.Path) -> dict[str, object]:
    """Parse one compose file, refusing a missing or non-mapping document."""
    import yaml

    assert path.exists(), f"{path.name} does not exist"
    document = yaml.safe_load(read_file_text(path))
    assert isinstance(document, dict), f"{path.name} is not a compose document"
    return {str(key): value for key, value in document.items()}


def _mapping(value: object, where: str) -> dict[str, object]:
    """One compose mapping with string keys, refusing a non-mapping."""
    assert isinstance(value, dict), f"{where} must be a mapping"
    return {str(key): item for key, item in value.items()}


def _published_mappings(definition: object) -> list[str]:
    """Published host mappings for one service, long syntax included."""
    if not isinstance(definition, dict):
        return []
    mappings: list[str] = []
    for entry in definition.get("ports") or []:
        if isinstance(entry, str):
            mappings.append(entry)
        elif isinstance(entry, dict) and "published" in entry:
            host = entry.get("host_ip")
            mappings.append(f"{host}:{entry['published']}" if host else str(entry["published"]))
    return mappings


def _assert_loopback_mapping(mapping: str) -> None:
    """One published mapping must be confined to host loopback, never all interfaces."""
    if mapping.count(":") == 1:
        raise AssertionError(f"bare host mapping publishes on every interface: {mapping!r}")
    host = mapping.rsplit(":", 2)[0]
    if host == "0.0.0.0":
        raise AssertionError(f"published on 0.0.0.0, the door is loopback only: {mapping!r}")
    assert host == "127.0.0.1", f"published on {host}, the door is loopback only: {mapping!r}"


def assert_agent_door_overlay(overlay_path: pathlib.Path) -> None:
    """The agent door overlay is ports-only and publishes egress-proxy on host loopback."""
    overlay = _compose_document(overlay_path)
    services = _mapping(overlay.get("services"), f"{overlay_path.name} services")
    assert set(services) == {"egress-proxy"}, (
        f"{overlay_path.name} must declare exactly the egress-proxy service, got {sorted(services)}"
    )
    definition = _mapping(services["egress-proxy"], f"{overlay_path.name} egress-proxy")
    extra = set(definition) - {"ports"}
    assert not extra, f"overlay must be ports-only; egress-proxy adds {sorted(extra)}"
    assert "networks" not in overlay, (
        "overlay must be ports-only; it must not declare a top-level networks key"
    )
    mappings = _published_mappings(definition)
    assert mappings, f"{overlay_path.name}: egress-proxy declares no published port"
    for mapping in mappings:
        _assert_loopback_mapping(mapping)

    base = _compose_document(BASE_COMPOSE_PATH)
    base_services = _mapping(base.get("services"), "base compose services")
    publishers = {name for name, service in base_services.items() if _published_mappings(service)}
    assert publishers == {"api-ingress"}, (
        f"base compose must publish only api-ingress ports, got {sorted(publishers)}"
    )
    base_mappings = _published_mappings(base_services["api-ingress"])
    assert base_mappings == ["127.0.0.1:${COMPOSE_HOST_PORT-8765}:8765"], (
        f"base api-ingress must publish loopback only, got {base_mappings}"
    )


def test_agent_door_overlay_publishes_loopback_only() -> None:
    """The opt-in agent door is a ports-only overlay on host loopback; base stays loopback."""
    assert_agent_door_overlay(AGENT_DOOR_OVERLAY_PATH)


def test_agent_door_refuses_a_missing_overlay(tmp_path: pathlib.Path) -> None:
    """A missing door overlay is the door gate's refusal; the base gate never asks for it."""
    missing = tmp_path / AGENT_DOOR_OVERLAY_NAME
    with pytest.raises(AssertionError) as raised:
        assert_agent_door_overlay(missing)
    assert "does not exist" in str(raised.value)


def _overlay_with(tmp_path: pathlib.Path, body: str) -> pathlib.Path:
    """Write a mutated agent door overlay into tmp_path, never the real file."""
    path = tmp_path / AGENT_DOOR_OVERLAY_NAME
    path.write_text(f"services:\n  egress-proxy:\n{body}", encoding="utf-8")
    return path


def test_agent_door_refuses_a_bare_host_mapping(tmp_path: pathlib.Path) -> None:
    """`8888:8888` hands every interface an open relay into the egress network."""
    overlay = _overlay_with(tmp_path, '    ports:\n      - "8888:8888"\n')
    with pytest.raises(AssertionError) as raised:
        assert_agent_door_overlay(overlay)
    assert "bare host mapping publishes on every interface" in str(raised.value)


def test_agent_door_refuses_the_all_interfaces_ip(tmp_path: pathlib.Path) -> None:
    """`0.0.0.0:8888:8888` spells the same open relay without the bare form."""
    overlay = _overlay_with(tmp_path, '    ports:\n      - "0.0.0.0:8888:8888"\n')
    with pytest.raises(AssertionError) as raised:
        assert_agent_door_overlay(overlay)
    assert "published on 0.0.0.0, the door is loopback only" in str(raised.value)


def test_agent_door_refuses_an_environment_key(tmp_path: pathlib.Path) -> None:
    """The door carries no policy: an environment key belongs in the base file."""
    overlay = _overlay_with(
        tmp_path,
        '    ports:\n      - "127.0.0.1:8888:8888"\n    environment:\n      FOO: "1"\n',
    )
    with pytest.raises(AssertionError) as raised:
        assert_agent_door_overlay(overlay)
    assert "overlay must be ports-only" in str(raised.value)


@pytest.mark.parametrize(
    "body",
    [
        '    ports:\n      - "127.0.0.1:8888:8888"\n    networks:\n      - internal\n',
        '    ports:\n      - "127.0.0.1:8888:8888"\nnetworks:\n  internal:\n    internal: true\n',
    ],
    ids=["service-networks", "top-level-networks"],
)
def test_agent_door_refuses_a_networks_key(tmp_path: pathlib.Path, body: str) -> None:
    """A door that declares networks or an internal toggle is no longer a port overlay."""
    overlay = _overlay_with(tmp_path, body)
    with pytest.raises(AssertionError) as raised:
        assert_agent_door_overlay(overlay)
    assert "overlay must be ports-only" in str(raised.value)
