"""Shared policy-path UTF-8 checks across service flag, env loader, audit and CLI audit."""

from __future__ import annotations

import pytest

from crawlutron.config.policy_path import PATH_REFUSAL, PolicyPathRefusal, resolve_policy_path
from crawlutron.config.settings_cache import load_configuration
from tests._log_sink import records, service_json_sink
from tests._policy_file_cases import INVALID_UTF8_IDS, INVALID_UTF8_PATHS

_UTF8_DETAIL = "expected valid UTF-8 path text (for example --policy policy.toml); omit it for no assertion"
_SERVICE_LINE = f"crawlutron-service: {PATH_REFUSAL}: {_UTF8_DETAIL}\n"
_REFUSAL_LINE = f"{PATH_REFUSAL}: {_UTF8_DETAIL}"


def _clean_service_env(monkeypatch) -> None:
    for name in ("CRAWLUTRON_WORKERS", "CRAWLUTRON_HOST", "CRAWLUTRON_LOG_LEVEL", "CRAWLUTRON_POLICY_FILE"):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize("raw", INVALID_UTF8_PATHS, ids=INVALID_UTF8_IDS)
@pytest.mark.parametrize("via", ["flag", "env"])
def test_service_refuses_invalid_utf8_without_serving(monkeypatch, capsys, raw: str, via: str) -> None:
    """The service flag and env both share the typed UTF-8 refusal, exit 2 and never serve.
    Killer mutants: drop the --policy PolicyPathRefusal catch M16d or catch only PolicyFileRefusal M16e.
    """
    from crawlutron_service import __main__ as service_main

    _clean_service_env(monkeypatch)
    argv: list[str] = []
    if via == "flag":
        argv = ["--policy", raw]
    else:
        monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", raw)
    served: list[object] = []
    monkeypatch.setattr(service_main.uvicorn, "run", lambda *a, **k: served.append((a, k)))
    assert service_main.main(argv) == 2
    assert served == []
    err = capsys.readouterr().err
    assert err == _SERVICE_LINE and "Traceback" not in err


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
