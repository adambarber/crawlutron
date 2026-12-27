"""Shared policy-path UTF-8 checks across service flag, env loader, audit and CLI audit."""

from __future__ import annotations

import httpx
import pytest

from crawlutron.config.policy_path import PATH_REFUSAL, PolicyPathRefusal, resolve_policy_path
from crawlutron.config.settings_cache import load_configuration
from crawlutron.deployment_audit import audit_report
from crawlutron.safety.json_safe import dump_json
from crawlutron_cli.__main__ import EXIT_USAGE, run_crawl
from crawlutron_cli.__main__ import main as cli_main
from tests._audit_cases import clean_audit_env
from tests._log_sink import records, service_json_sink
from tests._policy_file_cases import INVALID_UTF8_IDS, INVALID_UTF8_PATHS
from tests.cli._contract_fixture import URL, client_for, empty_envelope, recording

_UTF8_DETAIL = "expected valid UTF-8 path text (for example --policy policy.toml); omit it for no assertion"
_SERVICE_LINE = f"crawlutron-service: {PATH_REFUSAL}: {_UTF8_DETAIL}\n"
_REFUSAL_LINE = f"{PATH_REFUSAL}: {_UTF8_DETAIL}"
_OVERSIZED_PATH = "a" * 5000 + ".toml"
_USABLE_DETAIL = "expected a usable path: File name too long; use an existing policy.toml"
_CLI_OVERSIZED_LINE = f"crawlutron: invalid --policy: {_USABLE_DETAIL}\n"
_CONTROL_DETAIL = (
    "expected a path without control characters (for example --policy policy.toml); omit it for no assertion"
)
_CLI_CONTROL_LINE = f"crawlutron: invalid --policy: {_CONTROL_DETAIL}\n"
_SERVICE_OVERSIZED_LINE = f"crawlutron-service: {PATH_REFUSAL}: {_USABLE_DETAIL}\n"
_SERVICE_CONTROL_LINE = f"crawlutron-service: {PATH_REFUSAL}: {_CONTROL_DETAIL}\n"
_CONTROL_CASES = (
    pytest.param("a\x00b.toml", id="nul"),
    pytest.param("a\nb.toml", id="newline"),
    pytest.param("\x1bpolicy.toml", id="esc"),
)
_ENV_CONTROL_CASES = (
    pytest.param("a\nb.toml", id="newline"),
    pytest.param("\x1bpolicy.toml", id="esc"),
)


def _clean_service_env(monkeypatch) -> None:
    for name in ("CRAWLUTRON_WORKERS", "CRAWLUTRON_HOST", "CRAWLUTRON_LOG_LEVEL", "CRAWLUTRON_POLICY_FILE"):
        monkeypatch.delenv(name, raising=False)


def _service_start_refusal(monkeypatch, capsys, argv: list[str], *, env_path: str | None = None) -> str:
    """Run the service door expecting an exit-2 refusal with no serve and no traceback."""
    from crawlutron_service import __main__ as service_main

    _clean_service_env(monkeypatch)
    if env_path is not None:
        monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", env_path)
    served: list[object] = []
    monkeypatch.setattr(service_main.uvicorn, "run", lambda *a, **k: served.append((a, k)))
    assert service_main.main(argv) == 2
    assert served == []
    err = capsys.readouterr().err
    assert "Traceback" not in err
    return err


@pytest.mark.parametrize("raw", INVALID_UTF8_PATHS, ids=INVALID_UTF8_IDS)
@pytest.mark.parametrize("via", ["flag", "env"])
def test_service_refuses_invalid_utf8_without_serving(monkeypatch, capsys, raw: str, via: str) -> None:
    """The service flag and env both share the typed UTF-8 refusal, exit 2 and never serve.
    Killer mutants: drop the --policy base refusal catch M16d or catch only PolicyFileRefusal M16e.
    """
    argv = ["--policy", raw] if via == "flag" else []
    env_path = None if via == "flag" else raw
    assert _service_start_refusal(monkeypatch, capsys, argv, env_path=env_path) == _SERVICE_LINE


@pytest.mark.parametrize("raw", INVALID_UTF8_PATHS, ids=INVALID_UTF8_IDS)
def test_env_loader_refuses_invalid_utf8_purely_with_typed_reason(monkeypatch, tmp_path, raw: str) -> None:
    """The env loader raises the shared typed refusal and emits zero records.
    Killer mutant: bypass resolve_policy_path in _configured_policy_file mutant M15.
    """
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", raw)
    log_file = tmp_path / "path-refusal.jsonl"
    with service_json_sink(log_file):
        with pytest.raises(PolicyPathRefusal) as caught:
            load_configuration()
        assert records(log_file) == []
    refusal = caught.value
    assert refusal.reason == PATH_REFUSAL
    assert str(refusal) == _REFUSAL_LINE
    assert refusal.args == (_REFUSAL_LINE,)


def test_resolve_policy_path_raises_the_same_typed_reason_for_cli_and_env() -> None:
    """CLI and env share one typed resolver; padded surrogates refuse identically.
    Killer mutant: resolve_policy_path skips ensure_policy_path_text mutant M16f.
    """
    with pytest.raises(PolicyPathRefusal) as caught:
        resolve_policy_path("  \udcff  ")
    assert caught.value.reason == PATH_REFUSAL
    assert caught.value.detail == _UTF8_DETAIL


def _cli_local_refusal(capsys, argv: list[str]) -> tuple[int, list[httpx.Request], str]:
    """Run run_crawl with a recording client and return code, request record and stderr."""
    recorded_requests: list[httpx.Request] = []
    client = client_for(recording(recorded_requests, empty_envelope))
    try:
        code = run_crawl(argv, client=client)
    finally:
        client.close()
    captured = capsys.readouterr()
    assert captured.out == ""
    return code, recorded_requests, captured.err


def test_cli_refuses_an_oversized_policy_path_with_exact_line_and_no_http(capsys) -> None:
    """A stat-refused 5000-char --policy exits 2 with the shared path line, never 70 or HTTP.
    Killer mutants: revert CLI catch to PolicyFileRefusal only M23b; drop the stat OSError catch M16c.
    """
    code, record, err = _cli_local_refusal(capsys, [URL, "--policy", _OVERSIZED_PATH])
    assert code == EXIT_USAGE
    assert record == []
    assert err == _CLI_OVERSIZED_LINE
    assert "Traceback" not in err


@pytest.mark.parametrize("raw", _CONTROL_CASES)
def test_cli_refuses_control_character_policy_paths_with_exact_line(capsys, raw: str) -> None:
    """Control characters in --policy refuse as invalid --policy, exact line, zero HTTP.
    Killer mutants: revert CLI catch to PolicyFileRefusal only M23b; drop the Cc branch M16b.
    """
    code, record, err = _cli_local_refusal(capsys, [URL, "--policy", raw])
    assert code == EXIT_USAGE
    assert record == []
    assert err == _CLI_CONTROL_LINE
    assert "Traceback" not in err


@pytest.mark.parametrize("raw", _CONTROL_CASES)
def test_service_flag_refuses_control_character_policy_paths_with_exact_line(
    monkeypatch, capsys, raw: str
) -> None:
    """The service flag renders the shared control-character path refusal line exactly.
    Killer mutants: drop the --policy base refusal catch M16d; drop the Cc branch M16b.
    """
    err = _service_start_refusal(monkeypatch, capsys, ["--policy", raw])
    assert err == _SERVICE_CONTROL_LINE


@pytest.mark.parametrize("raw", _ENV_CONTROL_CASES)
def test_service_env_refuses_control_character_policy_paths_with_exact_line(
    monkeypatch, capsys, raw: str
) -> None:
    """The service env renders the shared control-character path refusal line exactly.
    Killer mutants: catch only PolicyFileRefusal at service startup M16e; drop the Cc branch M16b.
    """
    err = _service_start_refusal(monkeypatch, capsys, [], env_path=raw)
    assert err == _SERVICE_CONTROL_LINE


@pytest.mark.parametrize("raw", _ENV_CONTROL_CASES)
def test_audit_env_control_character_policy_path_is_a_named_refusal(monkeypatch, raw: str) -> None:
    """An env control-character path is a structured path refusal with exact detail once.
    Killer mutants: audit resolve catch M16g; Cc branch M16b; duplicate prefix M31.
    """
    clean_audit_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", raw)
    report = audit_report()
    info = report["policy_file"]
    assert isinstance(info, dict)
    expected = f"{PATH_REFUSAL}: {_CONTROL_DETAIL}"
    assert [info["status"], info["reason"], info["path"]] == ["refused", PATH_REFUSAL, None]
    assert info["detail"] == expected
    rows = report["checks"]
    assert isinstance(rows, list)
    row = next(row for row in rows if isinstance(row, dict) and row["name"] == "policy_file")
    assert row["detail"] == expected
    assert report["verdict"] == "FAIL"
    assert "Traceback" not in dump_json(report)


def test_service_env_oversized_policy_path_refuses_exit_two_without_serving(monkeypatch, capsys) -> None:
    """An oversized CRAWLUTRON_POLICY_FILE refuses startup through the shared base owner.
    Killer mutants: catch only PolicyFileRefusal at service startup M16e; drop stat OSError M16c.
    """
    err = _service_start_refusal(monkeypatch, capsys, [], env_path=_OVERSIZED_PATH)
    assert err == _SERVICE_OVERSIZED_LINE


def test_audit_oversized_env_policy_path_is_a_named_refusal(monkeypatch) -> None:
    """An oversized env path is the structured path refusal, never a traceback escape.
    Killer mutants: catch only PolicyFileRefusal at audit load M24; drop stat OSError M16c.
    """
    clean_audit_env(monkeypatch)
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", _OVERSIZED_PATH)
    report = audit_report()
    info = report["policy_file"]
    assert isinstance(info, dict)
    assert [info["status"], info["reason"]] == ["refused", PATH_REFUSAL]
    assert info["detail"] == f"{PATH_REFUSAL}: {_USABLE_DETAIL}"
    assert info["path"] == _OVERSIZED_PATH
    assert report["verdict"] == "FAIL"
    assert "Traceback" not in dump_json(report)


def test_cli_policy_flag_front_and_back_order_are_identical(capsys, tmp_path) -> None:
    """Both `--policy PATH URL` and `URL --policy PATH` refuse identically before any HTTP.
    Killer mutant: route only URL-headed argv to the crawl parser mutant M29.
    """
    missing = str(tmp_path / "gone.toml")
    front_code = cli_main(["--policy", missing, URL])
    front = capsys.readouterr()
    back_code = cli_main([URL, "--policy", missing])
    back = capsys.readouterr()
    expected = (
        f"crawlutron: policy_file_missing: {missing}: policy file not found; point "
        "CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it\n"
    )
    assert front_code == back_code == EXIT_USAGE
    assert front.out == back.out == ""
    assert front.err == back.err == expected
