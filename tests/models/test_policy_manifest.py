"""The policy manifest models: closed rule vocabulary, bounded decisions, no digest."""

from __future__ import annotations

from enum import StrEnum

from crawlutron.models.policy_manifest import (
    MAX_DECISIONS,
    PolicyDecision,
    PolicyDecisionLog,
    PolicyManifest,
    PolicyRule,
    rule_for_refusal,
)


def test_the_rule_vocabulary_is_a_closed_str_enum():
    assert issubclass(PolicyRule, StrEnum)
    assert {rule.value for rule in PolicyRule} == {
        "admission.stalled",
        "evidence_incomplete",
        "hosts.allowed",
        "hosts.denied",
        "ports.allowed",
        "ports.denied",
        "robots.disallow",
        "scope",
    }


def test_refusal_reasons_map_to_their_rule_and_unmapped_reasons_stay_incomplete():
    assert rule_for_refusal("host_denied") is PolicyRule.HOSTS_DENIED
    assert rule_for_refusal("host_not_allowed") is PolicyRule.HOSTS_ALLOWED
    assert rule_for_refusal("port_denied") is PolicyRule.PORTS_DENIED
    assert rule_for_refusal("port_not_allowed") is PolicyRule.PORTS_ALLOWED
    assert rule_for_refusal("private_network_target") is PolicyRule.EVIDENCE_INCOMPLETE
    assert rule_for_refusal("some_future_reason") is PolicyRule.EVIDENCE_INCOMPLETE
    assert rule_for_refusal(None) is PolicyRule.EVIDENCE_INCOMPLETE


def test_a_denial_without_a_mapped_rule_records_evidence_incomplete():
    log = PolicyDecisionLog()
    log.denial("http://example.com/x", classification="private_network_target")
    manifest = log.manifest()
    assert manifest.decision_count == 1
    assert manifest.decisions == [
        PolicyDecision(
            url="http://example.com/x",
            verdict="denied",
            rule=PolicyRule.EVIDENCE_INCOMPLETE,
            classification="private_network_target",
        )
    ]


def test_cap_plus_one_sets_decisions_truncated_and_keeps_the_total_count():
    log = PolicyDecisionLog()
    for index in range(MAX_DECISIONS):
        log.record(f"http://example.com/{index}", PolicyRule.SCOPE)
    at_cap = log.manifest()
    assert len(at_cap.decisions) == MAX_DECISIONS
    assert at_cap.decisions_truncated is False
    assert at_cap.decision_count == MAX_DECISIONS
    log.record("http://example.com/overflow", PolicyRule.SCOPE)
    capped = log.manifest()
    assert len(capped.decisions) == MAX_DECISIONS
    assert capped.decisions_truncated is True
    assert capped.decision_count == MAX_DECISIONS + 1
    assert all(decision.url != "http://example.com/overflow" for decision in capped.decisions)


def test_merging_manifests_folds_counts_and_sets_truncation_when_the_cap_drops_one():
    first = PolicyDecisionLog()
    first.record("http://example.com/a", PolicyRule.SCOPE)
    second = PolicyDecisionLog()
    for index in range(MAX_DECISIONS):
        second.record(f"http://example.com/{index}", PolicyRule.SCOPE)
    merged = PolicyDecisionLog.from_manifest(first.manifest())
    merged.merge(second.manifest())
    manifest = merged.manifest()
    assert len(manifest.decisions) == MAX_DECISIONS
    assert manifest.decisions_truncated is True
    assert manifest.decision_count == MAX_DECISIONS + 1
    assert manifest.decisions[0].url == "http://example.com/a"


def test_merging_a_truncated_manifest_keeps_the_dropped_decisions_in_the_count():
    source = PolicyDecisionLog()
    for index in range(MAX_DECISIONS + 2):
        source.record(f"http://example.com/{index}", PolicyRule.SCOPE)
    merged = PolicyDecisionLog()
    merged.merge(source.manifest())
    manifest = merged.manifest()
    assert manifest.decision_count == MAX_DECISIONS + 2
    assert manifest.decisions_truncated is True
    assert len(manifest.decisions) == MAX_DECISIONS


def test_the_manifest_carries_no_policy_content_digest():
    assert set(PolicyManifest().model_dump()) == {"decisions", "decisions_truncated", "decision_count"}


def test_a_deduplicating_log_records_a_seeded_decision_once():
    first = PolicyDecision(url="http://example.com/x", verdict="denied", rule=PolicyRule.HOSTS_DENIED)
    seeded = PolicyManifest(decisions=[first], decisions_truncated=False, decision_count=1)
    log = PolicyDecisionLog.from_manifest(seeded, dedupe=True)
    log.record("http://example.com/x", PolicyRule.HOSTS_DENIED)
    log.record("http://example.com/y", PolicyRule.HOSTS_DENIED)
    manifest = log.manifest()
    assert [decision.url for decision in manifest.decisions] == [
        "http://example.com/x",
        "http://example.com/y",
    ]
    assert manifest.decision_count == 2
