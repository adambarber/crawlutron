"""The service's usage door: flags reach the served app and refusals name their remedy."""

from __future__ import annotations

import logging
from typing import cast

import pytest
import uvicorn

from crawlutron.config.env import get_env_text
from crawlutron.config.settings import CrawlerSettings
from crawlutron.config.settings_cache import (
    SettingsStore,
    get_cached_settings,
    install_settings_store,
)
from crawlutron_rest.bind_posture import refuse_private_targets_on_exposed_bind, warn_if_bound_off_loopback
from crawlutron_service import __main__ as service_main
from crawlutron_service.runtime import SERVICE_PORT, resolve_port, runtime_from
from safe_url.host_policy import default_egress_context, reset_private_target_memo
from tests._malformed_matrix import (
    MALFORMED_FORMS,
    QUIET_NAMES,
    REPEATED_KINDS,
    ROSTER_NAMES,
    all_malformed_forms,
    repeated_name,
)
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT

EXIT_USAGE = 2
_HOST_ENV = "CRAWLUTRON_HOST"
_LOG_LEVEL_ENV = "CRAWLUTRON_LOG_LEVEL"


@pytest.fixture(autouse=True)
def _no_ambient_runtime_knobs(monkeypatch):
    """Every case owns host, log level and workers, so a published value cannot leak."""
    for name in (_HOST_ENV, _LOG_LEVEL_ENV, "CRAWLUTRON_WORKERS"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _private_target_memo_reset():
    reset_private_target_memo()
    yield
    reset_private_target_memo()


def _hatch(monkeypatch, value: str) -> None:
    monkeypatch.setenv(default_egress_context().private_target_env, value)
    reset_private_target_memo()


def _start_uvicorn(monkeypatch) -> dict[str, object]:
    recorded: dict[str, object] = {}

    def _capture(app, **kwargs):
        recorded.update(kwargs, app=app)

    monkeypatch.setattr(uvicorn, "run", _capture)
    return recorded


def test_the_service_readme_does_not_advertise_a_refused_pool_total() -> None:
    """Kills the README claim that a fleet pool-size knob exists when sizing is derived."""
    readme_path = REPO_ROOT / "apps/service" / "README.md"
    texts = discovered_files(REPO_ROOT / "apps/service", "README.md", include_content=True)
    text = texts[readme_path]
    assert "CRAWLUTRON_BROWSER_POOL_SIZE" not in text
    assert "derived from" in text
    assert "worker count" in text


@pytest.mark.parametrize("port", [1, SERVICE_PORT, 65535])
def test_resolve_port_accepts_legal_ports(port: int) -> None:
    """A TCP port in range comes back unchanged, neither clamped nor guessed."""
    assert resolve_port(port) == port


@pytest.mark.parametrize("port", [-5, 0, 70000, "8765", True, 8.5])
def test_resolve_port_refuses_with_the_accepted_range_and_an_example(port: object) -> None:
    """DISTINGUISH: out-of-range and non-integer ports raise with range, example and no clamp."""
    with pytest.raises(
        ValueError, match=rf"--port must be an integer between 1 and 65535.*--port {SERVICE_PORT}"
    ):
        resolve_port(cast(int, port))


@pytest.mark.parametrize("flag", ["-5", "0", "70000"])
def test_an_out_of_range_port_flag_exits_two_without_starting(monkeypatch, capsys, flag: str) -> None:
    """DISTINGUISH: the port refusal is its own named line, exit 2, never a traceback."""
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main(["--port", flag]) == EXIT_USAGE
    assert recorded == {}
    error = capsys.readouterr().err
    assert error.startswith("crawlutron-service: --port")
    assert "between 1 and 65535" in error
    assert "Traceback" not in error
    assert "--workers" not in error


@pytest.mark.parametrize("port", [1, 65535])
def test_a_legal_port_flag_reaches_uvicorn(monkeypatch, port: int) -> None:
    """QUIET: both ends of the legal range reach uvicorn unchanged."""
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main(["--port", str(port)]) == 0
    assert recorded["port"] == port


def test_service_policy_refusals_mask_query_secrets_and_keep_quiet_path(monkeypatch, capsys):
    """Kills mutant: crawlutron-service writes raw --policy paths to stderr."""
    rows = [
        (
            "/nonexistent?token=CANARY",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent?token=[REDACTED]: "
            "policy files are TOML, not extensionless; rename nonexistent?token=[REDACTED] to "
            "nonexistent?token=[REDACTED]\n",
        ),
        (
            "/nonexistent?token%zz=CANARY",
            "crawlutron-service: policy_file_schema_refusal: "
            "/nonexistent?token%zz=[REDACTED]: policy files are TOML, not extensionless; "
            "rename nonexistent?token%zz=[REDACTED] to nonexistent?token%zz=[REDACTED]\n",
        ),
        (
            "user:secret@host?token=CANARY",
            "crawlutron-service: policy_file_schema_refusal: "
            "[REDACTED]@host?token=[REDACTED]: policy files are TOML, not extensionless; "
            "rename [REDACTED]@host?token=[REDACTED] to [REDACTED]@host?token=[REDACTED]\n",
        ),
        (
            "/nonexistent?q=hello",
            "crawlutron-service: policy_file_schema_refusal: /nonexistent?q=hello: "
            "policy files are TOML, not extensionless; rename nonexistent?q=hello to "
            "nonexistent?q=hello.toml\n",
        ),
    ]
    for path, expected in rows:
        install_settings_store(SettingsStore())
        monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", path)
        assert service_main.main([]) == EXIT_USAGE
        assert capsys.readouterr().err == expected


def _assert_service_refusal(monkeypatch, capsys, raw: str) -> None:
    """One policy path refusal: exact masked stderr for the raw name."""
    install_settings_store(SettingsStore())
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", f"/nonexistent?{raw}=CANARY")
    assert service_main.main([]) == EXIT_USAGE
    masked = f"nonexistent?{raw}=[REDACTED]"
    assert capsys.readouterr().err == (
        f"crawlutron-service: policy_file_schema_refusal: /{masked}: "
        f"policy files are TOML, not extensionless; rename {masked} to {masked}\n"
    )


@pytest.mark.parametrize(("name", "form"), tuple((n, f) for n in ROSTER_NAMES for f in MALFORMED_FORMS))
def test_service_policy_refusal_masks_every_malformed_form(monkeypatch, capsys, name, form):
    """Every roster name and malformed form masks in the service policy refusal stderr."""
    _assert_service_refusal(monkeypatch, capsys, form.format(name=name))


@pytest.mark.parametrize(("name", "kind"), tuple((n, k) for n in ROSTER_NAMES for k in REPEATED_KINDS))
def test_service_policy_refusal_masks_repeated_percent_artifacts(monkeypatch, capsys, name, kind):
    """Every roster name and repeated kind masks at k=1..12 in service policy refusal stderr."""
    for k in range(1, 13):
        _assert_service_refusal(monkeypatch, capsys, repeated_name(name, kind, k))


@pytest.mark.parametrize("name", QUIET_NAMES)
def test_service_policy_refusal_keeps_quiet_names_exact_under_malformed_and_repeated_artifacts(
    monkeypatch, capsys, name
):
    """Quiet names keep both name and value exact through service policy refusals."""
    for raw in all_malformed_forms(name):
        install_settings_store(SettingsStore())
        monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", f"/nonexistent?{raw}=CANARY")
        assert service_main.main([]) == EXIT_USAGE
        assert capsys.readouterr().err == (
            f"crawlutron-service: policy_file_schema_refusal: /nonexistent?{raw}=CANARY: "
            f"policy files are TOML, not extensionless; rename nonexistent?{raw}=CANARY to "
            f"nonexistent?{raw}=CANARY.toml\n"
        )


def test_runtime_from_refuses_an_out_of_range_port() -> None:
    """The runtime contract itself refuses an unbindable port, not only the CLI."""
    with pytest.raises(ValueError, match="between 1 and 65535"):
        runtime_from(CrawlerSettings.from_mapping({}), port=70000)


def test_an_exposed_host_flag_reaches_the_served_app(monkeypatch, caplog) -> None:
    """`--host 0.0.0.0` must publish the bind so the served app warns about exposure."""
    _hatch(monkeypatch, "0")
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main(["--host", "0.0.0.0"]) == 0
    assert recorded["host"] == "0.0.0.0"
    assert get_env_text(_HOST_ENV) == "0.0.0.0"
    settings = get_cached_settings()
    assert settings.host == "0.0.0.0"
    with caplog.at_level(logging.WARNING):
        warn_if_bound_off_loopback(settings.host)
    assert "anonymous" in caplog.text


def test_a_loopback_flag_replaces_an_exposed_env_bind(monkeypatch, caplog) -> None:
    """`--host 127.0.0.1` over an exposed env bind must leave the served app loopback-only."""
    _hatch(monkeypatch, "1")
    monkeypatch.setenv(_HOST_ENV, "0.0.0.0")
    recorded = _start_uvicorn(monkeypatch)
    with caplog.at_level(logging.WARNING):
        assert service_main.main(["--host", "127.0.0.1"]) == 0
        assert get_env_text(_HOST_ENV) == "127.0.0.1"
        settings = get_cached_settings()
        assert recorded["host"] == "127.0.0.1"
        assert settings.host == "127.0.0.1"
        refuse_private_targets_on_exposed_bind(settings.host)
        warn_if_bound_off_loopback(settings.host)
    assert "anonymous" not in caplog.text


def test_default_boot_stays_quiet_and_publishes_no_bind(monkeypatch, caplog) -> None:
    """QUIET: a flagless start keeps loopback, warns about nothing and invents no env value."""
    _hatch(monkeypatch, "1")
    recorded = _start_uvicorn(monkeypatch)
    with caplog.at_level(logging.WARNING):
        assert service_main.main([]) == 0
        settings = get_cached_settings()
        assert settings.host == "127.0.0.1"
        refuse_private_targets_on_exposed_bind(settings.host)
        warn_if_bound_off_loopback(settings.host)
    assert recorded["host"] == "127.0.0.1"
    assert get_env_text(_HOST_ENV) is None
    assert "anonymous" not in caplog.text


@pytest.mark.parametrize(
    ("flag", "settings_level", "uvicorn_level"),
    [("debug", "debug", "debug"), ("warn", "warn", "warning")],
)
def test_the_log_level_flag_reaches_the_served_app_settings(
    monkeypatch, flag: str, settings_level: str, uvicorn_level: str
) -> None:
    """One flag governs uvicorn and the service's settings logger."""
    install_settings_store(SettingsStore())
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main(["--log-level", flag]) == 0
    assert get_env_text(_LOG_LEVEL_ENV) == flag
    assert get_cached_settings().log_level == settings_level
    assert recorded["log_level"] == uvicorn_level


def test_an_ambient_log_level_survives_a_flagless_start(monkeypatch) -> None:
    """QUIET: without the flag the app keeps the operator's env log level."""
    monkeypatch.setenv(_LOG_LEVEL_ENV, "warning")
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main([]) == 0
    assert get_cached_settings().log_level == "warning"
    assert recorded["log_level"] == "warning"


def test_an_empty_log_level_flag_keeps_the_ambient_level(monkeypatch) -> None:
    """QUIET: an empty flag is unset, so the env level still reaches both consumers."""
    monkeypatch.setenv(_LOG_LEVEL_ENV, "error")
    recorded = _start_uvicorn(monkeypatch)
    assert service_main.main(["--log-level", ""]) == 0
    assert get_env_text(_LOG_LEVEL_ENV) == "error"
    assert get_cached_settings().log_level == "error"
    assert recorded["log_level"] == "error"
