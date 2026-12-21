"""Typed container targets and the scratch-mount roster contract (#2467)."""

from __future__ import annotations

import pytest

from tests.ci._compose_volume_docs import (
    ALIAS_TARGETS,
)
from tests.ci._compose_volume_docs import (
    CACHE_SOURCE as _CACHE,
)
from tests.ci._compose_volume_docs import (
    LOGS_SOURCE as _LOGS,
)
from tests.ci._compose_volume_docs import (
    compose_document as _doc,
)
from tests.ci._compose_volume_docs import (
    one_document as _one,
)
from tests.ci._egress_mounts import (
    ContainerTarget,
    parse_compose_volume,
    scratch_mount_targets,
)

_AT = "docker-compose.yml: service 'app' volumes[0]: "


def _volume(source: str, target: str, long_syntax: bool) -> object:
    if long_syntax:
        return {"type": "bind", "source": source, "target": target}
    return f"{source}:{target}"


@pytest.mark.parametrize(("spelling", "canonical", "source", "literal"), ALIAS_TARGETS)
def test_short_and_long_targets_keep_canonical_and_raw_for_alias_spellings(
    spelling: str, canonical: str, source: str, literal: str
) -> None:
    """Kills double-slash-not-collapsed and raw-lost mutants: both syntaxes normalize while raw survives."""
    short = parse_compose_volume(f"{source}:{spelling}")
    long = parse_compose_volume({"type": "bind", "source": source, "target": spelling})
    for binding in (short, long):
        assert type(binding.target) is ContainerTarget
        assert binding.target.canonical == canonical
        assert binding.target.raw == spelling
        assert binding.target == ContainerTarget.parse(canonical)
        assert binding.source == source


def test_roster_accepts_compliant_alias_interpolation_and_contributes_canonical_targets() -> None:
    """Kills alias-target-raw-lookup mutant: alias interpolation binds canonical targets in both syntaxes."""
    documents = {
        "docker-compose.yml": _doc(f"{_LOGS}:/app/logs/", f"{_CACHE}://app/cache"),
        "docker-compose.test.yml": _doc(
            {"type": "bind", "source": _LOGS, "target": "/app/./logs"},
            {"type": "bind", "source": _CACHE, "target": "/app/cache/."},
        ),
    }
    found = scratch_mount_targets(documents)
    assert type(found) is frozenset
    assert found == frozenset({ContainerTarget.parse("/app/logs"), ContainerTarget.parse("/app/cache")})
    assert {target.canonical for target in found} == {"/app/logs", "/app/cache"}


@pytest.mark.parametrize(("spelling", "canonical", "source", "literal"), ALIAS_TARGETS)
@pytest.mark.parametrize("long_syntax", [False, True], ids=["short", "long"])
def test_base_compliant_with_override_alias_literal_refuses_with_exact_bind_message(
    spelling: str, canonical: str, source: str, literal: str, long_syntax: bool
) -> None:
    """Kills override-ignored and raw-hidden mutants: base compliant plus override literal source refuses."""
    base = _doc(f"{_LOGS}:/app/logs", f"{_CACHE}:/app/cache")
    assert ContainerTarget.parse(spelling).canonical == canonical
    documents = {
        "docker-compose.yml": base,
        "docker-compose.test.yml": _doc(_volume(literal, spelling, long_syntax)),
    }
    with pytest.raises(AssertionError) as caught:
        scratch_mount_targets(documents)
    assert str(caught.value) == (
        f"docker-compose.test.yml: service 'app' volumes[0]: {spelling} binds {literal!r}, not {source!r}"
    )


@pytest.mark.parametrize("override_first", [False, True], ids=["base-then-override", "override-then-base"])
def test_override_refusal_holds_in_both_document_orders(override_first: bool) -> None:
    """Kills override-document-skipped mutant: compliant base and alias override refuse in either order."""
    base = ("docker-compose.yml", _doc(f"{_LOGS}:/app/logs", f"{_CACHE}:/app/cache"))
    override = ("docker-compose.test.yml", _doc("./logs:/app/logs/"))
    pairs = [base, override]
    if override_first:
        pairs.reverse()
    documents = dict(pairs)
    with pytest.raises(AssertionError) as caught:
        scratch_mount_targets(documents)
    assert str(caught.value) == (
        "docker-compose.test.yml: service 'app' volumes[0]: /app/logs/ binds './logs', "
        "not '${COMPOSE_LOGS_DIR:-./logs}'"
    )


def test_long_non_bind_alias_target_refusal_names_canonical_target() -> None:
    """Kills long-type-check-dropped and raw-in-roster-message mutants: canonical target names mount."""
    with pytest.raises(AssertionError) as caught:
        scratch_mount_targets(_one({"type": "volume", "source": _LOGS, "target": "/app/logs/"}))
    assert str(caught.value) == _AT + "/app/logs long syntax must be type bind, got volume"


def test_wrong_interpolation_source_alias_target_reports_raw_and_actual_source() -> None:
    """Kills source-equality-weakened and raw-hidden mutants: refusal names raw target and wrong source."""
    with pytest.raises(AssertionError) as caught:
        scratch_mount_targets(_one("${COMPOSE_LOGS_DIR:-./wrong}:/app/logs/"))
    assert str(caught.value) == (
        _AT + "/app/logs/ binds '${COMPOSE_LOGS_DIR:-./wrong}', not '${COMPOSE_LOGS_DIR:-./logs}'"
    )


def test_missing_roster_names_canonical_target_when_alias_supplies_other_mount() -> None:
    """Kills found-set-raw and canonical-missing mutants: alias contributes canonical cache, logs missing."""
    with pytest.raises(AssertionError) as caught:
        scratch_mount_targets(_one(f"{_CACHE}:/app/cache/"))
    assert str(caught.value) == "compose files missing scratch bind mounts for /app/logs"
