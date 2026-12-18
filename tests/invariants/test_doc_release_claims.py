"""Live release, coverage and module-graph claims defer to the generators that own them."""

from __future__ import annotations

import json
import re
from functools import lru_cache

import pytest

from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from scripts import module_graph
from scripts.release._common import roster as _release_matrix
from scripts.release.verify_published import (
    EXIT_PENDING,
    LEG_WAIT_MINUTES,
    NEVER_DISPATCHED,
    PENDING_REASONS,
    VERDICTS,
)
from scripts.walk_primitives import read_file_text
from tests.invariants._doc_source_scans import read_doc
from utils.paths import REPO_ROOT

_SMOKE_VERSION = re.compile(r"version\(['\"]crawlutron['\"]\)")
#: The runbook states the wait as prose, so the gate tolerates a wrap and the number's neighbours.
_LEG_WAIT = re.compile(rf"\b{LEG_WAIT_MINUTES}\s+minutes?\b")
_ROSTER_ANCHOR = "every project the release matrix publishes:"
_BACKTICK_NAME = re.compile(r"`([a-z0-9][a-z0-9-]*)`")
#: The verdict table's own opening sentence; the table runs from there to the next heading.
_TABLE_ANCHOR = "Every verdict it can print, and the repair each one asks for:"
#: The runbook's bullet shape: any list marker, a backticked word, an optional ``(exit N)``, colon.
_LIST_MARKER = r"[-*+]|\d+[.)]"
_LIST_ITEM = re.compile(rf"^(?P<indent>[ \t]*)(?:{_LIST_MARKER})[ \t]+")
_BULLET = re.compile(
    rf"^(?P<indent>[ \t]*)(?:{_LIST_MARKER})[ \t]+`(?P<word>[^`]+)`"
    r"[ \t]*(?:\([ \t]*exit[ \t]+(?P<code>\d+)[ \t]*\))?[ \t]*:",
    re.M,
)


def _enforced_overall_floor() -> float:
    """The one declared overall floor: the JSON artifact the CI coverage job reads."""
    floors = json.loads(read_doc("coverage-floors.json"))
    return float(floors["overall_floor"])


def _coverage_offenders(text: str, document: str) -> list[str]:
    floor = _enforced_overall_floor()
    if "[![codecov]" not in read_doc("README.md"):
        return []
    offenders: list[str] = []
    if re.search(r"no coverage badge", text, re.I):
        offenders.append(f"{document}: denies the live codecov badge")
    if f"{floor}%" not in text:
        offenders.append(f"{document}: does not state the enforced {floor}% floor")
    if "coverage-floors.json" not in text:
        offenders.append(f"{document}: does not name coverage-floors.json")
    return offenders


def _release_offenders(text: str) -> list[str]:
    probe = _SMOKE_VERSION.search(read_doc("scripts/release/image_smoke.py"))
    assert probe, "release smoke probe changed; re-derive this gate"
    offenders: list[str] = []
    if probe.group(0) not in text:
        offenders.append("docs/RELEASE.md: does not name the live smoke version probe")
    for number, raw in enumerate(text.splitlines(), start=1):
        if re.search(r"crawlutron\.__version__[^|\n]{0,80}equals", raw, re.I):
            offenders.append(f"docs/RELEASE.md:{number}: claims __version__ is the root-version probe")
    return offenders


@lru_cache(maxsize=1)
def _expected_module_graph() -> str:
    """The live document, read from the one generator that owns it."""
    return module_graph.render()


def _graph_offenders(text: str) -> list[str]:
    expected = _expected_module_graph()
    if text != expected:
        generated, documented = set(expected.splitlines()), set(text.splitlines())
        return [
            "docs/module-graph.md: generated graph differs from the live import graph; "
            f"generated-only {sorted(generated - documented)[:12]}; "
            f"doc-only {sorted(documented - generated)[:12]}"
        ]
    return []


def _extraction_list_offenders(text: str) -> list[str]:
    match = re.search(r"supported_extractions`?\s*=\s*`\[([^\]]+)\]`", text)
    expected = [method.value for method in CrawlExtractionMethod]
    if match is None:
        return ["manual plan: supported_extractions assertion is missing"]
    listed = [item.strip() for item in match.group(1).split(",")]
    if listed != expected:
        return [f"manual plan: supported_extractions {listed} != live {expected}"]
    return []


def test_coverage_claims_match_the_enforced_floor():
    failures = [
        hit
        for relative in ("README.md", "docs/architecture-governance.md")
        for hit in _coverage_offenders(read_doc(relative), relative)
    ]
    assert not failures, "; ".join(failures)


def test_coverage_gate_bites_a_stale_no_badge_refusal():
    planted = "No coverage badge or coverage ratchet is claimed. No threshold, no fail-under."
    offenders = _coverage_offenders(planted, "docs/architecture-governance.md")
    assert any("denies the live codecov badge" in hit for hit in offenders), offenders


def test_release_smoke_names_the_live_version_probe():
    assert not (failures := _release_offenders(read_doc("docs/RELEASE.md"))), "; ".join(failures)


def test_release_smoke_gate_bites_a_false_version_claim():
    planted = "asserting the baked `crawlutron.__version__` equals the root version"
    assert any("claims __version__ is the root-version probe" in hit for hit in _release_offenders(planted))


def _verdict_table(text: str) -> str:
    """The runbook's verdict table, from its own opening sentence to the next heading."""
    if _TABLE_ANCHOR not in text:
        return ""
    return text.split(_TABLE_ANCHOR, 1)[1].split("\n## ", 1)[0]


def _reason_region(table: str) -> str:
    """The exit-4 verdict section: its bullet plus the indented reason list under it."""
    pending_word = dict(VERDICTS)[EXIT_PENDING]
    lines = table.splitlines()
    start = next(
        (
            i
            for i, line in enumerate(lines)
            if (hit := _BULLET.match(line)) is not None
            and not hit.group("indent")
            and hit.group("word") == pending_word
            and hit.group("code") == str(EXIT_PENDING)
        ),
        None,
    )
    if start is None:
        return ""
    region = [lines[start]]
    for line in lines[start + 1 :]:
        marker = _LIST_ITEM.match(line)
        if marker is not None and not marker.group("indent"):
            break
        region.append(line)
    return "\n".join(region)


def _bullets(table: str) -> list[tuple[str, str, str | None]]:
    """Every list-shaped table line normalized to its indent, backticked word and optional code."""
    return [(hit.group("indent"), hit.group("word"), hit.group("code")) for hit in _BULLET.finditer(table)]


def _verifier_offenders(text: str) -> list[str]:
    """Both tables in both directions: every (code, word) and every pending reason is documented,
    and every bullet the table carries is one the classifier can actually emit."""
    table = _verdict_table(text)
    bullets = _bullets(table)
    documented_verdicts = {
        (int(code), word) for indent, word, code in bullets if not indent and code is not None
    }
    offenders = [
        f"docs/RELEASE.md: does not document verdict `{marker}` (exit {code})"
        for code, marker in VERDICTS
        if (code, marker) not in documented_verdicts
    ]
    reasons = _reason_region(table)
    documented_reasons = {word for indent, word, code in _bullets(reasons) if indent and code is None}
    offenders.extend(
        f"docs/RELEASE.md: does not document pending reason `{word}`"
        for word in PENDING_REASONS
        if word not in documented_reasons
    )
    for indent, word, code in bullets:
        if code is None:
            if not indent or word not in PENDING_REASONS:
                offenders.append(f"docs/RELEASE.md: names `{word}`, which the verifier can never print")
        elif indent:
            offenders.append(f"docs/RELEASE.md: names `{word}` (exit {code}) as a reason, not a verdict")
        elif (int(code), word) not in VERDICTS:
            offenders.append(f"docs/RELEASE.md: names `{word}` (exit {code}), which no verdict row has")
    if not _LEG_WAIT.search(text):
        offenders.append(f"docs/RELEASE.md: does not state the {LEG_WAIT_MINUTES}-minute leg wait")
    if ".github/workflows/release-verify.yml" not in text:
        offenders.append("docs/RELEASE.md: does not name the release-verify workflow")
    return offenders


def test_the_release_runbook_documents_every_verifier_verdict():
    """A release engineer must find "release-verify is red with exit 7" answered in the runbook."""
    assert not (failures := _verifier_offenders(read_doc("docs/RELEASE.md"))), "; ".join(failures)


def test_the_verifier_verdict_gate_bites_an_undocumented_verdict():
    """Every marker and its code must be named; a silently dropped verdict is what this prevents."""
    document = read_doc("docs/RELEASE.md")
    planted = document.replace("`stalled` (exit 7)", "`stalled`", 1)
    assert planted != document, "the planted omission never landed, so the bite is vacuous"
    assert any("does not document verdict `stalled` (exit 7)" in hit for hit in _verifier_offenders(planted))


def test_the_verifier_verdict_gate_bites_a_stale_wait_length():
    """The stated wait is the one the code implements: a stale number is what this prevents.

    Every statement of the wait is replaced, because the runbook names it twice and one stale
    survivor would leave the planted document true.
    """
    document = read_doc("docs/RELEASE.md")
    planted = re.sub(rf"\b{LEG_WAIT_MINUTES}\s+minutes", "45 minutes", document)
    assert planted != document, "the planted wait never landed, so the bite is vacuous"
    assert f"{LEG_WAIT_MINUTES} minutes" not in planted
    assert any(
        f"does not state the {LEG_WAIT_MINUTES}-minute leg wait" in hit
        for hit in _verifier_offenders(planted)
    )


def _table_with_row(row: str) -> str:
    """The live runbook with one extra bullet planted at the end of its verdict table."""
    document = read_doc("docs/RELEASE.md")
    table = _verdict_table(document)
    assert table, "the runbook's verdict table has no anchor, so a plant could not land"
    return document.replace(table, f"{table}{row}", 1)


def test_the_runbook_gate_bites_a_deleted_pending_reason() -> None:
    """A reason the classifier emits and the runbook stops naming is how a world goes undocumented."""
    document = read_doc("docs/RELEASE.md")
    planted = re.sub(r"^  - `unreadable-jobs`:.*\n", "", document, count=1, flags=re.M)
    assert planted != document, "the planted omission never landed, so the bite is vacuous"
    assert any(
        "does not document pending reason `unreadable-jobs`" in hit for hit in _verifier_offenders(planted)
    )


def test_the_runbook_gate_bites_a_reason_documented_only_as_a_verdict() -> None:
    """A reason is documented as a reason only in its indented, code-free form."""
    document = read_doc("docs/RELEASE.md")
    planted = document.replace("  - `unreadable-jobs`:", "  - `unreadable-jobs` (exit 7):", 1)
    assert planted != document, "the planted reason-as-verdict never landed, so the bite is vacuous"
    assert any(
        "does not document pending reason `unreadable-jobs`" in hit for hit in _verifier_offenders(planted)
    )


def test_the_runbook_gate_bites_an_indented_reason_outside_the_pending_list() -> None:
    """A reason bullet parked under another verdict does not document the exit-4 list."""
    document = read_doc("docs/RELEASE.md")
    dropped = next(
        (line for line in document.splitlines() if line.startswith("  - `unreadable-jobs`:")),
        None,
    )
    assert dropped is not None, "the reason bullet to move never landed"
    heading = "\n## Packaging is checked on every commit"
    assert heading in document, "the verdict table's closing heading never landed"
    planted = document.replace(dropped + "\n", "", 1).replace(heading, "\n" + dropped + heading, 1)
    assert any(
        "does not document pending reason `unreadable-jobs`" in hit for hit in _verifier_offenders(planted)
    )


def test_the_runbook_gate_bites_an_invented_pending_reason() -> None:
    """The doc must not name a world the classifier cannot reach: throttled is nobody's exit 4."""
    planted = _table_with_row("  - `throttled`: the index said slow down; wait for it.\n")
    assert any(
        "names `throttled`, which the verifier can never print" in hit for hit in _verifier_offenders(planted)
    )


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        (
            "  * `throttled`: invented pending reason\n",
            "names `throttled`, which the verifier can never print",
        ),
        (
            "  - `throttled` : invented pending reason\n",
            "names `throttled`, which the verifier can never print",
        ),
        (
            "  -  `throttled`: invented pending reason\n",
            "names `throttled`, which the verifier can never print",
        ),
        (
            "  1. `throttled`: invented pending reason\n",
            "names `throttled`, which the verifier can never print",
        ),
        (
            "  + `throttled`: invented pending reason\n",
            "names `throttled`, which the verifier can never print",
        ),
        (
            "  2) `throttled`: invented pending reason\n",
            "names `throttled`, which the verifier can never print",
        ),
        (
            "  - `throttled` (exit 9) : invented pending reason\n",
            "names `throttled` (exit 9) as a reason, not a verdict",
        ),
    ],
    ids=[
        "asterisk-bullet",
        "spaced-colon",
        "two-spaces-after-marker",
        "ordered-dot",
        "plus-bullet",
        "ordered-paren",
        "spaced-exit-colon",
    ],
)
def test_the_runbook_gate_bites_normalized_list_shapes(row: str, expected: str) -> None:
    """Every Markdown list spelling is classified, so punctuation cannot hide an invented word."""
    planted = _table_with_row(row)
    assert any(expected in hit for hit in _verifier_offenders(planted))


@pytest.mark.parametrize(
    ("canonical", "normalized"),
    [
        ("  - `running`:", "  * `running` :"),
        ("  - `approval`:", "  2) `approval`:"),
    ],
    ids=["asterisk-spaced-colon", "ordered-paren"],
)
def test_the_runbook_gate_accepts_a_normalized_reason_bullet(canonical: str, normalized: str) -> None:
    """The forward reason check sees the same normalized shape the backward check classifies."""
    document = read_doc("docs/RELEASE.md")
    planted = document.replace(canonical, normalized, 1)
    assert planted != document, "the normalized plant never landed, so the bite is vacuous"
    assert not (failures := _verifier_offenders(planted)), "; ".join(failures)


def test_the_runbook_gate_bites_an_invented_verdict_row() -> None:
    """The measured bypass: ``- `throttled` (exit 9): …`` passed the old one-way gate with zero offenders."""
    planted = _table_with_row("- `throttled` (exit 9): the index slowed the probe; wait and retry.\n")
    assert any(
        "names `throttled` (exit 9), which no verdict row has" in hit for hit in _verifier_offenders(planted)
    )


def test_the_runbook_names_the_never_dispatched_world_under_exit_three() -> None:
    """The exit-3 sentence an operator reads for a tag with no release.yml run at all."""
    table = _verdict_table(read_doc("docs/RELEASE.md"))
    exit_three = next(row for row in table.splitlines() if row.startswith("- `missing-from-index` (exit 3)"))

    assert NEVER_DISPATCHED in exit_three


def _matrix_names() -> tuple[str, ...]:
    """The matrix the workflows publish: each entry's manifest-declared name."""
    return tuple(entry["name"] for entry in _release_matrix())


def _declared_names() -> tuple[str, ...]:
    """The names release-please declares, one per package it versions."""
    packages = json.loads(read_doc("release-please-config.json"))["packages"]
    return tuple(entry["package-name"] for entry in packages.values())


def _documented_roster(text: str) -> tuple[str, ...]:
    """The projects the runbook's trusted-publisher step names, from the one clause declaring them."""
    matched = [block for block in text.split("\n\n") if _ROSTER_ANCHOR in " ".join(block.split())]
    assert matched, "docs/RELEASE.md: the trusted-publisher step declares no project roster"
    clause = " ".join(matched[0].split()).split(_ROSTER_ANCHOR, 1)[1]
    return tuple(_BACKTICK_NAME.findall(clause.split(".", 1)[0]))


def _roster_offenders(text: str) -> list[str]:
    """Both drift directions: a matrix project the doc omits, and a project it invents."""
    matrix = sorted(_matrix_names())
    documented = sorted(_documented_roster(text))
    offenders = [
        f"docs/RELEASE.md: trusted-publisher step omits release-matrix project {name!r}"
        for name in sorted(set(matrix) - set(documented))
    ]
    offenders.extend(
        f"docs/RELEASE.md: trusted-publisher step names {name!r}, which the release matrix does not publish"
        for name in sorted(set(documented) - set(matrix))
    )
    if not offenders and documented != matrix:
        offenders.append(f"docs/RELEASE.md: trusted-publisher step repeats a project: {documented}")
    return offenders


def test_release_trusted_publisher_step_names_the_live_release_matrix():
    """One trusted publisher per project must cover the roster the matrix publishes, not a hand list."""
    declared = sorted(_declared_names())
    matrix = sorted(_matrix_names())
    assert declared == matrix, (
        f"release-please-config and the release matrix disagree: config-only "
        f"{sorted(set(declared) - set(matrix))}, matrix-only {sorted(set(matrix) - set(declared))}"
    )
    assert not (failures := _roster_offenders(read_doc("docs/RELEASE.md"))), "; ".join(failures)


def test_release_trusted_publisher_gate_bites_a_project_scoped_roster():
    """A roster missing a project and one inventing a project must both be named."""
    planted = (
        "every project the release matrix publishes: `crawlutron`, `crawlutron-core`,\n`crawlutron-bogus`.\n"
    )
    offenders = _roster_offenders(planted)
    assert any("omits release-matrix project 'crawlutron-admit'" in hit for hit in offenders), offenders
    assert any("names 'crawlutron-bogus'" in hit for hit in offenders), offenders


def test_module_graph_matches_the_generated_import_graph():
    assert not (failures := _graph_offenders(read_doc("docs/module-graph.md"))), "; ".join(failures)


def test_module_graph_gate_bites_a_stale_edge():
    planted = _expected_module_graph().replace("```mermaid\n", "```mermaid\n    stale --> edge\n", 1)
    assert any("generated graph differs" in hit for hit in _graph_offenders(planted))


def test_manual_plan_extraction_list_matches_the_live_enum():
    plan = read_doc("docs/references/crawlutron-manual-test-plan.md")
    assert not (failures := _extraction_list_offenders(plan)), "; ".join(failures)


def test_manual_plan_extraction_list_gate_bites_a_planted_value():
    plan = read_doc("docs/references/crawlutron-manual-test-plan.md")
    planted = re.sub(r"(supported_extractions`?\s*=\s*`\[[^\]]+)\]", r"\1, extra]", plan, count=1)
    assert planted != plan, "the planted roster never landed, so the bite is vacuous"
    assert any("!= live" in hit for hit in _extraction_list_offenders(planted))


def test_every_design_doc_recursive_line_is_content_pinned() -> None:
    """Every line-bearing recursive.py mention in the design doc has a content pin."""
    from scripts.gen_ssrf_symbol_index import _CONTENT_PINS, _MENTION

    body = read_file_text(REPO_ROOT / "docs/design/admission-library-v2.md")
    cited = {
        int(start) for path, start, _end in _MENTION.findall(body) if start and path.endswith("recursive.py")
    }
    pinned = {line for (relative, line) in _CONTENT_PINS if relative.endswith("recursive.py")}
    assert cited, "the design doc named no recursive.py lines to gate"
    assert cited <= pinned, f"unpinned design-doc recursive.py lines: {sorted(cited - pinned)}"
