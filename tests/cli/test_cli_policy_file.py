"""CLI ``--policy``: local validation, exact refusals, padding and UTF-8 argv rows."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path

import httpx
import pytest

from crawlutron.config.policy_file import load_policy_file
from crawlutron_cli.__main__ import EXIT_PROTOCOL, EXIT_SUCCESS, EXIT_USAGE, run_crawl
from crawlutron_cli.client import CrawlClient
from crawlutron_cli.contract import PolicyFileAdvertisement, ServiceContract
from crawlutron_cli.output import redacted_line, report_line
from tests._policy_file_cases import INVALID_UTF8_IDS, INVALID_UTF8_PATHS, VALID_POLICY, write_policy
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
_UTF8_LINE = (
    "crawlutron: invalid --policy: expected valid UTF-8 path text "
    "(for example --policy policy.toml); omit it for no assertion\n"
)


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


def test_a_matching_policy_file_succeeds_and_leaves_the_request_bytes_unchanged(tmp_path) -> None:
    """Assertion only: a matching hash posts the same request bytes as a plain run.
    Killer mutant: CLI merges the policy file into the request payload mutant M20.
    """
    path, expected = _policy(tmp_path)
    code, unflagged = _invoke([URL], well_known_sha=None, capabilities_sha=None)
    assert code == EXIT_SUCCESS
    code, flagged = _invoke([URL, "--policy", str(path)], well_known_sha=expected, capabilities_sha=expected)
    assert code == EXIT_SUCCESS
    unflagged_post = next(request for request in unflagged if request.method == "POST")
    flagged_post = next(request for request in flagged if request.method == "POST")
    assert flagged_post.content == unflagged_post.content
    assert "policy_file_sha256" not in json.loads(flagged_post.content or b"{}")


def test_a_padded_policy_path_succeeds_with_the_same_request_bytes(capsys, tmp_path) -> None:
    """Padded paths resolve through one resolver and post the same bytes as an unpadded path.
    Killer mutant: skip resolve_policy_path so the padding becomes part of the filename mutant M15.
    """
    path, expected = _policy(tmp_path)
    code, padded = _invoke(
        [URL, "--policy", f"  {path}  "], well_known_sha=expected, capabilities_sha=expected
    )
    assert code == EXIT_SUCCESS
    code, plain = _invoke([URL, "--policy", str(path)], well_known_sha=expected, capabilities_sha=expected)
    assert code == EXIT_SUCCESS
    assert next(r.content for r in padded if r.method == "POST") == next(
        r.content for r in plain if r.method == "POST"
    )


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
        pytest.param(
            SHA_B,
            SHA_B,
            200,
            f"crawlutron: policy file mismatch: local {{path}} sha256 {{local}} != server loaded "
            f"sha256 {SHA_B}; use the same policy file on both sides\n",
            id="mismatch",
        ),
        pytest.param(
            None,
            None,
            200,
            "crawlutron: server has no policy file loaded; start it with --policy or "
            "CRAWLUTRON_POLICY_FILE, or omit --policy\n",
            id="synthetic-null-hostile-server",
        ),
        pytest.param(
            _OMIT,
            _OMIT,
            200,
            "crawlutron: service does not advertise policy_file_sha256: the service predates this "
            "assertion (upgrade it), or no policy file is loaded there (start it with --policy or "
            "CRAWLUTRON_POLICY_FILE); omit --policy to skip\n",
            id="field-absent",
        ),
        pytest.param(
            _OMIT,
            _OMIT,
            404,
            "warning: /.well-known/crawler-service is absent (service older than 0.6.0); using the "
            "documented default routes\ncrawlutron: service does not advertise policy_file_sha256: "
            "the service predates this assertion (upgrade it), or no policy file is loaded there "
            "(start it with --policy or CRAWLUTRON_POLICY_FILE); omit --policy to skip\n",
            id="old-service",
        ),
        pytest.param(
            123,
            123,
            200,
            "service contract mismatch: /.well-known/crawler-service policy_file_sha256 must be a "
            "string or null, not int\n",
            id="non-string",
        ),
        pytest.param(
            _LOCAL,
            _OMIT,
            200,
            "service contract mismatch: policy file hash advertisement skew: /v1/capabilities does not "
            "declare policy_file_sha256\n",
            id="caps-only-present",
        ),
        pytest.param(
            _OMIT,
            _LOCAL,
            200,
            "service contract mismatch: policy file hash advertisement skew: /.well-known/crawler-service "
            "does not declare policy_file_sha256\n",
            id="well-only-present",
        ),
        pytest.param(
            _LOCAL,
            SHA_B,
            200,
            "service contract mismatch: policy file hash skew: /.well-known/crawler-service says "
            "{local_repr}, /v1/capabilities says '" + SHA_B + "'\n",
            id="hash-skew-well-to-caps",
        ),
        pytest.param(
            SHA_B,
            _LOCAL,
            200,
            "service contract mismatch: policy file hash skew: /.well-known/crawler-service says '"
            + SHA_B
            + "', /v1/capabilities says {local_repr}\n",
            id="hash-skew-caps-to-well",
        ),
        pytest.param(
            None,
            _LOCAL,
            200,
            "service contract mismatch: policy file hash skew: /.well-known/crawler-service says None, "
            "/v1/capabilities says {local_repr}\n",
            id="null-vs-sha-well-null",
        ),
        pytest.param(
            _LOCAL,
            None,
            200,
            "service contract mismatch: policy file hash skew: /.well-known/crawler-service says "
            "{local_repr}, /v1/capabilities says None\n",
            id="null-vs-sha-caps-null",
        ),
        pytest.param(
            "not-a-sha256",
            "not-a-sha256",
            200,
            "crawlutron: server advertised a malformed policy_file_sha256: expected 64 lowercase "
            "hex digits\n",
            id="malformed-short-word",
        ),
        pytest.param(
            "A" * 64,
            "A" * 64,
            200,
            "crawlutron: server advertised a malformed policy_file_sha256: expected 64 lowercase "
            "hex digits\n",
            id="malformed-uppercase",
        ),
        pytest.param(
            "0" * 63,
            "0" * 63,
            200,
            "crawlutron: server advertised a malformed policy_file_sha256: expected 64 lowercase "
            "hex digits\n",
            id="malformed-too-short",
        ),
        pytest.param(
            "0" * 65,
            "0" * 65,
            200,
            "crawlutron: server advertised a malformed policy_file_sha256: expected 64 lowercase "
            "hex digits\n",
            id="malformed-too-long",
        ),
        pytest.param(
            "g" * 64,
            "g" * 64,
            200,
            "crawlutron: server advertised a malformed policy_file_sha256: expected 64 lowercase "
            "hex digits\n",
            id="malformed-non-hex",
        ),
    ],
)
def test_server_policy_refusals_stop_before_post_with_exact_full_lines(
    capsys, tmp_path, well_known_sha: object, capabilities_sha: object, status: int, expected: str
) -> None:
    """Every server-side policy assertion refusal exits 4 before any crawl POST, exact full line.
    Killer mutants: M17 skew orientation, M18 explicit null, M19 order no HTTP, M30 absent remedy.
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
    assert stderr == expected.format(path=path, local=local_sha, local_repr=repr(local_sha))


@pytest.mark.parametrize(
    ("text", "name", "expected"),
    [
        (
            None,
            "gone.toml",
            "crawlutron: policy_file_missing: {path}: policy file not found; point "
            "CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it\n",
        ),
        (
            "schema_version = [\n",
            "policy.toml",
            "crawlutron: policy_file_parse_error: {path}: malformed TOML: Invalid value "
            "(at end of document)\n",
        ),
        (
            'schema_version = "1999-01-01"\n',
            "policy.toml",
            "crawlutron: policy_file_schema_refusal: {path}: stale schema_version: this build accepts "
            "'2026-06-23'; set schema_version = \"2026-06-23\"\n",
        ),
        (
            'schema_version = "2026-06-23"\n[limits]\ntimeout_seconds = 0\n',
            "policy.toml",
            "crawlutron: policy_file_bound_refusal: {path}: limits.timeout_seconds=0 is outside 1..120; "
            "use a value between 1 and 120\n",
        ),
        (
            VALID_POLICY,
            "policy.yml",
            "crawlutron: policy_file_schema_refusal: {path}: policy files are TOML, not .yml; "
            "rename policy.yml to policy.toml\n",
        ),
        (
            'schema_version = "2026-06-23"\n[hosts]\nalowed = ["example.com"]\n',
            "policy.toml",
            "crawlutron: policy_file_schema_refusal: {path}: unknown key 'hosts.alowed'; accepted: "
            "allowed, denied; did you mean 'allowed'? example: allowed = [\"example.com\"]\n",
        ),
    ],
    ids=["missing", "malformed", "stale-schema", "out-of-range", "yaml-name", "unknown-key"],
)
def test_a_locally_refused_policy_file_exits_two_with_exact_line(
    capsys, tmp_path, text: str | None, name: str, expected: str
) -> None:
    """Local validation shares the loader's named refusals, exact full line, no HTTP door.
    Killer mutant: CLI reports the structured refusal path directly mutant M5b.
    """
    path = tmp_path / name if text is None else write_policy(tmp_path, text, name)
    stderr = _locally_refused(capsys, str(path))
    assert stderr == expected.format(path=path)
    assert "Traceback" not in stderr


def test_a_blank_policy_flag_is_a_usage_refusal(capsys) -> None:
    """Blank --policy carries the path example, exact full line and no HTTP door.
    Killer mutant: flag_refusal drops the blank --policy check.
    """
    stderr = _locally_refused(capsys, "   ")
    assert stderr == (
        "crawlutron: invalid --policy: expected a path to a TOML policy file "
        "(for example --policy policy.toml); omit it for no assertion\n"
    )


@pytest.mark.parametrize("raw", INVALID_UTF8_PATHS, ids=INVALID_UTF8_IDS)
def test_invalid_utf8_policy_paths_refuse_with_the_exact_line(capsys, raw: str) -> None:
    """Invalid UTF-8 argv refuses with exact exit 2, zero HTTP and the documented line.
    Killer mutant: delete the shared UTF-8 path guard in policy_path mutant M16.
    """
    code, record = _invoke([URL, "--policy", raw])
    assert code == EXIT_USAGE
    assert record == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == _UTF8_LINE


def test_a_padded_missing_path_refusal_names_the_trimmed_path(capsys, tmp_path) -> None:
    """A padded missing path refuses naming the trimmed path, not the raw padded string.
    Killer mutant: bypass resolve_policy_path before loading mutant M15.
    """
    path = tmp_path / "gone.toml"
    stderr = _locally_refused(capsys, f"  {path}  ")
    assert stderr == (
        f"crawlutron: policy_file_missing: {path}: policy file not found; point "
        "CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it\n"
    )


def test_the_policy_flag_wins_over_the_env_path(monkeypatch, capsys, tmp_path) -> None:
    """The explicit --policy path is used even when the env names another (bad) file.
    Killer mutant: CLI resolves --policy from CRAWLUTRON_POLICY_FILE first.
    """
    monkeypatch.setenv("CRAWLUTRON_POLICY_FILE", str(tmp_path / "absent.toml"))
    path, expected = _policy(tmp_path)
    code, record = _invoke([URL, "--policy", str(path)], well_known_sha=expected, capabilities_sha=expected)
    assert code == EXIT_SUCCESS
    assert "POST" in _methods(record)


def test_the_cli_diagnostic_line_uses_the_shared_redaction_door(capsys) -> None:
    """The CLI diagnostic line composes redacted_line before reporting stderr.
    Killer mutant: the CLI diagnostic line bypasses redacted_line mutant M5.
    """
    report_line(redacted_line("crawlutron: bad https://user:secret@example.com/policy.toml?token=secret"))
    assert capsys.readouterr().err == "crawlutron: bad [REDACTED]\n"


def test_a_url_shaped_policy_path_is_redacted_in_its_exact_refusal(capsys) -> None:
    """A credential embedded in a URL-shaped path never reaches the terminal refusal.
    Killer mutant: CLI reports the structured refusal path directly mutant M5b.
    """
    stderr = _locally_refused(capsys, "https://user:secret@example.com/policy.toml")
    assert stderr == (
        "crawlutron: policy_file_missing: [REDACTED] policy file not found; "
        "point CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it\n"
    )


def test_a_padded_url_shaped_path_is_redacted_after_trimming(capsys) -> None:
    """Padding is trimmed before the refusal, which still redacts the URL-shaped path.
    Killer mutant: skip resolve_policy_path, leaving padding on the path mutant M15.
    """
    stderr = _locally_refused(capsys, "  https://user:secret@example.com/policy.toml  ")
    assert stderr == (
        "crawlutron: policy_file_missing: [REDACTED] policy file not found; "
        "point CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it\n"
    )


def test_a_contract_mismatch_renders_the_local_path_redacted(capsys, tmp_path) -> None:
    """The mismatch message reports the local path through redacted_text, never raw secret.
    Killer mutant: contract alters the same-file advice mutant M21-mismatch.
    """
    secret_dir = tmp_path / "user:secret@example.com"
    secret_dir.mkdir()
    path, local_sha = _policy(secret_dir)
    stderr = _refused(
        capsys,
        [URL, "--policy", str(path)],
        well_known_sha=SHA_B,
        capabilities_sha=SHA_B,
    )
    assert stderr == (
        f"crawlutron: policy file mismatch: local [REDACTED] sha256 {local_sha} != server "
        f"loaded sha256 {SHA_B}; use the same policy file on both sides\n"
    )
    assert "secret" not in stderr


def test_contract_refusal_renders_local_path_redacted_exact_line(tmp_path) -> None:
    """The contract refusal message itself redacts the local path, before any CLI sink.
    Killer mutant: contract renders local.path raw mutant M5c.
    """
    secret_dir = tmp_path / "user:secret@example.com"
    secret_dir.mkdir()
    path, local_sha = _policy(secret_dir)
    local = load_policy_file(path)
    contract = ServiceContract(
        crawl_path="/v1/crawl",
        admit_path="/v1/admit",
        result_template="/v1/crawl/{request_id}",
        trace_template="/v1/crawl/{request_id}/trace",
        policy_file=PolicyFileAdvertisement(advertised=True, sha256=SHA_B),
    )
    assert contract.policy_file_refusal(local) == (
        f"policy file mismatch: local [REDACTED] sha256 {local_sha} != server loaded sha256 "
        f"{SHA_B}; use the same policy file on both sides"
    )
