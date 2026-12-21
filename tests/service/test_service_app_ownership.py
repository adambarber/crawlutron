"""The service app owns how the service runs: its wheel, its script, its Dockerfile.

`packages/rest` stays the FastAPI library; `apps/service` is the deployable unit.
"""

from __future__ import annotations

import importlib
import pathlib
import tomllib
from collections.abc import Mapping

import pytest
import yaml

from tests._manifest_contract import console_scripts
from tests._walk_primitives import discovered_files, import_roots, workspace_project
from tests.chokepoint_paths import REPO_ROOT
from utils.hatch_wheel import hatch_wheel_target

SERVICE_APP = "crawlutron-api"
SCRIPT = "crawlutron-service"
EXPECTED_TARGET = "crawlutron_service.__main__:main"
IMPORT_NAME = "crawlutron_service"


def _enable_hatch(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    """Set the private-target hatch and clear the memo so the next boot reads it."""
    from safe_url.host_policy import default_egress_context, reset_private_target_memo

    monkeypatch.setenv(default_egress_context().private_target_env, value)
    reset_private_target_memo()


def _service_import_root() -> str:
    """The service app's wheel import root, derived from every member manifest."""
    roots = [root for root in import_roots() if root.rsplit("/", 1)[-1] == IMPORT_NAME]
    assert roots == [f"apps/service/src/{IMPORT_NAME}"], (
        f"no app member ships {IMPORT_NAME}: the derived import roots are {sorted(import_roots())}"
    )
    return roots[0]


def _service_app_dir() -> pathlib.Path:
    """The member directory owning the service import root."""
    return (REPO_ROOT / _service_import_root()).parents[1]


def _dockerfile() -> pathlib.Path:
    """The service image definition the deployable unit owns."""
    return _service_app_dir() / "Dockerfile"


def _runtime_without_image_config(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path):
    """Import runtime/settings and point the log config at an absent file."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service import runtime as service_runtime

    monkeypatch.setattr(service_runtime, "LOG_CONFIG_PATH", str(tmp_path / "absent.json"))
    return CrawlerSettings, service_runtime


def _write_image_log_config(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    """Import runtime/settings and install a present image log config file."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service import runtime as service_runtime

    config = tmp_path / "uvicorn-log-config.json"
    config.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(service_runtime, "LOG_CONFIG_PATH", str(config))
    return CrawlerSettings, service_runtime, config


def _recorded_main(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> dict[str, object]:
    """Run the CLI entry with uvicorn's run stubbed; return captured kwargs."""
    import uvicorn

    from crawlutron_service import __main__ as service_main

    recorded: dict[str, object] = {}

    def capture(app: str, **kwargs: object) -> None:
        recorded["app"] = app
        recorded.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", capture)
    exit_code = service_main.main(argv)
    assert exit_code == 0
    return recorded


def _wheel_table() -> Mapping[str, object]:
    """The service app's declared wheel build table."""
    directory = _service_app_dir()
    manifest = directory / "pyproject.toml"
    texts = discovered_files(directory, "pyproject.toml", include_content=True)
    assert manifest in texts, f"{manifest} is not a tracked member manifest"
    wheel = hatch_wheel_target(tomllib.loads(texts[manifest]))
    assert wheel is not None, f"{manifest} declares no wheel build target"
    return wheel


def test_hatch_wheel_target_refuses_absent_or_scalar_nodes() -> None:
    """Only a full mapping chain ending in a wheel table is admitted."""
    assert hatch_wheel_target({}) is None
    assert hatch_wheel_target({"tool": []}) is None
    assert hatch_wheel_target({"tool": {"hatch": {"build": {"targets": {"wheel": "scalar"}}}}}) is None
    assert hatch_wheel_target(
        {"tool": {"hatch": {"build": {"targets": {"wheel": {"packages": ["src/x"]}}}}}}
    ) == {"packages": ["src/x"]}


def test_the_service_app_wheel_owns_the_service_script() -> None:
    """`crawlutron-service` is the app's entry point, installed and declared."""
    assert console_scripts(SERVICE_APP).get(SCRIPT) == EXPECTED_TARGET


def test_the_manifest_declares_exactly_one_service_script_owner() -> None:
    """The source the next build reads: one app manifest declares the script."""
    scripts = workspace_project(_service_app_dir()).get("scripts")
    assert scripts == {SCRIPT: EXPECTED_TARGET}
    assert "scripts" not in workspace_project(REPO_ROOT / "packages/rest")


def test_the_service_app_wheel_ships_real_python() -> None:
    """A declaration-only stub is refused: the app owns an import root and no bypass."""
    wheel = _wheel_table()
    assert "bypass-selection" not in wheel, (
        "apps/service still bypasses wheel selection, so its wheel ships no code"
    )
    assert wheel.get("packages") == [f"src/{IMPORT_NAME}"]


def test_the_service_script_target_resolves_to_a_callable() -> None:
    """The declared target names a module and attribute that exist."""
    module_name, _, attribute = EXPECTED_TARGET.partition(":")
    module = importlib.import_module(module_name)
    assert callable(getattr(module, attribute, None))


def test_the_service_app_serves_the_rest_library_app() -> None:
    """The app owns the ASGI target string, and that target is the library's app."""
    from crawlutron_service.runtime import SERVICE_APP as declared

    module_name, _, attribute = declared.partition(":")
    module = importlib.import_module(module_name)
    assert attribute == "app", declared
    assert callable(getattr(module, attribute, None)), f"{declared} does not resolve to a callable app"


def test_the_runtime_contract_keeps_every_documented_default(monkeypatch, tmp_path) -> None:
    """Host/port/workers/log-config/log-level are unchanged from the shell command."""
    CrawlerSettings, service_runtime = _runtime_without_image_config(monkeypatch, tmp_path)
    runtime = service_runtime.runtime_from(CrawlerSettings.from_mapping({}), workers=1)
    assert runtime.host == "127.0.0.1"
    assert runtime.port == 8765
    assert runtime.workers == 1
    assert runtime.log_config is None
    assert runtime.log_level == "info"
    assert runtime.reload is False


def test_a_missing_log_config_falls_back_to_uvicorn_defaults(tmp_path, monkeypatch) -> None:
    """Outside the image the container path is absent: uvicorn's own logging applies."""
    CrawlerSettings, service_runtime = _runtime_without_image_config(monkeypatch, tmp_path)
    assert service_runtime.runtime_from(CrawlerSettings.from_mapping({})).log_config is None


def test_the_image_log_config_is_used_when_present(tmp_path, monkeypatch) -> None:
    """Inside the image the file exists: uvicorn gets that path unchanged."""
    CrawlerSettings, service_runtime, config = _write_image_log_config(tmp_path, monkeypatch)
    resolved = service_runtime.runtime_from(CrawlerSettings.from_mapping({})).log_config
    assert resolved == str(config)


def test_an_explicit_log_config_flag_wins_over_the_image_default(tmp_path, monkeypatch) -> None:
    """The caller's --log-config is authoritative even when the image file exists."""
    CrawlerSettings, service_runtime, _config = _write_image_log_config(tmp_path, monkeypatch)
    resolved = service_runtime.runtime_from(CrawlerSettings.from_mapping({}), log_config="mine.json")
    assert resolved.log_config == "mine.json"


def test_the_runtime_contract_reads_the_operators_env_knobs() -> None:
    """`CRAWLUTRON_HOST` and `CRAWLUTRON_LOG_LEVEL` reach the bind and the log level."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_HOST": "0.0.0.0", "CRAWLUTRON_LOG_LEVEL": "warning"})
    runtime = runtime_from(settings, workers=4)
    assert runtime.host == "0.0.0.0"
    assert runtime.log_level == "warning"
    assert runtime.workers == 4


def test_an_empty_log_level_falls_back_to_the_documented_default() -> None:
    """The shell's `${CRAWLUTRON_LOG_LEVEL:-info}` treated empty as unset; so must the app."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_LOG_LEVEL": ""})
    assert runtime_from(settings, log_level="").log_level == "info"


def test_the_workers_knob_defaults_to_one() -> None:
    """The worker count reads `CRAWLUTRON_WORKERS` through its one home."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    assert runtime_from(CrawlerSettings.from_mapping({})).workers == 1


def test_the_host_flag_comes_from_the_command_line_or_the_settings_home() -> None:
    """`--host` reaches the bind through the settings home the app shares."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_HOST": "127.0.0.1"})
    assert runtime_from(settings).host == "127.0.0.1"


def test_an_alias_level_reaches_uvicorn_as_the_spelling_it_accepts() -> None:
    """Kills a passthrough: `warn` in Runtime.log_level crashed uvicorn before it served."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    settings = CrawlerSettings.from_mapping({"CRAWLUTRON_LOG_LEVEL": "warn"})
    runtime = runtime_from(settings)
    assert runtime.log_level == "warning"
    assert runtime_from(settings, log_level="fatal").log_level == "critical"


def test_a_fatal_alias_names_the_substitution_when_it_reaches_the_consumer(caplog) -> None:
    """Kills a silent lossy rename: `fatal` reaches uvicorn as `critical` and says so."""
    import logging

    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    settings = CrawlerSettings.from_mapping({})
    with caplog.at_level(logging.WARNING):
        runtime = runtime_from(settings, log_level="fatal")
    assert runtime.log_level == "critical"
    assert "fatal" in caplog.text and "critical" in caplog.text
    # Our own normalisation is not a refusal: uvicorn holds the name we send it.
    assert _level_events(caplog, "log_level_unaccepted") == []


def _level_events(caplog: pytest.LogCaptureFixture, event: str) -> list[str]:
    """The message of every captured record reporting ``event``."""
    return [record.getMessage() for record in caplog.records if record.getMessage().startswith(event)]


def _resolved_log_level(caplog: pytest.LogCaptureFixture, level: str) -> str:
    """The spelling uvicorn receives for ``level``, with every level event captured."""
    import logging

    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    with caplog.at_level(logging.DEBUG):
        return runtime_from(CrawlerSettings.from_mapping({}), log_level=level).log_level


def test_a_spelling_uvicorn_dropped_falls_back_to_info_and_names_itself(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Kills a guard that compares our vocabulary against itself: uvicorn's own table decides."""
    import uvicorn.config

    monkeypatch.setattr(uvicorn.config, "LOG_LEVELS", {"debug", "info", "error"})
    assert _resolved_log_level(caplog, "critical") == "info"
    events = _level_events(caplog, "log_level_unaccepted")
    assert [event.split(":")[0] for event in events] == ["log_level_unaccepted for critical"], caplog.text


def test_a_spelling_both_tables_hold_passes_through_quietly(caplog: pytest.LogCaptureFixture) -> None:
    """Kills a guard that reports an error for a level uvicorn accepts."""
    assert _resolved_log_level(caplog, "warning") == "warning"
    assert _level_events(caplog, "log_level_unaccepted") == []


def test_development_reload_pins_one_worker_and_debug_logging() -> None:
    """The dev stage's `--reload --log-level debug` survives: reload cannot fork workers."""
    from crawlutron.config.settings import CrawlerSettings
    from crawlutron_service.runtime import runtime_from

    runtime = runtime_from(CrawlerSettings.from_mapping({}), reload=True, log_level="debug", workers=8)
    assert runtime.reload is True
    assert runtime.workers == 1
    assert runtime.log_level == "debug"


def test_the_entry_point_starts_uvicorn_with_the_runtime_contract(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path
) -> None:
    """`main` hands uvicorn exactly the resolved runtime, and returns its exit code."""
    _CrawlerSettings, service_runtime = _runtime_without_image_config(monkeypatch, tmp_path)
    recorded = _recorded_main(monkeypatch, [])
    assert recorded["app"] == "crawlutron_rest.main:app"
    assert recorded["host"] == "127.0.0.1"
    assert recorded["port"] == 8765
    assert recorded["log_config"] is None  # absent outside the image: uvicorn defaults
    assert recorded["log_level"] == "info"
    assert recorded["reload"] is False


def test_the_entry_point_keeps_the_development_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """`--reload --log-level debug` on the console script is the dev stage's command."""
    recorded = _recorded_main(monkeypatch, ["--reload", "--log-level", "debug"])
    assert recorded["reload"] is True
    assert recorded["log_level"] == "debug"
    assert recorded["workers"] == 1


def test_an_explicit_host_flag_overrides_the_settings_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """`--host` is the command line's own override of the settings bind."""
    from safe_url.host_policy import default_egress_context, reset_private_target_memo

    # The suite enables the hatch for loopback crawling; this test binds a public IP.
    monkeypatch.setenv(default_egress_context().private_target_env, "0")
    reset_private_target_memo()
    recorded = _recorded_main(monkeypatch, ["--host", "0.0.0.0", "--port", "9999"])
    assert recorded["host"] == "0.0.0.0"
    assert recorded["port"] == 9999


def test_the_entry_point_refuses_the_hatch_on_a_public_bind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--host 0.0.0.0` with the global hatch on refuses with a named line, exit 2."""
    import uvicorn

    from crawlutron_service import __main__ as service_main

    _enable_hatch(monkeypatch, "1")
    started: list[str] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: started.append(app))
    assert service_main.main(["--host", "0.0.0.0"]) == 2
    assert started == []
    error = capsys.readouterr().err
    assert error.startswith("crawlutron-service: CRAWLUTRON_ALLOW_PRIVATE_TARGETS")
    assert "Traceback" not in error


def test_the_entry_point_serves_loopback_with_the_hatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator's own loopback bind keeps the hatch working."""
    import uvicorn

    from crawlutron_service import __main__ as service_main

    _enable_hatch(monkeypatch, "1")
    observed: list[dict[str, object]] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: observed.append(kwargs))
    assert service_main.main([]) == 0
    assert observed[0]["host"] == "127.0.0.1"


def test_the_module_runs_as_a_script(monkeypatch: pytest.MonkeyPatch) -> None:
    """`python -m crawlutron_service` is the same door, exiting with its code."""
    import runpy
    import sys

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: None)
    monkeypatch.setattr(sys, "argv", ["crawlutron-service"])
    sys.modules.pop("crawlutron_service.__main__", None)
    try:
        with pytest.raises(SystemExit) as exit_code:
            runpy.run_module("crawlutron_service.__main__", run_name="__main__")
        assert exit_code.value.code == 0
    finally:
        sys.modules.pop("crawlutron_service.__main__", None)


def test_the_service_dockerfile_lives_with_the_deployable_unit() -> None:
    """The image definition moves under the app; the repository root keeps none."""
    assert _dockerfile().is_file(), f"{_dockerfile()} is missing"
    assert not (REPO_ROOT / "Dockerfile").exists(), (
        "the root Dockerfile must move under apps/service: the app owns how the service runs"
    )


def _compose_documents() -> dict[str, object]:
    """Every compose file, parsed, keyed by name."""
    texts = discovered_files(REPO_ROOT, "docker-compose*.yml", include_content=True)
    assert texts, "no compose file is tracked at the repository root"
    return {path.name: yaml.safe_load(text) for path, text in texts.items()}


def test_compose_builds_from_the_app_owned_dockerfile() -> None:
    """Every compose build points at the moved file, with the root context kept.

    An override that only retargets a stage inherits ``dockerfile``/``context``
    from the base file, so this resolves the value compose merges.
    """
    expected = _dockerfile().relative_to(REPO_ROOT).as_posix()
    documents = _compose_documents()
    asserts: list[tuple[str, str, str]] = []
    for name, document in documents.items():
        assert isinstance(document, dict), f"{name} is not a compose document"
        services = document.get("services")
        assert isinstance(services, dict), f"{name} declares no services"
        for service, spec in services.items():
            if not isinstance(spec, dict) or "build" not in spec:
                continue
            build = spec["build"]
            assert isinstance(build, dict), f"{name}:{service} build is not a mapping"
            asserts.append(
                (f"{name}:{service}", str(build.get("dockerfile", "")), str(build.get("context", "")))
            )
    assert asserts, "no compose file builds an image"

    def _base_value(service_key: str, key: str) -> str:
        """The base compose file's value, which an override inherits."""
        base = documents["docker-compose.yml"]
        assert isinstance(base, dict)
        service = service_key.rsplit(":", 1)[-1]
        spec = base["services"][service]
        return str(spec["build"].get(key, "")) if key in spec.get("build", {}) else ""

    for where, dockerfile, context in asserts:
        effective_file = dockerfile or _base_value(where, "dockerfile")
        effective_context = context or _base_value(where, "context")
        assert effective_file == expected, f"{where} builds {effective_file!r}, expected {expected!r}"
        assert effective_context == ".", (
            f"{where} must keep the repository-root build context, got {effective_context!r}"
        )
