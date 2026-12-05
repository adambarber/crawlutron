"""Public doc claims stay derived from live enums, manifests, and generators."""

from __future__ import annotations

import json
import os
import pathlib
import re
from functools import lru_cache

import pytest

from crawlutron.models.crawl_extraction_method import CrawlExtractionMethod
from crawlutron.vocabulary.extraction import EXTRACTION_DESCRIPTIONS
from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_mcp.registry import TOOL_SPECS
from scripts import gen_gate_exemptions, module_graph
from tests._walk_primitives import discovered_files
from tests.chokepoint_paths import REPO_ROOT
from tests.invariants._repair_generators import (
    GENERATORS,
    generator_offenders,
    repair_command_offenders,
    verdict_for,
)

_CLASSIFICATION_COUNT_CLAIMS = (
    re.compile(r"\b(\d+)\s+crawl\s+classifications\b"),
    re.compile(r"\b(\d+)\s+classifications\b"),
    re.compile(r"\(all\s+(\d+)\)"),
    re.compile(r"enum\s+of\s+\*\*(\d+)\s+values\*\*"),
    re.compile(r"\((\d+)-value\s+classification\s+enum\)"),
)
_TOOL_COUNT_CLAIM = re.compile(r"\b(\d+)\s+(?:MCP\s+)?tools\b")
_TOOL_ENUMERATION = re.compile(r"exposes\s+([^\n.]+?)\s+as\s+tools")


def _read(relative: str) -> str:
    """Read a tracked doc through the shared filesystem door."""
    path = REPO_ROOT / relative
    found = discovered_files(path.parent, path.name, include_content=True)
    assert isinstance(found, dict) and path in found, f"{relative}: document is missing"
    return found[path]


def _readme() -> str:
    return _read("README.md")


def _manual_plan() -> str:
    return _read("docs/references/crawlutron-manual-test-plan.md")


def _live_counts() -> tuple[int, int]:
    return len(list(CrawlClassification)), len(TOOL_SPECS)


def _stated_count_offenders(text: str, document: str = "README") -> list[str]:
    """Every hardcoded taxonomy/tool count, with the live value it should defer to."""
    classifications, tools = _live_counts()
    offenders = [
        f"{document} hardcodes {match.group(1)} classifications; live enum has {classifications}"
        for pattern in _CLASSIFICATION_COUNT_CLAIMS
        for match in pattern.finditer(text)
    ]
    offenders.extend(
        f"{document} hardcodes {match.group(1)} MCP tools; live registry has {tools}"
        for match in _TOOL_COUNT_CLAIM.finditer(text)
    )
    return offenders


def _listed_tool_offenders(text: str) -> list[str]:
    """A hand-listed tool set that is not the live registry drifts like a stale count."""
    names = {spec.name for spec in TOOL_SPECS}
    offenders = []
    for match in _TOOL_ENUMERATION.finditer(text):
        listed = {
            token for token in re.findall(r"[a-z][a-z_]+", match.group(1).replace("`", "")) if token in names
        }
        if listed and listed != names:
            offenders.append(f"README hand-lists MCP tools {sorted(listed)}; tools/list is authoritative")
    return offenders


def test_readme_states_no_hardcoded_classification_or_tool_counts():
    assert not (failures := _stated_count_offenders(_readme())), "; ".join(failures)


def test_manual_plan_states_no_hardcoded_classification_count():
    assert not (failures := _stated_count_offenders(_manual_plan(), "manual plan")), "; ".join(failures)


def test_manual_plan_points_at_the_live_classification_contract():
    text = _manual_plan()
    assert "supported_classifications" in text
    assert "CrawlClassification" in text


def test_readme_does_not_hand_list_the_mcp_tool_set():
    assert not (failures := _listed_tool_offenders(_readme())), "; ".join(failures)


def test_readme_points_at_live_contract_sources():
    text = _readme()
    assert "supported_classifications" in text
    assert "tools/list" in text


def test_stale_claim_detectors_bite(tmp_path: pathlib.Path):
    """A planted stale count and a stale tool set must both be named by the gates."""
    stale = (
        "- **Content classification** — 36 crawl classifications (rendered, blocked, etc.)\n"
        "- **MCP** — `POST /mcp` exposes search/crawl/map/render as tools.\n"
        "Every result carries a classification from a fixed enum of **36 values**.\n"
        "taxonomy.py (36-value classification enum), strategy names\n"
        "`POST /mcp` exposes 4 tools over the Model Context Protocol.\n"
    )
    path = tmp_path / "README.md"
    path.write_text(stale, encoding="utf-8")
    text = path.read_text(encoding="utf-8")
    offenders = _stated_count_offenders(text)
    assert "README hardcodes 36 classifications; live enum has 40" in offenders
    assert "manual plan hardcodes 36 classifications; live enum has 40" in (
        _stated_count_offenders("all 36 classifications (see §7)", "manual plan")
    )
    assert "README hardcodes 4 MCP tools; live registry has 18" in offenders
    assert len(offenders) == 4, offenders
    assert any("hand-lists MCP tools" in item for item in _listed_tool_offenders(text))


_ACTIVE_DOCS = (
    "README.md",
    "SECURITY.md",
    "docs/RELEASE.md",
    "docs/architecture-governance.md",
    "docs/references/crawlutron-agent-contract.md",
    "docs/references/crawlutron-manual-test-plan.md",
    "docs/module-graph.md",
)
_BACKTICK = re.compile(r"`[^`\n]*`")
_REMOVED_LIBS = ("markitdown", "markdownify")
_DELETED_METHOD = "trafilatura"
_LIVE_DELETED_METHOD_SOURCES = (
    "NOTICE",
    "packages/core/src/crawlutron/vocabulary/extraction.py",
    "packages/core/src/crawlutron/models/crawl_extraction_method.py",
    "packages/core/src/crawlutron/models/crawl_policy.py",
    "packages/core/src/crawlutron/models/unified_crawl_result.py",
    "packages/core/src/crawlutron/transport/http_classify.py",
    "packages/rest/src/crawlutron_rest/main.py",
    "packages/rest/src/crawlutron_rest/api/crawl_router.py",
    "apps/cli/src/crawlutron_cli/__main__.py",
    "packages/rest/src/crawlutron_rest/discovery/agent_hints.py",
    "packages/rest/src/crawlutron_rest/discovery/capabilities.py",
    "packages/mcp/src/crawlutron_mcp/registry.py",
)
_SMOKE_VERSION = re.compile(r"version\(['\"]crawlutron['\"]\)")


def _removed_from_lock() -> tuple[str, ...]:
    lock = _read("uv.lock").lower()
    return tuple(name for name in _REMOVED_LIBS if f'name = "{name}"' in lock)


def _stale_extraction_offenders(text: str, document: str) -> list[str]:
    offenders: list[str] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        prose = _BACKTICK.sub("", raw).lower()
        for name in _REMOVED_LIBS:
            if re.search(rf"\b{name}\b", prose):
                offenders.append(f"{document}:{number}: names removed extraction library {name!r}")
    return offenders


def _description_offenders(descriptions: dict[str, str]) -> list[str]:
    return [
        f"EXTRACTION_DESCRIPTIONS[{key}]: names removed library {name!r}"
        for key, description in descriptions.items()
        for name in _REMOVED_LIBS
        if re.search(rf"\b{name}\b", description, re.I)
    ]


def _production_offenders() -> list[str]:
    sources = (
        "packages/core/src/crawlutron/vocabulary/extraction.py",
        "packages/core/src/crawlutron/models/crawl_policy.py",
        "packages/core/src/crawlutron/models/crawl_extraction_method.py",
    )
    return [
        f"{relative}: names removed library {name!r}"
        for relative in sources
        for name in ("markitdown", "markdownify")
        if re.search(rf"\b{name}\b", _read(relative), re.I)
    ]


def _enforced_overall_floor() -> int:
    """The one declared overall floor: the JSON artifact the push door reads."""
    floors = json.loads(_read("coverage-floors.json"))
    return int(floors["overall_floor"])


def _coverage_offenders(text: str, document: str) -> list[str]:
    floor = _enforced_overall_floor()
    if "[![codecov]" not in _read("README.md"):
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
    probe = _SMOKE_VERSION.search(_read("scripts/release/image.py"))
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
    modules, _importers = module_graph.build_graph()
    return f"```mermaid\n{module_graph.mermaid(modules)}\n```\n"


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


def test_active_docs_name_no_removed_extraction_library():
    failures = [f"{name!r} is back in uv.lock" for name in _removed_from_lock()]
    failures.extend(
        hit for relative in _ACTIVE_DOCS for hit in _stale_extraction_offenders(_read(relative), relative)
    )
    assert not failures, "; ".join(failures)


def test_active_docs_gate_bites_a_reintroduced_library_claim():
    planted = "`full` — Unified pipeline (markitdown for documents)."
    offenders = _stale_extraction_offenders(planted, "README.md")
    assert any("names removed extraction library" in hit for hit in offenders), offenders


def test_discovery_descriptions_name_no_removed_extraction_library():
    assert not (failures := _description_offenders(dict(EXTRACTION_DESCRIPTIONS))), "; ".join(failures)


def test_discovery_descriptions_gate_bites_a_planted_claim():
    planted = {**dict(EXTRACTION_DESCRIPTIONS), "full": "markitdown for documents"}
    assert any("names removed library 'markitdown'" in hit for hit in _description_offenders(planted))


def test_extraction_source_names_no_removed_library():
    assert not (failures := _production_offenders()), "; ".join(failures)


def test_coverage_claims_match_the_enforced_floor():
    failures = [
        hit
        for relative in ("README.md", "docs/architecture-governance.md")
        for hit in _coverage_offenders(_read(relative), relative)
    ]
    assert not failures, "; ".join(failures)


def test_coverage_gate_bites_a_stale_no_badge_refusal():
    planted = "No coverage badge or coverage ratchet is claimed. No threshold, no fail-under."
    offenders = _coverage_offenders(planted, "docs/architecture-governance.md")
    assert any("denies the live codecov badge" in hit for hit in offenders), offenders


def test_release_smoke_names_the_live_version_probe():
    assert not (failures := _release_offenders(_read("docs/RELEASE.md"))), "; ".join(failures)


def test_release_smoke_gate_bites_a_false_version_claim():
    planted = "asserting the baked `crawlutron.__version__` equals the root version"
    assert any("claims __version__ is the root-version probe" in hit for hit in _release_offenders(planted))


def test_module_graph_matches_the_generated_import_graph():
    assert not (failures := _graph_offenders(_read("docs/module-graph.md"))), "; ".join(failures)


def test_module_graph_gate_bites_a_stale_edge():
    planted = _expected_module_graph().replace("```mermaid\n", "```mermaid\n    stale --> edge\n", 1)
    assert any("generated graph differs" in hit for hit in _graph_offenders(planted))


def test_manual_plan_extraction_list_matches_the_live_enum():
    plan = _read("docs/references/crawlutron-manual-test-plan.md")
    assert not (failures := _extraction_list_offenders(plan)), "; ".join(failures)


def test_manual_plan_extraction_list_gate_bites_a_planted_value():
    plan = _read("docs/references/crawlutron-manual-test-plan.md")
    planted = plan.replace("dom]", "dom, extra]", 1)
    assert any("!= live" in hit for hit in _extraction_list_offenders(planted))


def _deleted_text_offenders(text: str, document: str) -> list[str]:
    return [
        f"{document}:{number}: revived deleted extraction value {_DELETED_METHOD!r}"
        for number, raw in enumerate(text.splitlines(), start=1)
        if _DELETED_METHOD in raw.lower()
    ]


def _deleted_method_offenders() -> list[str]:
    offenders = [
        f"CrawlExtractionMethod: revived deleted value {method.value!r}"
        for method in CrawlExtractionMethod
        if _DELETED_METHOD in method.value.lower()
    ]
    offenders.extend(
        f"EXTRACTION_DESCRIPTIONS[{key}]: revived deleted value"
        for key, description in EXTRACTION_DESCRIPTIONS.items()
        if _DELETED_METHOD in key.lower() or _DELETED_METHOD in description.lower()
    )
    for relative in _LIVE_DELETED_METHOD_SOURCES + _ACTIVE_DOCS:
        offenders.extend(_deleted_text_offenders(_read(relative), relative))
    return offenders


def test_deleted_extraction_value_is_absent_from_live_surfaces():
    assert not (failures := _deleted_method_offenders()), "; ".join(failures)


def test_deleted_extraction_value_gate_bites_a_documented_value():
    planted = "- `trafilatura` — HTML-only main-text path; documents are not parsed."
    offenders = _deleted_text_offenders(planted, "README.md")
    assert any("revived deleted extraction value" in hit for hit in offenders), offenders


def test_deleted_extraction_value_gate_bites_a_source_value():
    planted = 'EXTRACTION_TRAFILATURA: str = "trafilatura"'
    offenders = _deleted_text_offenders(planted, "packages/core/src/crawlutron/vocabulary/extraction.py")
    assert any("revived deleted extraction value" in hit for hit in offenders), offenders


def test_gate_exemption_live_matches_generator():
    """The committed live inventory must equal what the generator produces."""
    assert not (failures := _gate_exemption_offenders(_read("docs/gate-exemption-live.md"))), "; ".join(
        failures
    )


def test_gate_exemption_live_bites_a_stale_row(tmp_path: pathlib.Path):
    """A hand-added row that the generator does not produce must red the gate."""
    committed = _read("docs/gate-exemption-live.md")
    planted = committed + "\n| `ghost-rule` | `ghost.py` | skip (path-keyed) | hand-typed row |"
    offenders = _gate_exemption_offenders(planted)
    assert offenders and any("differs from the generated" in hit for hit in offenders), offenders


def test_documented_repair_commands_run(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every documented repair command runs or emits its own drift verdict, on a copy."""
    live = {document: (REPO_ROOT / document).read_bytes() for _, document, _ in GENERATORS}
    offenders = repair_command_offenders(monkeypatch, tmp_path)
    assert not offenders, "; ".join(offenders)
    touched = [document for document, before in live.items() if (REPO_ROOT / document).read_bytes() != before]
    assert not touched, f"a compare-mode generator rewrote the live tree: {touched}"


def test_the_repair_gate_bites_a_generator_that_rewrites_its_document(tmp_path: pathlib.Path) -> None:
    """A compare-mode run that changes its document or rewrites it identically must red."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")
    os.utime(doc, (0, 0))

    def writing(argv: list[str]) -> int:
        del argv
        doc.write_text("rewritten\n", encoding="utf-8")
        return 0

    offenders = generator_offenders("fake.gen", writing, "doc.md", doc, verdict_for("README.md"))
    assert offenders == ["-m fake.gen wrote doc.md in compare mode"], offenders

    def touching(argv: list[str]) -> int:
        del argv
        doc.write_text(doc.read_text(encoding="utf-8"), encoding="utf-8")
        return 0

    touched = generator_offenders("fake.gen", touching, "doc.md", doc, verdict_for("README.md"))
    assert touched == ["-m fake.gen wrote doc.md in compare mode"], touched


def test_the_repair_gate_stays_quiet_when_a_generator_only_prints(tmp_path: pathlib.Path) -> None:
    """The same door must not red a compare-mode run that writes nothing."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")

    def printing(argv: list[str]) -> int:
        del argv
        print("doc.md matches the generated live inventory")
        return 0

    assert generator_offenders("fake.gen", printing, "doc.md", doc, verdict_for("README.md")) == []


def test_the_repair_gate_reads_each_generators_own_verdict(tmp_path: pathlib.Path) -> None:
    """One generator's verdict string must not excuse another generator's exit 1."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")

    def exempting(argv: list[str]) -> int:
        del argv
        print("gate-exemption-live.md: committed doc differs from generated live inventory")
        return 1

    expected = (
        "-m fake.gen: non-zero exit without its drift verdict - "
        "gate-exemption-live.md: committed doc differs from generated live inventory"
    )
    layout = verdict_for("README.md")
    assert generator_offenders("fake.gen", exempting, "doc.md", doc, layout) == [expected]
    assert (
        generator_offenders("fake.gen", exempting, "doc.md", doc, verdict_for("docs/gate-exemption-live.md"))
        == []
    )


def test_the_repair_gate_tells_a_crash_from_a_verdict_less_exit(tmp_path: pathlib.Path) -> None:
    """A crash and a silent exit both exit 1, so the message must name which one happened."""
    doc = tmp_path / "doc.md"
    doc.write_text("generated\n", encoding="utf-8")

    def crashing(argv: list[str]) -> int:
        del argv
        raise ValueError("boom")

    def silent(argv: list[str]) -> int:
        del argv
        return 2

    verdict = verdict_for("README.md")
    assert generator_offenders("fake.gen", crashing, "doc.md", doc, verdict) == [
        "-m fake.gen: crash - ValueError: boom"
    ]
    assert generator_offenders("fake.gen", silent, "doc.md", doc, verdict) == [
        "-m fake.gen: non-zero exit without its drift verdict - silent, status 2"
    ]


def test_every_documented_generator_names_a_document_that_exists() -> None:
    """A doc typo would otherwise make the before/after comparison watch nothing."""
    missing = [document for _, document, _ in GENERATORS if not (REPO_ROOT / document).is_file()]
    assert not missing, f"repair-command table names documents that do not exist: {missing}"


def _gate_exemption_offenders(text: str) -> list[str]:
    generated = gen_gate_exemptions.render()
    if text != generated:
        return [
            "docs/gate-exemption-live.md: committed doc differs from the generated live "
            "inventory; re-run .venv/bin/python -m scripts.gen_gate_exemptions --render"
        ]
    return []
