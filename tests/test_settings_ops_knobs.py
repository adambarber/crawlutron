"""The four formerly-direct env knobs are parsed once, at the settings home."""

from __future__ import annotations

from pathlib import Path

import pytest

from crawlutron.config.settings import CrawlerSettings
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._env_knobs import documented_env_values


def _documented_knobs(root: Path = REPO_ROOT) -> dict[str, str]:
    """Live CRAWLUTRON knobs from .env.example through the shared documented_env_values parser."""
    return documented_env_values((root / ".env.example").read_text(encoding="utf-8"))


def _read(**env: str) -> CrawlerSettings:
    return CrawlerSettings.from_mapping({f"CRAWLUTRON_{k.upper()}": v for k, v in env.items()})


class TestWebhookSizeIsNotAKnob:
    def test_the_webhook_body_cap_is_refused_as_an_unknown_key(self):
        """The cap is engine sizing; accepting the old key would silently no-op it."""
        with pytest.raises(ValueError, match="unknown setting"):
            _read(max_webhook_size="1234")


class TestUserAgentKnob:
    def test_default_is_empty(self):
        assert _read().user_agent == ""

    def test_override_is_stripped_once_at_the_home(self):
        assert _read(user_agent="  crawler-test/1  ").user_agent == "crawler-test/1"


class TestHeadlessKnob:
    def test_default_is_true(self):
        assert _read().headless is True

    def test_false_spellings_are_parsed_at_the_home(self):
        for raw in ("0", "false", "no", "off", "FALSE"):
            assert _read(headless=raw).headless is False

    def test_garbage_value_falls_back_to_true(self):
        assert _read(headless="maybe").headless is True


class TestWarmupUrlsKnob:
    def test_default_is_empty(self):
        assert _read().warmup_urls == ()

    def test_comma_separated_list_is_split_and_stripped(self):
        urls = _read(warmup_urls=" http://a.example/ , , http://b.example/ ").warmup_urls
        assert urls == ("http://a.example/", "http://b.example/")


class TestEgressProxyUrlKnob:
    def test_default_is_empty(self):
        assert _read().egress_proxy_url == ""

    @pytest.mark.parametrize(
        ("raw", "reason"),
        [
            ("ftp://proxy.internal", "unsupported egress proxy scheme"),
            ("http://user:pass@proxy.internal", "must not include userinfo"),
            ("http://proxy.internal?x=1", "must not include query or fragment"),
            ("http://proxy.internal#frag", "must not include query or fragment"),
            ("http://proxy.internal/path", "must not include a path"),
            ("http://", "must include a host"),
            ("http://proxy.internal:0", "invalid egress proxy port"),
        ],
    )
    def test_refuses_unsafe_forms(self, raw: str, reason: str):
        with pytest.raises(ValueError, match=reason):
            _read(egress_proxy_url=raw)

    @pytest.mark.parametrize(
        "raw",
        ["http://proxy.internal:8080", "https://proxy.internal", "http://proxy.internal/"],
    )
    def test_accepts_plain_origin_forms(self, raw: str):
        assert _read(egress_proxy_url=raw).egress_proxy_url == raw


def test_migrated_knobs_keep_their_documented_defaults():
    """The three migrated knobs stay in parity with .env.example through the shared parser."""
    documented = _documented_knobs()
    defaults = _read()
    assert defaults.user_agent == documented["CRAWLUTRON_USER_AGENT"]
    assert defaults.headless is (documented["CRAWLUTRON_HEADLESS"].lower() == "true")
    assert defaults.warmup_urls == ()
    assert documented["CRAWLUTRON_WARMUP_URLS"] == ""


def test_documented_knobs_ignore_malformed_and_unprefixed_lines(tmp_path: Path) -> None:
    """The shared parser skips malformed and unprefixed lines and keeps valid knobs exactly.

    Kills M-settings-manual-parser: a local partition parser keeps unprefixed and malformed keys.
    """
    (tmp_path / ".env.example").write_text(
        "CRAWLUTRON_USER_AGENT= ua \n"
        "MALFORMED\n"
        "OTHER=ignored\n"
        "CRAWLUTRON_BAD-NAME=hyphen\n"
        "CRAWLUTRON_HEADLESS=true\n",
        encoding="utf-8",
    )
    assert _documented_knobs(tmp_path) == {
        "CRAWLUTRON_USER_AGENT": "ua",
        "CRAWLUTRON_HEADLESS": "true",
    }
