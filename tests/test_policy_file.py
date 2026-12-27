"""Policy file loader: TOML schema, five named refusals, and the derived key roster."""

from __future__ import annotations

import hashlib
from dataclasses import fields
from pathlib import Path

import pytest

from crawlutron.admission.policy import PolicyTier
from crawlutron.config.policy_file import (
    PolicyFileRefusal,
    accepted_field_names,
    accepted_key_roster,
    load_policy_file,
    refused_field_homes,
)
from crawlutron.config.policy_path import PATH_REFUSAL, PolicyPathRefusal, resolve_policy_path
from crawlutron.config.settings import CrawlerSettings, setting_field_keys
from crawlutron.models.crawl_policy import POLICY_SCHEMA_VERSION
from tests._policy_file_cases import INVALID_UTF8_IDS, INVALID_UTF8_PATHS, VALID_POLICY, write_policy


def _refusal(tmp_path: Path, text: str, name: str = "policy.toml") -> PolicyFileRefusal:
    path = write_policy(tmp_path, text, name)
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file(path)
    return caught.value


def test_a_valid_policy_file_maps_to_the_settings_env_names(tmp_path: Path) -> None:
    """The adapter emits exactly the conventional CRAWLUTRON_<FIELD> mapping settings consume."""
    text = VALID_POLICY
    policy = load_policy_file(write_policy(tmp_path, text))
    assert policy.path.name == "policy.toml"
    assert policy.schema_version == POLICY_SCHEMA_VERSION
    assert policy.sha256 == hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert dict(policy.mapping) == {
        "CRAWLUTRON_ALLOWED_HOSTS": "file.example,sub.example.org",
        "CRAWLUTRON_DENIED_HOSTS": "denied.example",
        "CRAWLUTRON_ALLOWED_PORTS": "80,443,8443",
        "CRAWLUTRON_DENIED_PORTS": "6379",
        "CRAWLUTRON_RESPECT_ROBOTS": "false",
        "CRAWLUTRON_DEFAULT_TIMEOUT_SECONDS": "12",
        "CRAWLUTRON_DEFAULT_MAX_RETRIES": "2",
    }


def test_a_schema_version_only_file_is_valid_and_declares_nothing(tmp_path: Path) -> None:
    """QUIET: an empty governance file declares no override, so every setting keeps its home."""
    policy = load_policy_file(write_policy(tmp_path, f'schema_version = "{POLICY_SCHEMA_VERSION}"\n'))
    assert dict(policy.mapping) == {}


def test_malformed_toml_is_the_parse_error_refusal(tmp_path: Path) -> None:
    """DISTINGUISH: malformed syntax is its own first token, never a schema verdict."""
    refusal = _refusal(tmp_path, 'schema_version = "2026-06-23"\n[hosts\n')
    assert str(refusal).startswith("policy_file_parse_error:")
    assert refusal.reason == "policy_file_parse_error"
    assert refusal.key_path == ""


def test_a_named_but_missing_file_is_the_missing_refusal(tmp_path: Path) -> None:
    """DISTINGUISH: a missing path names the path and the env knob, not a parse failure."""
    path = tmp_path / "absent.toml"
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file(path)
    refusal = caught.value
    assert str(refusal).startswith("policy_file_missing:")
    assert refusal.reason == "policy_file_missing"
    assert "absent.toml" in str(refusal)
    assert "CRAWLUTRON_POLICY_FILE" in str(refusal)


@pytest.mark.parametrize("name", ["policy.yml", "policy.yaml"])
def test_a_yaml_name_is_refused_with_a_rename_remedy(tmp_path: Path, name: str) -> None:
    """Format is TOML; a YAML-looking name carries the exact rename remedy line."""
    path = tmp_path / name
    path.write_text(VALID_POLICY, encoding="utf-8")
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file(path)
    suffix = path.suffix
    expected = (
        f"policy_file_schema_refusal: {path}: policy files are TOML, not {suffix}; "
        f"rename {name} to policy.toml"
    )
    assert str(caught.value) == expected
    assert caught.value.args == (expected,)


def test_a_stale_schema_version_names_the_accepted_version_and_remedy(tmp_path: Path) -> None:
    """The file validates its own schema_version; the declared value is never echoed."""
    refusal = _refusal(tmp_path, 'schema_version = "1999-01-01"\n')
    assert str(refusal).startswith("policy_file_schema_refusal:")
    assert refusal.key_path == "schema_version"
    assert refusal.accepted == (POLICY_SCHEMA_VERSION,)
    assert POLICY_SCHEMA_VERSION in str(refusal)
    assert "1999-01-01" not in str(refusal)


def test_a_missing_schema_version_carries_the_example_line(tmp_path: Path) -> None:
    """Fail-closed: the version declaration is required, not defaulted to the current one."""
    refusal = _refusal(tmp_path, '[hosts]\nallowed = ["example.com"]\n')
    assert str(refusal).startswith("policy_file_schema_refusal:")
    assert refusal.key_path == "schema_version"
    assert f'schema_version = "{POLICY_SCHEMA_VERSION}"' in refusal.example


@pytest.mark.parametrize(
    "body",
    [
        "schema_version = 20260623\n",
        'schema_version = "2026-06-23"\n[robots]\nrespect = "yes"\n',
        'schema_version = "2026-06-23"\n[hosts]\nallowed = "example.com"\n',
        'schema_version = "2026-06-23"\n[hosts]\nallowed = [1]\n',
        'schema_version = "2026-06-23"\n[limits]\ntimeout_seconds = "30"\n',
        'schema_version = "2026-06-23"\n[limits]\ntimeout_seconds = true\n',
        'schema_version = "2026-06-23"\n[ports]\nallowed = ["80"]\n',
    ],
    ids=[
        "schema-int",
        "robots-string",
        "hosts-string",
        "hosts-int-item",
        "limit-string",
        "limit-bool",
        "port-string",
    ],
)
def test_wrong_types_are_the_schema_refusal(tmp_path: Path, body: str) -> None:
    """RED: a value of the wrong TOML type is refused, never coerced into a plausible setting."""
    refusal = _refusal(tmp_path, body)
    assert str(refusal).startswith("policy_file_schema_refusal:")
    assert refusal.reason == "policy_file_schema_refusal"


def test_an_unknown_key_names_the_accepted_set_nearest_spelling_and_example(
    tmp_path: Path, monkeypatch
) -> None:
    """RED: a typo carries the way back, unlike the bare 'unknown setting keys' ValueError."""
    body = 'schema_version = "2026-06-23"\n[hosts]\nalowed = ["example.com"]\n'
    monkeypatch.chdir(tmp_path)
    Path("policy.toml").write_text(body, encoding="utf-8")
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file("policy.toml")
    refusal = caught.value
    assert str(refusal).startswith("policy_file_schema_refusal:")
    assert refusal.key_path == "hosts.alowed"
    assert refusal.nearest == "allowed"
    assert set(refusal.accepted) == {"allowed", "denied"}
    assert "allowed" in refusal.example and "[" in refusal.example
    text = str(refusal)
    assert "allowed" in text and "denied" in text and "did you mean 'allowed'" in text


def test_an_unknown_top_level_key_names_the_top_level_table_roster(tmp_path: Path) -> None:
    """RED: an unknown table is refused with the tables the file accepts."""
    refusal = _refusal(tmp_path, 'schema_version = "2026-06-23"\n[host]\nallowed = ["x"]\n')
    assert str(refusal).startswith("policy_file_schema_refusal:")
    assert refusal.key_path == "host"
    assert refusal.nearest == "hosts"
    assert set(refusal.accepted) == {"hosts", "limits", "ports", "robots", "schema_version"}
    assert refusal.example


@pytest.mark.parametrize(
    ("body", "env_home"),
    [
        ("global_concurrency = 4\n", "CRAWLUTRON_GLOBAL_CONCURRENCY"),
        ("per_domain_concurrency = 4\n", "CRAWLUTRON_PER_DOMAIN_CONCURRENCY"),
        ("max_batch_size = 10\n", "CRAWLUTRON_MAX_BATCH_SIZE"),
        ("max_concurrent_pages = 4\n", "CRAWLUTRON_MAX_CONCURRENT_PAGES"),
        ("allow_private_targets = true\n", "CRAWLUTRON_ALLOW_PRIVATE_TARGETS"),
        ("workers = 4\n", "CRAWLUTRON_WORKERS"),
        ('tavily_api_key = "secret"\n', "CRAWLUTRON_TAVILY_API_KEY"),
        ('key_admin_token = "secret"\n', "CRAWLUTRON_KEY_ADMIN_TOKEN"),
        ('webhook_secret = "secret"\n', "CRAWLUTRON_WEBHOOK_SECRET"),
        ('cookie_encryption_key = "secret"\n', "CRAWLUTRON_COOKIE_ENCRYPTION_KEY"),
        ("[limits]\nglobal_concurrency = 4\n", "CRAWLUTRON_GLOBAL_CONCURRENCY"),
        ('[secrets]\ntavily_api_key = "secret"\n', "CRAWLUTRON_TAVILY_API_KEY"),
    ],
    ids=[
        "sizing-global",
        "sizing-domain",
        "sizing-batch",
        "sizing-pages",
        "hatch-private",
        "hatch-workers",
        "secret-tavily",
        "secret-admin",
        "secret-webhook",
        "secret-cookie",
        "sizing-in-limits",
        "secret-in-table",
    ],
)
def test_sizing_hatch_and_secret_keys_name_their_env_home(tmp_path: Path, body: str, env_home: str) -> None:
    """RED: a refused category never silently parses; its remedy names the env variable to use."""
    refusal = _refusal(tmp_path, f'schema_version = "{POLICY_SCHEMA_VERSION}"\n{body}')
    assert str(refusal).startswith("policy_file_schema_refusal:")
    assert env_home in str(refusal)


@pytest.mark.parametrize(
    "body",
    [
        "[limits]\ntimeout_seconds = 0\n",
        "[limits]\ntimeout_seconds = 121\n",
        "[limits]\nmax_retries = -1\n",
        "[limits]\nmax_retries = 6\n",
        "[ports]\nallowed = [0]\n",
        "[ports]\nallowed = [70000]\n",
    ],
    ids=[
        "timeout-zero",
        "timeout-high",
        "retries-negative",
        "retries-high",
        "port-zero",
        "port-high",
    ],
)
def test_out_of_range_limits_are_the_bound_refusal(tmp_path: Path, body: str) -> None:
    """DISTINGUISH: an out-of-range value is a bound refusal with the accepted range, never clamped."""
    refusal = _refusal(tmp_path, f'schema_version = "{POLICY_SCHEMA_VERSION}"\n{body}')
    assert str(refusal).startswith("policy_file_bound_refusal:")
    assert refusal.reason == "policy_file_bound_refusal"
    assert refusal.key_path


def test_five_failure_classes_have_five_distinct_first_tokens(tmp_path: Path) -> None:
    """DISTINGUISH: parse, schema, bound, missing and path are told apart by first token."""
    parse = _refusal(tmp_path, "not = [valid\n")
    schema = _refusal(tmp_path, 'schema_version = "1999-01-01"\n')
    bound = _refusal(tmp_path, 'schema_version = "2026-06-23"\n[limits]\ntimeout_seconds = 0\n')
    path = tmp_path / "missing.toml"
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file(path)
    missing = caught.value
    with pytest.raises(PolicyPathRefusal) as path_caught:
        resolve_policy_path("\udcff/policy\udcff.toml")
    path_refusal = path_caught.value
    tokens = [str(item).split(":", 1)[0] for item in (parse, schema, bound, missing, path_refusal)]
    assert tokens == [
        "policy_file_parse_error",
        "policy_file_schema_refusal",
        "policy_file_bound_refusal",
        "policy_file_missing",
        PATH_REFUSAL,
    ]
    assert [item.reason for item in (parse, schema, bound, missing, path_refusal)] == tokens


def test_the_accepted_roster_maps_every_short_key_to_a_field_key() -> None:
    """The closure: short file keys resolve through _field_keys(), never a second env list."""
    roster = accepted_key_roster()
    field_keys = setting_field_keys()
    assert roster
    assert {item.env_name for item in roster} <= field_keys
    accepted = accepted_field_names()
    settings_fields = {item.name for item in fields(CrawlerSettings)}
    assert accepted <= settings_fields
    assert accepted | set(refused_field_homes()) == settings_fields
    assert set(refused_field_homes().values()) <= field_keys


def test_the_closure_covers_every_settings_field_and_every_policy_tier_field() -> None:
    """Each PolicyTier field resolves through the roster to a file-expressible settings field.
    Killer mutant: remove a PolicyTier field from the accepted roster or add a non-tier limits key.
    """
    roster = accepted_key_roster()
    by_field = {item.field: item for item in roster}
    accepted = accepted_field_names()
    settings_fields = {item.name for item in fields(CrawlerSettings)}
    declared_tier_fields = set(PolicyTier.__dataclass_fields__)
    tier_names = {
        name.removeprefix("default_")
        for name in by_field
        if name in declared_tier_fields or name.removeprefix("default_") in declared_tier_fields
    }
    assert tier_names == declared_tier_fields
    for tier_name in tier_names:
        settings_field = tier_name if tier_name in accepted else f"default_{tier_name}"
        assert settings_field in accepted
        assert settings_field in by_field
        assert settings_field in settings_fields
        assert by_field[settings_field].env_name == f"CRAWLUTRON_{settings_field.upper()}"
    limits_rows = [item for item in roster if item.table == "limits"]
    limits_tier_fields = {
        item.field.removeprefix("default_") for item in limits_rows if item.field.startswith("default_")
    }
    assert limits_tier_fields <= declared_tier_fields
    assert all(item.field.startswith("default_") for item in limits_rows)
    tier_rows = {item.field.removeprefix("default_") for item in roster}
    assert tier_rows >= declared_tier_fields


def test_the_roster_document_agrees_with_the_loader_in_both_directions() -> None:
    """Drift: every loader row is documented and every documented row is a loader row."""
    from tests._walk_primitives import read_file_text
    from tests.chokepoint_paths import REPO_ROOT

    text = read_file_text(REPO_ROOT / "docs/policy-file.md")
    documented = {
        (cells[0].strip("`"), cells[1].strip("`"))
        for line in text.splitlines()
        if line.startswith("| `")
        and (cells := [part.strip() for part in line.strip("|").split("|")])
        and len(cells) >= 2
    }
    roster = {(item.table, item.key) for item in accepted_key_roster()}
    assert documented == roster, (
        f"documented-only={sorted(documented - roster)} loader-only={sorted(roster - documented)}"
    )


def test_resolve_policy_path_trims_and_treats_blank_as_unset() -> None:
    """One path resolver: None/blank is unset, any other value is stripped.
    Killer mutant: return the raw value without stripping mutant M15.
    """
    assert resolve_policy_path(None) is None
    assert resolve_policy_path("") is None
    assert resolve_policy_path("   ") is None
    assert resolve_policy_path("  policy.toml \n") == "policy.toml"
    assert resolve_policy_path("/opt/p/policy.toml") == "/opt/p/policy.toml"


@pytest.mark.parametrize("raw", INVALID_UTF8_PATHS, ids=INVALID_UTF8_IDS)
def test_resolve_policy_path_refuses_invalid_utf8(raw: str) -> None:
    """Unpaired surrogates refuse through the shared typed path door.
    Killer mutant: delete the UTF-8 encodable guard mutant M16.
    """
    with pytest.raises(PolicyPathRefusal) as caught:
        resolve_policy_path(raw)
    refusal = caught.value
    assert refusal.reason == PATH_REFUSAL
    assert str(refusal) == (
        "policy_file_path_refusal: expected valid UTF-8 path text "
        "(for example --policy policy.toml); omit it for no assertion"
    )
    assert refusal.args == (str(refusal),)


@pytest.mark.parametrize(
    "raw", ["a\x00b.toml", "a\nb.toml", "\x1bpolicy.toml"], ids=["nul", "newline", "esc"]
)
def test_resolve_policy_path_refuses_control_characters(raw: str) -> None:
    """Embedded Cc controls refuse through the shared typed path door.
    Killer mutant: delete the control-character refusal branch mutant M16b.
    """
    with pytest.raises(PolicyPathRefusal) as caught:
        resolve_policy_path(raw)
    assert caught.value.reason == PATH_REFUSAL
    assert "policy_file_path_refusal: expected a path without control characters" in str(caught.value)


def test_load_policy_file_refuses_an_oversized_path_as_a_path_refusal() -> None:
    """A path the OS cannot stat refuses as a typed path refusal, never an OSError traceback.
    Killer mutant: drop the is_file OSError catch mutant M16c.
    """
    with pytest.raises(PolicyPathRefusal) as caught:
        load_policy_file("a" * 5000 + ".toml")
    assert caught.value.reason == PATH_REFUSAL
    assert str(caught.value).startswith("policy_file_path_refusal: expected a usable path")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "https://user:secret@example.com/policy.toml",
            "policy_file_missing: [REDACTED] policy file not found; "
            "point CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it",
        ),
        (
            "https:/user:secret@example.com/policy.toml",
            "policy_file_missing: [REDACTED] policy file not found; "
            "point CRAWLUTRON_POLICY_FILE at an existing policy.toml or unset it",
        ),
        (
            "https://example.com/policy.toml?token=secret",
            "policy_file_schema_refusal: [REDACTED] policy files are TOML, not [REDACTED] "
            "rename [REDACTED] to policy.toml",
        ),
    ],
    ids=["raw-userinfo", "normalized-userinfo", "query-secret"],
)
def test_hostile_paths_are_redacted_in_str_and_args(tmp_path: Path, raw: str, expected: str) -> None:
    """Both str()/args[0] and the structured fields render redacted, never raw credentials.
    Killer mutants: render the raw f-string mutant M1, store raw path mutant M1b, store raw detail mutant M1c.
    """
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file(raw)
    refusal = caught.value
    assert str(refusal) == expected
    assert refusal.args == (expected,)
    assert refusal.path == "[REDACTED]"
    assert "secret" not in refusal.detail
    assert "secret" not in str(refusal)


def test_a_hostile_unknown_key_redacts_every_exported_refusal_field(tmp_path: Path) -> None:
    """A credential-bearing unknown key never survives on key_path/detail/example fields.
    Killer mutant: store raw key_path mutant M1d.
    """
    body = 'schema_version = "2026-06-23"\n[hosts]\n"https://user:secret@example.com" = ["x"]\n'
    refusal = _refusal(tmp_path, body)
    assert "secret" not in refusal.key_path
    assert "secret" not in refusal.detail
    assert "secret" not in refusal.example
    assert "secret" not in str(refusal)


def test_a_path_refusal_redacts_its_stored_detail() -> None:
    """PolicyPathRefusal stores and renders its detail redacted at construction.
    Killer mutant: skip redacting the stored path detail mutant M28.
    """
    refusal = PolicyPathRefusal("bad https://user:secret@example.com/x")
    assert refusal.detail == "bad [REDACTED]"
    assert refusal.args == ("policy_file_path_refusal: bad [REDACTED]",)
    assert "secret" not in str(refusal)


def test_an_ordinary_missing_path_stays_byte_identical(tmp_path: Path) -> None:
    """QUIET: ordinary paths pass redacted_text unchanged, byte for byte.
    Killer mutant: redacted_text over-redacts an ordinary path mutant M21-quiet.
    """
    path = tmp_path / "absent.toml"
    with pytest.raises(PolicyFileRefusal) as caught:
        load_policy_file(path)
    refusal = caught.value
    expected = (
        f"policy_file_missing: {path}: policy file not found; point CRAWLUTRON_POLICY_FILE "
        "at an existing policy.toml or unset it"
    )
    assert str(refusal) == expected
    assert refusal.args == (expected,)
    assert refusal.path == str(path)
