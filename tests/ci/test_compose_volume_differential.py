"""Pinned Docker Compose differential for the conservative pre-interpolation parser (#2467)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from subprocess import CompletedProcess

import pytest
import yaml

from tests._subprocess_helpers import run_cmd
from tests.ci import _compose_differential as _cd
from tests.ci._compose_differential import (
    ComposeVersion,
    DifferentialCase,
    _assert_parser_refusal,
    assert_compose_reply,
    compose_expectation,
    live_compose_version,
)
from tests.ci._compose_volume_docs import ALIAS_TARGETS
from tests.ci._egress_mounts import (
    ComposeVolumeError,
    ContainerTarget,
    ShortVolumeBinding,
    parse_compose_volume,
)

pytestmark = pytest.mark.slow

_LOGS = "${COMPOSE_LOGS_DIR:-./logs}"
_CACHE = "${COMPOSE_CACHE_DIR:-./cache}"


def _load_live_compose_version() -> ComposeVersion:
    """Read and refuse the live Docker Compose release before differential rows run."""
    return live_compose_version(_cd.live_version_process())


@pytest.fixture(scope="module")
def compose_version() -> ComposeVersion:
    """The live Docker Compose release; refuses unsupported releases before rows run."""
    return _load_live_compose_version()


def _compose_config(tmp_path: Path, *paths: Path) -> CompletedProcess[str]:
    argv = ["docker", "compose"]
    for path in paths:
        argv.extend(["-f", str(path)])
    argv.extend(["config", "--format", "json"])
    return run_cmd(argv, cwd=tmp_path)


def _write_compose(path: Path, volumes: list[object]) -> Path:
    document = {"services": {"app": {"image": "busybox", "volumes": volumes}}}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def _run_compose_case(
    tmp_path: Path, spec: str, compose_version: ComposeVersion, case: DifferentialCase
) -> CompletedProcess[str]:
    """Run one compose case and assert its version-specific reply."""
    path = _write_compose(tmp_path / "docker-compose.yml", [spec])
    done = _compose_config(tmp_path, path)
    reply = compose_expectation(compose_version, case)
    assert_compose_reply(reply, done)
    return done


def _config_volumes(
    tmp_path: Path, volumes: Sequence[str], compose_version: ComposeVersion, case: DifferentialCase
) -> list[dict[str, object]]:
    services = {
        f"s{index}": {"image": "busybox", "volumes": [volume]} for index, volume in enumerate(volumes)
    }
    path = tmp_path / "docker-compose.yml"
    path.write_text(yaml.safe_dump({"services": services}), encoding="utf-8")
    done = _compose_config(tmp_path, path)
    reply = compose_expectation(compose_version, case)
    assert_compose_reply(reply, done)
    parsed: object = json.loads(done.stdout)
    assert isinstance(parsed, dict)
    configured_services = parsed["services"]
    assert isinstance(configured_services, dict)
    configured: list[dict[str, object]] = []
    for index in range(len(volumes)):
        service = configured_services[f"s{index}"]
        assert isinstance(service, dict)
        service_volumes = service["volumes"]
        assert isinstance(service_volumes, list) and len(service_volumes) == 1
        volume = service_volumes[0]
        assert isinstance(volume, dict)
        configured.append(volume)
    return configured


def test_docker_compose_version_is_supported_by_the_differential_oracle(
    compose_version: ComposeVersion,
) -> None:
    """The live release must carry a measured differential expectation table."""
    assert compose_version in ComposeVersion


def test_compose_normalizes_aliases_to_the_canonical_container_target(
    tmp_path: Path, compose_version: ComposeVersion
) -> None:
    """Kills double-slash-not-collapsed and alias-unparsed mutants against real Compose normalization."""
    configured = _config_volumes(
        tmp_path,
        [f"{source}:{spelling}" for spelling, _canonical, source, _literal in ALIAS_TARGETS],
        compose_version,
        DifferentialCase.ALIASES,
    )
    for index, (spelling, canonical, _source, _literal) in enumerate(ALIAS_TARGETS):
        target = configured[index]["target"]
        assert target == canonical
        assert target == ContainerTarget.parse(spelling).canonical


def test_compose_override_replaces_base_mount_with_alias_literal(
    tmp_path: Path, compose_version: ComposeVersion
) -> None:
    """Kills override-document-skipped mutant: Compose replaces the base mount by normalized target."""
    base = _write_compose(tmp_path / "docker-compose.yml", [f"{_LOGS}:/app/logs", f"{_CACHE}:/app/cache"])
    override = _write_compose(
        tmp_path / "docker-compose.override.yml", ["./evil:/app/logs/", "./bad:/app/cache/"]
    )
    done = _compose_config(tmp_path, base, override)
    reply = compose_expectation(compose_version, DifferentialCase.OVERRIDE)
    assert_compose_reply(reply, done)
    volumes = json.loads(done.stdout)["services"]["app"]["volumes"]
    assert [(volume["target"], Path(volume["source"])) for volume in volumes] == [
        ("/app/logs", (tmp_path / "evil").resolve()),
        ("/app/cache", (tmp_path / "bad").resolve()),
    ]


@pytest.mark.parametrize(
    ("spec", "message", "case"),
    [
        (
            "${HOST:-localhost:8080}:/app/logs",
            "compose volume entry '${HOST:-localhost:8080}:/app/logs' has a colon inside interpolation",
            DifferentialCase.BRACE_COLON,
        ),
        (
            "./logs:/app/$${X",
            "compose volume target '/app/$${X' contains an escaped interpolation brace",
            DifferentialCase.ESCAPED_BRACE,
        ),
    ],
    ids=["brace-colon", "escaped-brace"],
)
def test_compose_rejects_spellings_the_parser_refuses_with_named_errors(
    tmp_path: Path, spec: str, message: str, case: DifferentialCase, compose_version: ComposeVersion
) -> None:
    """Kills colon-interpolation and escaped-brace mutants: Compose names each parse refusal."""
    _run_compose_case(tmp_path, spec, compose_version, case)
    _assert_parser_refusal(spec, message)


@pytest.mark.parametrize(
    ("spec", "reason", "case"),
    [
        ("./logs:/app/logs:unknown", "unknown option 'unknown'", DifferentialCase.UNKNOWN_OPTION),
        ("./logs:/app/logs:ro,", "a trailing empty option", DifferentialCase.TRAILING_EMPTY_OPTION),
        ("./logs:/app/logs:,ro", "an empty option", DifferentialCase.EMPTY_OPTION),
    ],
    ids=["unknown-option", "trailing-empty-option", "empty-option"],
)
def test_compose_accepts_option_spellings_the_parser_strictly_refuses(
    tmp_path: Path, spec: str, reason: str, case: DifferentialCase, compose_version: ComposeVersion
) -> None:
    """Documents deliberate strict refusals: Compose accepts them, the parser refuses them by name."""
    _run_compose_case(tmp_path, spec, compose_version, case)
    _assert_parser_refusal(spec, f"compose volume entry {spec!r} has {reason}")


def test_compose_drive_relative_short_forms_divergence_is_pinned(
    tmp_path: Path, compose_version: ComposeVersion
) -> None:
    """Kills drive-relative-alignment-drift mutant: exact Compose targets versus parser fields pinned."""
    configured = _config_volumes(tmp_path, ["C:foo", "a:b"], compose_version, DifferentialCase.DRIVE_RELATIVE)
    assert [(volume["type"], volume.get("source"), volume["target"]) for volume in configured] == [
        ("volume", None, "C:foo"),
        ("volume", None, "a:b"),
    ]
    for spec, source, target in (("C:foo", "C", "foo"), ("a:b", "a", "b")):
        binding = parse_compose_volume(spec)
        assert isinstance(binding, ShortVolumeBinding)
        assert (binding.source, binding.target.raw) == (source, target)


def test_compose_binds_single_letter_drive_relative_source_parser_refuses(
    tmp_path: Path, compose_version: ComposeVersion
) -> None:
    """Kills drive-relative-alignment-drift mutant: exact Compose bind versus named parser refusal."""
    spec = "C:foo:/app/cache"
    configured = _config_volumes(tmp_path, [spec], compose_version, DifferentialCase.SINGLE_LETTER_BIND)
    assert configured[0]["type"] == "bind"
    assert Path(str(configured[0]["source"])) == (tmp_path / "C:foo").resolve()
    assert configured[0]["target"] == "/app/cache"
    with pytest.raises(ComposeVolumeError) as caught:
        parse_compose_volume(spec)
    assert str(caught.value) == f"compose volume entry {spec!r} has unknown option '/app/cache'"


def test_compose_accepts_literal_dollar_targets_the_parser_accepts(
    tmp_path: Path, compose_version: ComposeVersion
) -> None:
    """Kills literal-dollar-refused mutant: Compose and parser accept; Compose config re-escapes $ as $$."""
    targets = (
        ("/app/foo$", "/app/foo$$"),
        ("/app/$1", "/app/$$1"),
        ("/app/$-", "/app/$$-"),
        ("/app/$é", "/app/$$é"),
        ("$$TARGET", "$$TARGET"),
        ("/app/$$$", "/app/$$$$"),
    )
    configured = _config_volumes(
        tmp_path,
        [f"./logs:{raw}" for raw, _escaped in targets],
        compose_version,
        DifferentialCase.LITERAL_DOLLARS,
    )
    assert [volume["target"] for volume in configured] == [escaped for _raw, escaped in targets]
    for raw, _escaped in targets:
        assert parse_compose_volume(f"./logs:{raw}").target.raw == raw
