"""Public count and list claims in live docs defer to the live enums and registry."""

from __future__ import annotations

import pathlib
import re

from crawlutron.vocabulary.taxonomy import CrawlClassification
from crawlutron_mcp.registry import TOOL_SPECS
from tests.invariants._doc_route_tables import (
    HttpMethod,
    RouteViolation,
    Violation,
    openapi_route_pairs,
    parse_rest_readme_table,
    parse_root_endpoint_table,
    path_offenders,
    route_offenders,
)
from tests.invariants._doc_source_scans import read_doc

_CLASSIFICATION_COUNT_CLAIMS = (
    re.compile(r"\b(\d+)\s+crawl\s+classifications\b"),
    re.compile(r"\b(\d+)\s+classifications\b"),
    re.compile(r"\(all\s+(\d+)\)"),
    re.compile(r"enum\s+of\s+\*\*(\d+)\s+values\*\*"),
    re.compile(r"\((\d+)-value\s+classification\s+enum\)"),
)
_TOOL_COUNT_CLAIM = re.compile(r"\b(\d+)\s+(?:MCP\s+)?tools\b")
_TOOL_ENUMERATION = re.compile(r"exposes\s+([^\n.]+?)\s+as\s+tools")


def _readme() -> str:
    return read_doc("README.md")


def _manual_plan() -> str:
    return read_doc("docs/references/crawlutron-manual-test-plan.md")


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
    assert "README hardcodes 4 MCP tools; live registry has 20" in offenders
    assert len(offenders) == 4, offenders
    assert any("hand-lists MCP tools" in item for item in _listed_tool_offenders(text))


def _live_route_sets() -> tuple[frozenset[str], frozenset[tuple[HttpMethod, str]]]:
    from tests._app_factory import service_app

    routes = openapi_route_pairs(service_app().openapi())
    return frozenset(path for _, path in routes), routes


def test_doc_route_tables_match_live_openapi_roster():
    """Both human route tables match the live app's path and method/path sets exactly."""
    rest = parse_rest_readme_table(read_doc("packages/rest/README.md"))
    root = parse_root_endpoint_table(read_doc("README.md"))
    live_paths, live_routes = _live_route_sets()
    assert rest.violations == ()
    assert root.violations == ()
    assert path_offenders(rest.paths, live_paths, document="packages/rest/README.md") == []
    assert path_offenders(root.paths, live_paths, document="README.md") == []
    assert route_offenders(root.routes, live_routes, document="README.md") == []


def test_rest_route_table_parser_rejects_hostile_shapes():
    """Header, separator, prose-in-cell and duplicate path each reach a named verdict."""
    prefix = "## What it serves\n\n"
    malformed_header = parse_rest_readme_table(
        prefix + "| Group | Routes |\n| --- | --- |\n| A | `/v1/a` |\n"
    )
    assert malformed_header.violations == (
        Violation(
            "packages/rest/README.md",
            3,
            RouteViolation.MALFORMED_HEADER,
            "expected ('Group', 'Paths'), got ('Group', 'Routes')",
        ),
    )
    malformed_separator = parse_rest_readme_table(
        prefix + "| Group | Paths |\n| --- | oops |\n| A | `/v1/a` |\n"
    )
    assert malformed_separator.violations == (
        Violation(
            "packages/rest/README.md",
            4,
            RouteViolation.MALFORMED_SEPARATOR,
            "bad separator '| --- | oops |'",
        ),
    )
    prose = parse_rest_readme_table(
        prefix + "| Group | Paths |\n| --- | --- |\n| A | `/v1/a` explains it |\n"
    )
    assert prose.violations == (
        Violation(
            "packages/rest/README.md",
            5,
            RouteViolation.PROSE_IN_CELL,
            "prose in paths cell: 'explains it'",
        ),
    )
    duplicate = parse_rest_readme_table(
        prefix + "| Group | Paths |\n| --- | --- |\n| A | `/v1/a` |\n| B | `/v1/a` |\n"
    )
    assert duplicate.violations == (
        Violation(
            "packages/rest/README.md",
            6,
            RouteViolation.DUPLICATE_PATH,
            "/v1/a already listed at line 5",
        ),
    )
    assert duplicate.paths == frozenset({"/v1/a"})


def test_root_endpoint_table_parser_rejects_hostile_shapes():
    """Unknown method, malformed separator and duplicate path each reach a named verdict."""
    prefix = "## Endpoints\n\n"
    unknown = parse_root_endpoint_table(
        prefix + "| Method | Path | Purpose |\n| --- | --- | --- |\n| `FETCH` | `/v1/a` | x |\n"
    )
    assert unknown.violations == (
        Violation(
            "README.md",
            5,
            RouteViolation.UNKNOWN_METHOD,
            "unknown method 'FETCH'",
        ),
    )
    separator = parse_root_endpoint_table(
        prefix + "| Method | Path | Purpose |\n| --- | -- | --- |\n| `GET` | `/v1/a` | x |\n"
    )
    assert separator.violations == (
        Violation(
            "README.md",
            4,
            RouteViolation.MALFORMED_SEPARATOR,
            "bad separator '| --- | -- | --- |'",
        ),
    )
    duplicate = parse_root_endpoint_table(
        prefix
        + "| Method | Path | Purpose |\n| --- | --- | --- |\n"
        + "| `GET` | `/v1/a` | x |\n| `POST` | `/v1/a` | y |\n"
    )
    assert duplicate.violations == (
        Violation(
            "README.md",
            6,
            RouteViolation.DUPLICATE_PATH,
            "/v1/a already listed at line 5",
        ),
    )


def test_route_parsers_ignore_tokens_outside_the_table():
    """Prose backticks before and after the table never enter the parsed sets."""
    text = (
        "## What it serves\n\n"
        "Prose names `GET /v1/ghost`.\n\n"
        "| Group | Paths |\n| --- | --- |\n| Real | `/v1/real` |\n\n"
        "Trailing prose names `GET /v1/after`.\n"
    )
    parsed = parse_rest_readme_table(text)
    assert parsed.violations == ()
    assert parsed.paths == frozenset({"/v1/real"})
    assert route_offenders(
        frozenset({(HttpMethod.POST, "/health")}),
        frozenset({(HttpMethod.GET, "/health")}),
        document="README.md",
    ) == [
        "README.md extra routes: ['POST /health']",
        "README.md missing routes: ['GET /health']",
    ]
    assert (
        route_offenders(
            frozenset({(HttpMethod.GET, "/health")}),
            frozenset({(HttpMethod.GET, "/health")}),
            document="README.md",
        )
        == []
    )


_CONTRACT = "docs/references/crawlutron-agent-contract.md"


def _contract_mcp_tool_tokens(text: str) -> set[str]:
    """Backticked tokens in the contract's tools/list roster bullet, methods excluded."""
    start = text.index("- `tools/list`")
    end = text.index("with JSON-Schema", start)
    bullet = text[start:end]
    return {token for token in bullet.split("`")[1::2] if token and token != "tools/list"}


def test_agent_contract_mcp_roster_names_live_explain_tools_and_no_ghosts():
    """Kills a tools/list roster sentence that omits explain_url/explain_run or
    invents ghost explain names; full roster is #2274 (search/crawl/map
    deletion leaves this row green — surviving mutant recorded here)."""
    live = {spec.name for spec in TOOL_SPECS}
    tokens = _contract_mcp_tool_tokens(read_doc(_CONTRACT))
    assert {"explain_url", "explain_run"} <= tokens
    assert tokens <= live
