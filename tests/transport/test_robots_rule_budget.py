"""A hostile robots.txt cannot install an unbounded scan: rules are capped and flagged."""

from __future__ import annotations

import logging

import pytest

from crawlutron.transport.robots import (
    FetchAndDecode,
    RobotsRules,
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


async def _load_policy(target: NormalizedUrl, body: str) -> RobotsRules:
    """Load ``body`` as the target origin's robots policy through the public door."""
    return await load_robots_rules(
        target,
        _fetcher(),
        5.0,
        fetch_and_decode=_loader(body, []),
        policy=UNRESTRICTED_HOST_POLICY,
    )


def _assert_fail_closed_flagged(
    loaded: RobotsRules, target: NormalizedUrl, caplog: pytest.LogCaptureFixture
) -> None:
    """A dropped Disallow denies every path, flags truncation, and logs the cap."""
    assert loaded.rules == [(False, "/")]
    assert loaded.truncated is True
    assert robots_allows(target, loaded.rules) is False
    assert any("robots rules truncated" in record.getMessage() for record in caplog.records)


def _full_cap_allow_rules() -> tuple[NormalizedUrl, list[tuple[bool, str]]]:
    """An allowed target plus exactly the Allow rules the cap retains."""
    target = canonical("http://cap-match.test/blocked")
    rules = [(True, "/")] + [(True, f"/public-{index}") for index in range(ROBOTS_MAX_RULES - 1)]
    return target, rules


def _rules_with_last(first: tuple[bool, str], last: tuple[bool, str]) -> list[tuple[bool, str]]:
    """``first`` at index 0, filler Allows, and ``last`` at the final retained index."""
    filler = [(True, f"/public-{index}") for index in range(ROBOTS_MAX_RULES - 2)]
    return [first, *filler, last]


def _full_cap_deny_rules() -> tuple[NormalizedUrl, list[tuple[bool, str]]]:
    """A denied target plus exactly the Allow rules the cap retains."""
    target = canonical("http://cap-match.test/blocked")
    return target, _rules_with_last((False, "/blocked"), (True, f"/public-{ROBOTS_MAX_RULES - 2}"))


class TestTheMatcherFailsClosedAtAndPastTheCap:
    """The matcher bounds retained rules and fails closed for dropped Disallows."""

    def test_a_short_allow_at_the_last_retained_index_honors_its_target(self) -> None:
        """Kills retained_cap_minus_one: index 999's Allow still overrides a denial."""
        target = canonical("http://cap-match.test/blocked")
        rules = _rules_with_last((False, "/blocked"), (True, "/blocked"))
        assert len(rules) == ROBOTS_MAX_RULES
        assert rules[ROBOTS_MAX_RULES - 1] == (True, "/blocked")
        assert robots_allows(target, rules) is True

    def test_an_exact_length_allow_at_the_last_retained_index_honors_its_target(self) -> None:
        """Kills retained_cap_minus_one: index 999's exact-length Allow overrides a denial."""
        exact = "/" + "a" * (ROBOTS_MAX_PATTERN_CHARS - 1)
        target = canonical(f"http://cap-match.test{exact}")
        rules = _rules_with_last((False, "/"), (True, exact))
        assert rules[ROBOTS_MAX_RULES - 1] == (True, exact)
        assert robots_allows(target, rules) is True

    def test_an_overlong_allow_at_the_last_retained_index_is_ignored(self) -> None:
        """Quiet row: index 999's over-long Allow stays ignored and the short denial holds."""
        target = canonical("http://cap-match.test/blocked")
        huge_allow = "/" + "a" * 2500
        rules = _rules_with_last((False, "/"), (True, huge_allow))
        assert len(rules) == ROBOTS_MAX_RULES
        assert rules[ROBOTS_MAX_RULES - 1] == (True, huge_allow)
        assert robots_allows(target, rules) is False

    def test_a_short_disallow_at_the_last_retained_index_denies_its_target(self) -> None:
        """Kills retained_cap_minus_one: the Disallow at index 999 still matches its path."""
        target = canonical("http://cap-match.test/blocked")
        rules = _rules_with_last((True, "/"), (False, "/blocked"))
        assert rules[ROBOTS_MAX_RULES - 1] == (False, "/blocked")
        assert robots_allows(target, rules) is False
        assert robots_allows(canonical("http://cap-match.test/other"), rules) is True

    def test_an_exact_length_disallow_at_the_last_retained_index_denies_its_target(self) -> None:
        """Kills retained_cap_minus_one: index 999's exact-length Disallow still matches."""
        exact = "/" + "a" * (ROBOTS_MAX_PATTERN_CHARS - 1)
        target = canonical(f"http://cap-match.test{exact}")
        rules = _rules_with_last((True, "/"), (False, exact))
        assert rules[ROBOTS_MAX_RULES - 1] == (False, exact)
        assert robots_allows(target, rules) is False
        assert robots_allows(canonical("http://cap-match.test/other"), rules) is True

    def test_an_overlong_disallow_at_the_last_retained_index_denies_every_path(self) -> None:
        """Kills retained_cap_minus_one: index 999's over-long Disallow fails closed everywhere."""
        huge = "/" + "a" * 2500
        rules = _rules_with_last((True, "/"), (False, huge))
        assert rules[ROBOTS_MAX_RULES - 1] == (False, huge)
        assert robots_allows(canonical("http://cap-match.test/blocked"), rules) is False
        assert robots_allows(canonical("http://cap-match.test/other"), rules) is False

    def test_a_disallow_at_the_cap_boundary_fails_closed_for_every_path(self) -> None:
        """Kills a cap+1 mutant that admits the Disallow at index ROBOTS_MAX_RULES
        into retained matching instead of denying every path."""
        target, rules = _full_cap_allow_rules()
        assert len(rules) == ROBOTS_MAX_RULES
        assert robots_allows(target, rules) is True
        at_cap = [*rules, (False, "/blocked")]
        assert at_cap[ROBOTS_MAX_RULES] == (False, "/blocked")
        assert robots_allows(target, at_cap) is False
        assert robots_allows(canonical("http://cap-match.test/other"), at_cap) is False

    def test_an_exact_length_disallow_at_the_cap_boundary_fails_closed_for_every_path(self) -> None:
        """Kills a cap+1 mutant that scopes a past-cap exact-length Disallow to its match."""
        target, rules = _full_cap_allow_rules()
        exact = "/" + "a" * (ROBOTS_MAX_PATTERN_CHARS - 1)
        at_cap = [*rules, (False, exact)]
        assert at_cap[ROBOTS_MAX_RULES] == (False, exact)
        assert robots_allows(target, at_cap) is False
        assert robots_allows(canonical("http://cap-match.test/other"), at_cap) is False

    def test_an_overlong_disallow_at_the_cap_boundary_fails_closed_for_every_path(self) -> None:
        """Kills a cap+1 mutant that skips the over-long Disallow at the boundary."""
        target, rules = _full_cap_allow_rules()
        huge = "/" + "a" * 2500
        assert len(huge) > ROBOTS_MAX_PATTERN_CHARS
        at_cap = [*rules, (False, huge)]
        assert at_cap[ROBOTS_MAX_RULES] == (False, huge)
        assert robots_allows(target, at_cap) is False
        assert robots_allows(canonical("http://cap-match.test/other"), at_cap) is False

    def test_a_past_cap_allow_does_not_flip_a_denial(self) -> None:
        """Kills retained_cap_plus_one: a past-cap Allow matching a denied target stays ignored."""
        target, rules = _full_cap_deny_rules()
        assert len(rules) == ROBOTS_MAX_RULES
        assert robots_allows(target, rules) is False
        beyond_cap = [*rules, (True, "/blocked")]
        assert beyond_cap[ROBOTS_MAX_RULES] == (True, "/blocked")
        assert robots_allows(target, beyond_cap) is False

    def test_a_disallow_past_the_cap_fails_closed_for_every_path(self) -> None:
        """Kills the mutant that ignores rules past the cap: a past-cap Disallow denies all."""
        target, rules = _full_cap_allow_rules()
        beyond_cap = [*rules, (True, "/extra"), (False, "/blocked")]
        assert robots_allows(target, beyond_cap) is False
        assert robots_allows(canonical("http://cap-match.test/other"), beyond_cap) is False

    def test_a_beyond_cap_empty_disallow_is_ignored(self) -> None:
        """Kills the mutant that treats a beyond-cap empty Disallow as a denial."""
        target, rules = _full_cap_allow_rules()
        assert robots_allows(target, [*rules, (False, "")]) is True

    def test_an_overlong_disallow_denies_instead_of_matching(self) -> None:
        """Kills the mutant that skips an overlong rule at the matching door."""
        path = "/" + "a" * 3000
        target = canonical(f"http://cap-match.test{path}")
        huge = "/" + "a" * 2500
        assert len(huge) > ROBOTS_MAX_PATTERN_CHARS
        assert robots_allows(target, [(True, "/"), (False, huge)]) is False
        assert robots_allows(canonical("http://cap-match.test/other"), [(True, "/"), (False, huge)]) is False

    def test_an_overlong_allow_is_ignored_and_short_rules_still_decide(self) -> None:
        """Kills the mutant that fails closed for overlong Allow rules; the huge
        Allow is dropped while short Allow/Disallow precedence is unchanged."""
        huge_allow = "/" + "a" * 2500
        rules = [(False, "/private"), (True, huge_allow)]
        assert robots_allows(canonical("http://cap-match.test/private"), rules) is False
        assert robots_allows(canonical("http://cap-match.test/public"), rules) is True


class TestTheLoaderCapsAndFlagsWhatItRetains:
    async def test_an_oversized_policy_is_capped_and_flagged(self, caplog: pytest.LogCaptureFixture) -> None:
        robots_cache.clear()
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        target = canonical("http://cap-load.test/page")
        body = _policy(*[f"Disallow: /private-{index}" for index in range(ROBOTS_MAX_RULES + 5)])

        loaded = await _load_policy(target, body)

        assert loaded.source is RobotsSource.policy
        _assert_fail_closed_flagged(loaded, target, caplog)

    async def test_an_overlong_disallow_fails_closed_and_is_flagged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Kills the mutant that drops an overlong Disallow instead of denying the
        whole governing set; every path is refused."""
        robots_cache.clear()
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        long_path = "/" + "a" * 2100
        target = canonical(f"http://cap-long.test{long_path}")
        body = _policy(f"Disallow: {long_path}", "Allow: /")

        loaded = await _load_policy(target, body)

        _assert_fail_closed_flagged(loaded, target, caplog)
        assert robots_allows(canonical("http://cap-long.test/other"), loaded.rules) is False

    async def test_an_overlong_allow_keeps_short_rules_and_flags_truncation(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Kills the mutant that fails closed when only an overlong Allow is dropped."""
        robots_cache.clear()
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        target = canonical("http://cap-allow.test/public")
        body = _policy("Disallow: /private", "Allow: /" + "a" * 2100)

        loaded = await _load_policy(target, body)

        assert loaded.rules == [(False, "/private")]
        assert loaded.truncated is True
        assert robots_allows(target, loaded.rules) is True
        assert robots_allows(canonical("http://cap-allow.test/private/page"), loaded.rules) is False
        assert any("robots rules truncated" in record.getMessage() for record in caplog.records)

    async def test_a_tail_of_allows_and_an_empty_disallow_still_permits(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Kills mutants that deny for beyond-cap Allow rules or an empty Disallow."""
        robots_cache.clear()
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        target = canonical("http://cap-tail.test/public")
        expected = [(True, "/")] + [(True, f"/public-{index}") for index in range(ROBOTS_MAX_RULES - 1)]
        body = _policy(*[f"Allow: {pattern}" for _, pattern in expected], "Allow: /extra", "Disallow:")

        loaded = await _load_policy(target, body)

        assert loaded.rules == expected
        assert loaded.truncated is True
        assert robots_allows(target, loaded.rules) is True
        assert any("robots rules truncated" in record.getMessage() for record in caplog.records)

    async def test_exact_pattern_length_and_rule_cap_are_retained_without_truncation(
        self,
    ) -> None:
        """Kills off-by-one mutants at ROBOTS_MAX_PATTERN_CHARS and ROBOTS_MAX_RULES."""
        robots_cache.clear()
        pattern = "/" + "a" * (ROBOTS_MAX_PATTERN_CHARS - 1)
        target = canonical(f"http://cap-edge.test{pattern}")
        body = _policy(
            f"Disallow: {pattern}",
            *[f"Allow: /public-{index}" for index in range(ROBOTS_MAX_RULES - 1)],
        )

        loaded = await _load_policy(target, body)

        assert len(loaded.rules) == ROBOTS_MAX_RULES
        assert loaded.rules[0] == (False, pattern)
        assert loaded.truncated is False
        assert robots_allows(target, loaded.rules) is False
        assert robots_allows(canonical("http://cap-edge.test/other"), loaded.rules) is True

    async def test_a_normal_policy_is_unchanged_and_not_flagged(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        robots_cache.clear()
        caplog.set_level(logging.WARNING, logger=_LOGGER)
        target = canonical("http://cap-normal.test/page")
        body = _policy("Disallow: /private", "Allow: /private/ok")

        loaded = await _load_policy(target, body)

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
