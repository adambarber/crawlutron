"""CLI ``--policy``: local file validation and refusal on a server hash mismatch."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest

from crawlutron_cli.__main__ import EXIT_PROTOCOL, EXIT_SUCCESS, EXIT_USAGE, run_crawl
from crawlutron_cli.client import CrawlClient
from tests._policy_file_cases import VALID_POLICY, write_policy
from tests.cli._contract_fixture import (
    CAPABILITIES,
    URL,
    WELL_KNOWN,
    discovery,
    empty_envelope,
    recording,
)

SHA_A = "a" * 64
SHA_B = "b" * 64


def _document(base: Mapping[str, object], value: object) -> dict[str, object]:
    document = dict(base)
    if value is _OMIT:
        document.pop("policy_file_sha256", None)
    else:
        document["policy_file_sha256"] = value
    return document


class _Omit:
    pass


_OMIT = _Omit()


def _invoke(
    argv: list[str],
    *,
    well_known_sha: object = _OMIT,
    capabilities_sha: object = _OMIT,
    crawl_handler=empty_envelope,
    status: int = 200,
) -> tuple[int, list[httpx.Request]]:
    record: list[httpx.Request] = []
    well_known = _document(WELL_KNOWN, well_known_sha)
    capabilities = _document(CAPABILITIES, capabilities_sha)
    handler = discovery(crawl_handler, well_known=well_known, capabilities=capabilities, status=status)
    http_client = httpx.Client(transport=httpx.MockTransport(recording(record, handler)))
    client = CrawlClient(base_url="http://service.example", api_key=None, timeout=5.0, client=http_client)
    try:
        code = run_crawl(argv, client=client)
    finally:
        client.close()
    return code, record


def _policy(tmp_path: Path, text: str = VALID_POLICY, name: str = "policy.toml") -> tuple[Path, str]:
    path = write_policy(tmp_path, text, name)
    return path, hashlib.sha256(text.encode("utf-8")).hexdigest()


def _methods(record: list[httpx.Request]) -> list[str]:
    return [request.method for request in record]


def _refused(
    capsys,
    argv: list[str],
    *,
    well_known_sha: object = _OMIT,
    capabilities_sha: object = _OMIT,
    status: int = 200,
) -> str:
    code, record = _invoke(
        argv,
        well_known_sha=well_known_sha,
        capabilities_sha=capabilities_sha,
        status=status,
    )
    assert code == EXIT_PROTOCOL
    assert "POST" not in _methods(record)
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def _locally_refused(capsys, policy_path: str) -> str:
    code, record = _invoke([URL, "--policy", policy_path])
    assert code == EXIT_USAGE
    assert record == []
    captured = capsys.readouterr()
    assert captured.out == ""
    return captured.err


def test_a_matching_policy_file_succeeds_and_leaves_the_request_unchanged(tmp_path) -> None:
    """Assertion only: a matching hash posts the same crawl payload as a plain run.
    Killer mutant: CLI merges the policy file into the request payload.
    """
    path, expected = _policy(tmp_path)
    code, unflagged = _invoke([URL], well_known_sha=None, capabilities_sha=None)
    assert code == EXIT_SUCCESS
    code, flagged = _invoke([URL, "--policy", str(path)], well_known_sha=expected, capabilities_sha=expected)
    assert code == EXIT_SUCCESS
    unflagged_post = next(request for request in unflagged if request.method == "POST")
    flagged_post = next(request for request in flagged if request.method == "POST")
    sent = json.loads(flagged_post.content or b"{}")
    assert sent == json.loads(unflagged_post.content or b"{}")
    assert "policy_file_sha256" not in sent


def test_without_the_flag_the_cli_ignores_the_policy_file_env(monkeypatch, tmp_path) -> None:
    """Quiet: no --policy never reads CRAWLUTRON_POLICY_FILE, even when it is a missing path.
    Killer mutant: CLI falls back to CRAWLUTRON_POLICY_FILE when --policy is absent.
    """
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(tmp_path / "absent.toml"))
    code, record = _invoke([URL], well_known_sha=None, capabilities_sha=None)
    assert code == EXIT_SUCCESS
    assert "POST" in _methods(record)


_LOCAL = object()


@pytest.mark.parametrize(
    ("well_known_sha", "capabilities_sha", "status", "expected"),
    [
        pytest.param(SHA_B, SHA_B, 200, "policy file mismatch", id="mismatch"),
        pytest.param(None, None, 200, "server has no policy file loaded", id="unloaded"),
        pytest.param(_OMIT, _OMIT, 200, "does not advertise policy_file_sha256", id="field-absent"),
        pytest.param(_OMIT, _OMIT, 404, "does not advertise policy_file_sha256", id="old-service"),
        pytest.param(123, 123, 200, "must be a string or null", id="non-string"),
        pytest.param(_LOCAL, _OMIT, 200, "advertisement skew", id="one-document-present"),
        pytest.param(_LOCAL, SHA_B, 200, "skew", id="document-hash-skew"),
        pytest.param("not-a-sha256", "not-a-sha256", 200, "malformed", id="short-word"),
        pytest.param("A" * 64, "A" * 64, 200, "malformed", id="uppercase"),
        pytest.param("0" * 63, "0" * 63, 200, "malformed", id="too-short"),
        pytest.param("0" * 65, "0" * 65, 200, "malformed", id="too-long"),
        pytest.param("g" * 64, "g" * 64, 200, "malformed", id="non-hex"),
    ],
)
def test_server_policy_refusals_stop_before_post(
    capsys, tmp_path, well_known_sha: object, capabilities_sha: object, status: int, expected: str
) -> None:
    """Every server-side policy assertion refusal exits 4 before any crawl POST.
    Killers: absent/unloaded/malformed/mismatch branches, skew checks, type check and order.
    """
    path, local_sha = _policy(tmp_path)
    well_value = local_sha if well_known_sha is _LOCAL else well_known_sha
    caps_value = local_sha if capabilities_sha is _LOCAL else capabilities_sha
    stderr = _refused(
        capsys,
        [URL, "--policy", str(path)],
        well_known_sha=well_value,
        capabilities_sha=caps_value,
        status=status,
    )
    assert expected in stderr
    if expected == "policy file mismatch":
        assert local_sha in stderr and SHA_B in stderr and "same policy file" in stderr


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        (None, "gone.toml", "policy_file_missing:"),
        ("schema_version = [\n", "policy.toml", "policy_file_parse_error:"),
        ('schema_version = "1999-01-01"\n', "policy.toml", "policy_file_schema_refusal:"),
        (
            'schema_version = "2026-06-23"\n[limits]\ntimeout_seconds = 0\n',
            "policy.toml",
            "policy_file_bound_refusal:",
        ),
        (VALID_POLICY, "policy.yml", "policy_file_schema_refusal:"),
        (
            'schema_version = "2026-06-23"\n[hosts]\nalowed = ["example.com"]\n',
            "policy.toml",
            "policy_file_schema_refusal:",
        ),
    ],
    ids=["missing", "malformed", "stale-schema", "out-of-range", "yaml-name", "unknown-key"],
)
def test_a_locally_refused_policy_file_exits_two_without_any_request(
    capsys, tmp_path, text: str | None, name: str, expected: str
) -> None:
    """Local validation shares the loader's named refusals and dials no HTTP door.
    Killer mutant: CLI skips load_policy_file for --policy or validates after opening a client.
    """
    if text is None:
        path = tmp_path / name
    else:
        path = write_policy(tmp_path, text, name)
    stderr = _locally_refused(capsys, str(path))
    assert stderr.startswith(f"crawlutron: {expected}")
    assert "Traceback" not in stderr


def test_a_blank_policy_flag_is_a_usage_refusal(capsys) -> None:
    """Blank --policy carries the path example and dials no HTTP door.
    Killer mutant: flag_refusal drops the blank --policy check.
    """
    stderr = _locally_refused(capsys, "   ")
    assert "invalid --policy" in stderr
    assert "--policy policy.toml" in stderr


def test_the_policy_flag_wins_over_the_env_path(monkeypatch, capsys, tmp_path) -> None:
    """The explicit --policy path is used even when the env names another (bad) file.
    Killer mutant: CLI resolves --policy from CRAWLUTRON_POLICY_FILE first.
    """
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(tmp_path / "absent.toml"))
    path, expected = _policy(tmp_path)
    code, record = _invoke([URL, "--policy", str(path)], well_known_sha=expected, capabilities_sha=expected)
    assert code == EXIT_SUCCESS
    assert "POST" in _methods(record)


def test_a_url_shaped_policy_path_is_redacted_in_its_refusal(capsys) -> None:
    """A credential embedded in a URL-shaped path never reaches the terminal refusal.
    Killer mutant: CLI reports the raw refusal without redacted_line.
    """
    stderr = _locally_refused(capsys, "https://user:secret@example.com/policy.toml")
    assert "secret" not in stderr
    assert "[REDACTED]" in stderr
