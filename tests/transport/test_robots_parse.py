"""The robots.txt line scanner, its user-agent groups, and the three parser doors.

Grouping is RFC 9309 2.2.1 structure, derived from ``user-agent`` lines alone (#2094); every
parser's rows are behavioural and read their records from ``iter_robots_fields`` alone.
"""

from __future__ import annotations

import pytest

from crawlutron.transport.robots import robots_allows
from crawlutron.transport.robots_parse import (
    iter_robots_fields,
    parse_robots_crawl_delay,
    parse_robots_rules,
    parse_robots_sitemaps,
    select_robots_values,
)
from crawlutron.vocabulary.identity import SERVICE_ID
from tests._policy_factories import canonical

TOKEN = SERVICE_ID


class TestTokenizer:
    def test_bom_comment_and_blank_lines_are_skipped(self):
        text = "﻿# comment only\n\nUser-Agent: a # trailing\nDisallow: /x\n"
        assert list(iter_robots_fields(text)) == [("user-agent", "a"), ("disallow", "/x")]

    def test_colon_inside_value_survives(self):
        assert list(iter_robots_fields("Sitemap: https://e.gov/a:8080/x")) == [
            ("sitemap", "https://e.gov/a:8080/x")
        ]

    def test_line_without_colon_is_inert(self):
        assert list(iter_robots_fields("garbage line")) == []


class TestGroupAccumulator:
    def test_a_sitemap_record_never_terminates_a_group(self):
        # RFC 9309 2.2.4 forbids a Sitemaps record terminating a group; both agents merge.
        # Killer mutant: terminate on any record (`agents and records`).
        text = "User-agent: baiduspider\nSitemap: https://x/a\n\nUser-agent: crawlutron\nDisallow: /priv\n"
        assert _groups(text) == [
            (("baiduspider", "crawlutron"), [("sitemap", "https://x/a"), ("disallow", "/priv")])
        ]
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/priv")]
        assert parse_robots_rules(text, token="baiduspider") == [(False, "/priv")]
        assert parse_robots_sitemaps(text) == ["https://x/a"]

    def test_a_sitemap_between_two_agents_keeps_the_star_groups_rule(self):
        # A sitemap is not a rule, so the star agent and the next agent line share the group's rule.
        # Killer mutant: terminate on any record (`agents and records`), which drops `/nogoogle`.
        text = "User-agent: *\nSitemap: https://x/s\nUser-agent: baiduspider\nDisallow: /nogoogle\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/nogoogle")]

    def test_consecutive_agent_lines_are_one_group(self):
        # RFC 9309 2.2.1: additional user-agent lines "do not start a new group".
        # Killer mutant: append a group on every user-agent line.
        text = "User-agent: a\nUser-agent: b\nDisallow: /x\n"
        assert _groups(text) == [(("a", "b"), [("disallow", "/x")])]

    def test_a_record_before_any_group_belongs_to_no_group(self):
        # Measured by the ocr sweep before this row: the record was carried into the next group.
        # Killer mutant: omit `records.clear()` when no group is open yet.
        text = "Disallow: /a\nUser-agent: otherbot\nDisallow: /b\n"
        assert _groups(text) == [(("otherbot",), [("disallow", "/b")])]
        assert parse_robots_rules(text, token="otherbot") == [(False, "/b")]

    def test_a_crawl_delay_is_another_record_and_never_terminates_a_group(self):
        # RFC 9309 defines no crawl-delay, so 2.2.4 covers it: its `Disallow: /` governs both.
        # Killer mutant: terminate on any record (`agents and records`).
        text = "User-agent: crawlutron\nCrawl-delay: 5\nUser-agent: otherbot\nDisallow: /\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/")]
        assert parse_robots_crawl_delay(text, token=TOKEN) == 5.0

    @pytest.mark.parametrize("record", ["Sitemap: https://x/s", "Crawl-delay: 5", "Host: x", "Alow: /x"])
    def test_no_other_record_terminates_a_group(self, record):
        # RFC 9309 2.2.4: only section 2's records affect parsing; every other key is inert.
        # Killer mutant: terminate on any record (`agents and records`).
        text = f"User-agent: a\n{record}\nUser-agent: b\nDisallow: /x\n"
        assert [agents for agents, _records in _groups(text)] == [("a", "b")]
        assert parse_robots_rules(text, token="a") == [(False, "/x")]

    def test_a_rule_still_terminates_the_group(self):
        # The other direction: a group holding a rule closes at the next user-agent line.
        # Killer mutant: never terminate, so the second block's rule reaches the first agent.
        text = "User-agent: a\nDisallow: /x\nUser-agent: b\nDisallow: /y\n"
        assert _groups(text) == [(("a",), [("disallow", "/x")]), (("b",), [("disallow", "/y")])]
        assert parse_robots_rules(text, token="a") == [(False, "/x")]

    def test_an_empty_crawl_delay_never_installs_a_delay(self):
        # Killer mutant: coerce an empty crawl-delay record to 0.0 instead of dropping it.
        text = "User-agent: crawlutron\ncrawl-delay:\n"
        assert _groups(text) == [(("crawlutron",), [("crawl-delay", "")])]
        assert parse_robots_crawl_delay(text, token=TOKEN) is None

    def test_empty_disallow_is_allow_all_and_opens_the_group(self):
        # An empty value keeps the record, and `robots_allows` reads it as an allow-all prefix.
        # Killer mutant: reject an empty value from its own group's rules.
        text = "User-agent: a\nDisallow:\n"
        assert _groups(text) == [(("a",), [("disallow", "")])]
        assert robots_allows(canonical("http://x.example/any"), parse_robots_rules(text, token="a"))


class TestSelection:
    KEYS = ("allow", "disallow")

    def test_most_specific_token_match_beats_wildcard(self):
        # Killer mutant: fall back to the star group even when an agent group matched.
        text = "User-agent: *\nDisallow: /*\n\nUser-agent: crawlutron\nDisallow: /no\n"
        best, star = select_robots_values(_groups(text), TOKEN, keys=self.KEYS)
        assert best == [("disallow", "/no")]
        assert star == [("disallow", "/*")]

    def test_a_short_or_fragment_agent_never_claims_the_token(self):
        # Measured before the fix: `User-agent: a` matched and allowed `/`.
        # Killer mutant: substring matching on the token, in either direction.
        assert parse_robots_rules("User-agent: a\nAllow: /\n", token=TOKEN) == []
        fragment = "User-agent: https://bot.example/crawlutron/9\nDisallow: /x\n"
        assert select_robots_values(_groups(fragment), TOKEN, keys=self.KEYS) == (None, None)

    def test_an_empty_user_agent_never_claims_the_token(self):
        # An empty agent under substring semantics matches every token; under equality it is inert.
        # Killer mutant: `agent in token`, which makes the empty line outrank the star block.
        text = "User-agent:\nDisallow: /\nUser-agent: *\nDisallow: /*\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/*")]

    def test_a_substring_agent_cannot_cancel_the_wildcard_block(self):
        # Measured before the fix: `[(True, '/private')]` and no other rule -- everything allowed.
        # Killer mutant: substring matching, which lets a foreign group outrank the star group.
        text = "User-agent: *\nDisallow: /\nUser-agent: crawl\nAllow: /private\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/")]

    def test_every_matching_group_contributes_its_rules(self):
        # RFC 9309 2.2.1: matching groups' rules MUST be combined.
        # Killer mutant: assign one matched group instead of extending it.
        text = "User-agent: crawlutron\nDisallow: /a\nUser-agent: crawlutron\nDisallow: /b\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/a"), (False, "/b")]

    def test_a_group_naming_both_the_wildcard_and_the_token_governs_the_token(self):
        # Measured by the ocr sweep: the star-only branch dropped this group's rule once another
        # group matched. Killer mutant: an `elif` classifying a mixed group as star only.
        text = "User-agent: crawlutron\nDisallow: /a\nUser-agent: *\nUser-agent: crawlutron\nDisallow: /b\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/a"), (False, "/b")]

    def test_every_wildcard_group_is_combined(self):
        # RFC 9309 2.2.1: wildcard groups are matching groups too, so they combine.
        # Killer mutant: keep only the first wildcard group.
        text = "User-agent: *\nDisallow: /first\n\nUser-agent: *\nDisallow: /second\n"
        _, star = select_robots_values(_groups(text), TOKEN, keys=self.KEYS)
        assert star == [("disallow", "/first"), ("disallow", "/second")]


class TestRulesParser:
    def test_a_single_matching_group_governs_alone(self):
        # QUIET: combining must not invent rules for the one group that matched.
        text = "User-agent: *\nDisallow: /*\n\nUser-agent: crawlutron\nAllow: /pub\nDisallow: /priv\n"
        assert parse_robots_rules(text, token=TOKEN) == [(True, "/pub"), (False, "/priv")]

    def test_a_lone_star_group_governs_when_nothing_matches(self):
        # QUIET: the star fallback still answers a file with no agent group at all.
        assert parse_robots_rules("User-agent: *\nDisallow: /x\n", token=TOKEN) == [(False, "/x")]

    def test_a_foreign_blocks_rules_never_govern_this_token(self):
        # QUIET: a group naming another agent keeps its own rules; ours sees none of them.
        text = "User-agent: baiduspider\nDisallow: /\n"
        assert parse_robots_rules(text, token=TOKEN) == []

    def test_empty_disallow_is_an_answer_not_a_star_fallback(self):
        # ``Disallow:`` (empty) opens the matched group and records the empty path — the linear-time matcher
        # interprets it as allow-all. Crucially it does NOT fall through to the star block's rules.
        text = "User-agent: *\nDisallow: /*\n\nUser-agent: crawlutron\nDisallow:\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "")]

    def test_a_matched_group_without_rules_leaves_star_governing(self):
        # Only rule records answer: a politeness-only match left star governing, never allow-all.
        # Killer mutant: `best if best is not None else star` (an empty match becomes final).
        text = "User-agent: *\nDisallow: /\nUser-agent: crawlutron\nCrawl-delay: 2\n"
        assert parse_robots_rules(text, token=TOKEN) == [(False, "/")]

    def test_allow_and_disallow_pairs_are_directional(self):
        text = "User-agent: crawlutron\nAllow: /pub\nDisallow: /priv\n"
        assert parse_robots_rules(text, token=TOKEN) == [(True, "/pub"), (False, "/priv")]

    def test_two_matching_groups_combine_a_conflicting_pair(self):
        # Killer mutant: keep only the first or only the last matching group instead of merging.
        text = "User-agent: crawlutron\nDisallow: /x\nUser-agent: crawlutron\nAllow: /x/deep\n"
        rules = parse_robots_rules(text, token=TOKEN)
        assert robots_allows(canonical("http://x.example/x/deep"), rules) is True
        assert robots_allows(canonical("http://x.example/x/other"), rules) is False


class TestCrawlDelayParser:
    def test_every_matching_group_contributes_its_delay(self):
        # RFC 9309 2.2.1: matching groups combine, so a later group's valid delay wins the merge.
        # Killer mutant: read only the first matching group's records (it would see `soon` alone).
        text = (
            "User-agent: crawlutron\nCrawl-delay: soon\nDisallow: /a\n"
            "User-agent: crawlutron\nCrawl-delay: 4\nDisallow: /b\n"
        )
        assert parse_robots_crawl_delay(text, token=TOKEN) == 4.0

    def test_last_valid_delay_in_the_group_wins(self):
        text = "User-agent: crawlutron\nCrawl-delay: 1\nCrawl-delay: 7.5\n"
        assert parse_robots_crawl_delay(text, token=TOKEN) == 7.5

    def test_garbage_and_negative_delays_are_dropped(self):
        text = "User-agent: crawlutron\nCrawl-delay: soon\nCrawl-delay: -2\n"
        assert parse_robots_crawl_delay(text, token=TOKEN) is None

    def test_matched_group_without_a_delay_falls_back_to_star(self):
        # Only a rule ends the star block, so each of these two blocks is its own group.
        # Killer mutant: delete the star fallback (`return None`), which yields no delay at all.
        text = "User-agent: *\nCrawl-delay: 3\nDisallow: /*\n\nUser-agent: crawlutron\nDisallow: /x\n"
        assert parse_robots_crawl_delay(text, token=TOKEN) == 3.0

    def test_matched_group_with_only_invalid_delay_falls_back_to_star(self):
        # Killer mutant: delete the star fallback (`return None`), which yields no delay at all.
        text = (
            "User-agent: *\nCrawl-delay: 3\nDisallow: /*\n\n"
            "User-agent: crawlutron\nCrawl-delay: soon\nDisallow: /x\n"
        )
        assert parse_robots_crawl_delay(text, token=TOKEN) == 3.0

    def test_inf_and_overflow_delays_are_dropped(self):
        # 1e999 overflows float to inf; a hostile robots.txt must not be able to install a non-finite
        # politeness floor. The parser rejects non-finite numbers outright (the scheduler clamps finite ones).
        for raw in ("1e999", "inf", "nan"):
            text = f"User-agent: crawlutron\nCrawl-delay: {raw}\n"
            assert parse_robots_crawl_delay(text, token=TOKEN) is None, raw

    def test_huge_finite_delay_is_parsed_verbatim(self):
        # The parser does not clamp: bounding the wait is the scheduler's enforcement job (chokepoint), so a
        # finite value passes through untouched and the scheduler clamps it at the write.
        text = "User-agent: crawlutron\nCrawl-delay: 1e9\n"
        assert parse_robots_crawl_delay(text, token=TOKEN) == 1e9


class TestSitemapParser:
    def test_collects_values_in_order_without_grouping(self):
        text = "Sitemap: https://a/s.xml\nUser-agent: *\nSitemap: https://b/s.xml # c\n\nSitemap:\n"
        assert parse_robots_sitemaps(text) == ["https://a/s.xml", "https://b/s.xml"]


def _groups(text):
    from crawlutron.transport.robots_parse import robots_groups

    return robots_groups(text)


@pytest.mark.parametrize("token", [TOKEN.capitalize(), TOKEN])
def test_agent_matching_is_case_insensitive(token):
    # The file declares the agent in upper case while the query arrives mixed and lower, so all three
    # spellings are one token
    text = f"User-agent: {TOKEN.upper()}\nDisallow: /x\n"
    assert parse_robots_rules(text, token=token) == [(False, "/x")]
