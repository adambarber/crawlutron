"""A hostile robots.txt cannot install an unbounded scan: rules are capped and flagged."""

from __future__ import annotations

import logging

import pytest

from crawlutron.transport.robots import (
    FetchAndDecode,
    RobotsSource,
    load_robots_rules,
    robots_allows,
    robots_cache,
)
from crawlutron.vocabulary.limits import ROBOTS_MAX_PATTERN_CHARS, ROBOTS_MAX_RULES
from safe_url.normalized_url import NormalizedUrl
from tests._fetch_doubles import FetcherDouble
from tests._policy_factories import UNRESTRICTED_HOST_POLICY, canonical

_LOGGER = "crawlutron.transport.robots"


def _policy(*rules: str) -> str:
    """One ``User-agent: *`` group carrying ``rules`` verbatim."""
    return "User-agent: *\n" + "\n".join(rules) + "\n"


def _loader(body: str, calls: list[str]) -> FetchAndDecode:
    """A decode double serving ``body`` and recording each fetch."""

    async def fetch_and_decode(fetcher, url, headers, timeout_seconds) -> tuple[str, int]:
        calls.append(url.raw)
        return body, 200

    return fetch_and_decode


def _fetcher() -> FetcherDouble:
    """The sanctioned fetch double: every call is served by the decode double."""
    return FetcherDouble(lambda *_: (None, None))


class TestTheMatcherNeverConsultsPastTheCap:
    def test_a_rule_past_the_cap_cannot_change_the_answer(self) -> None:
        """Work is bounded at the matching door, not only at retention: a list
        handed in by any caller stops costing time at the cap."""
        target = canonical("http://cap-match.test/blocked")
        rules = [(True, "/")] + [(True, f"/public-{index}") for index in range(ROBOTS_MAX_RULES)]
        assert robots_allows(target, rules) is True
        assert robots_allows(target, [*rules, (False, "/blocked")]) is True

    def test_a_pathological_pattern_is_skipped_not_matched(self) -> None:
        """One rule with an enormous prefix would match, and is skipped instead:
        a single hostile line cannot cost more than the retained set."""
        path = "/" + "a" * 3000
        target = canonical(f"http://cap-match.test{path}")
        huge = "/" + "a" * 2500
        assert len(huge) > ROBOTS_MAX_PATTERN_CHARS
        assert robots_allows(target, [(True, "/"), (False, huge)]) is True


class TestTheLoaderCapsAndFlagsWhatItRetains:
    async def test_an_oversized_policy_is_capped_and_flagged(self, caplog: pytest.LogCaptureFixture) -> None:
        robots_cache.clear()
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        target = canonical("http://cap-load.test/page")
        body = _policy(*[f"Disallow: /private-{index}" for index in range(ROBOTS_MAX_RULES + 5)])
        calls: list[str] = []

        loaded = await load_robots_rules(
            target,
            _fetcher(),
            5.0,
            fetch_and_decode=_loader(body, calls),
            policy=UNRESTRICTED_HOST_POLICY,
        )

        assert loaded.source is RobotsSource.policy
        assert len(loaded.rules) == ROBOTS_MAX_RULES, len(loaded.rules)
        assert loaded.truncated is True
        assert any("robots rules truncated" in record.getMessage() for record in caplog.records)

    async def test_a_normal_policy_is_unchanged_and_not_flagged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        robots_cache.clear()
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        target = canonical("http://cap-normal.test/page")
        body = _policy("Disallow: /private", "Allow: /private/ok")

        loaded = await load_robots_rules(
            target,
            _fetcher(),
            5.0,
            fetch_and_decode=_loader(body, []),
            policy=UNRESTRICTED_HOST_POLICY,
        )

        assert loaded.rules == [(False, "/private"), (True, "/private/ok")]
        assert loaded.truncated is False
        assert not [record for record in caplog.records if record.name == _LOGGER]

    async def test_the_cached_policy_is_served_without_a_second_fetch(self) -> None:
        robots_cache.clear()
        target = canonical("http://cap-cache.test/page")
        calls: list[str] = []
        body = _policy("Disallow: /private")

        first = await load_robots_rules(
            target, _fetcher(), 5.0, fetch_and_decode=_loader(body, calls), policy=UNRESTRICTED_HOST_POLICY
        )
        second = await load_robots_rules(
            target, _fetcher(), 5.0, fetch_and_decode=_loader(body, calls), policy=UNRESTRICTED_HOST_POLICY
        )

        assert first is second
        assert len(calls) == 1, calls


class TestTheFlagDoesNotChangeNormalAdmission:
    def test_a_foreign_policy_still_admits_a_path_it_does_not_rule_on(self) -> None:
        target = NormalizedUrl("http://cap-admit.test/public/page", policy=UNRESTRICTED_HOST_POLICY)
        assert robots_allows(target, [(False, "/private")]) is True
