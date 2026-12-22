"""Install docs must recommend the workspace-aware command, never the broken bare-pip one."""

from __future__ import annotations

import pathlib
import re

from tests._host_assert import host_in_text
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files, read_file_text

_BROKEN_INSTALL = re.compile(r"pip\s+install\s+-e\s+['\"]?\.\[dev\]['\"]?")


def _tracked_docs(root: pathlib.Path = REPO_ROOT) -> tuple[str, ...]:
    """Every git-tracked markdown doc, derived so a new doc arrives covered."""
    return tuple(path.relative_to(root).as_posix() for path in discovered_files(root, "*.md"))


def _broken_install_offenders(
    root: pathlib.Path = REPO_ROOT, documents: tuple[str, ...] | None = None
) -> list[str]:
    """Every tracked doc line that presents the broken bare-pip root install as setup."""
    names = _tracked_docs(root) if documents is None else documents
    contents = discovered_files(root, "*.md", include_content=True)
    offenders: list[str] = []
    for name in names:
        document = root / name
        for number, line in enumerate(contents[document].splitlines(), start=1):
            if _BROKEN_INSTALL.search(line):
                offenders.append(f"{name}:{number} recommends the broken bare-pip root install")
    return offenders


def test_no_tracked_doc_names_the_broken_pip_install():
    assert not (failures := _broken_install_offenders()), "; ".join(failures)


def test_broken_install_detector_bites(tmp_path: pathlib.Path):
    """A restored broken line is named with its file and line number."""
    path = tmp_path / "install.md"
    path.write_text('setup\n\npip install -e ".[dev]"\n', encoding="utf-8")
    offenders = _broken_install_offenders(root=tmp_path, documents=("install.md",))
    assert len(offenders) == 1, offenders
    assert "install.md:3" in offenders[0], offenders


def test_broken_install_detector_spares_uv_commands(tmp_path: pathlib.Path):
    """uv-based commands and prose about pip are not the broken command."""
    path = tmp_path / "install.md"
    path.write_text(
        "uv sync --extra dev\nuv pip install -e packages/*\nplain pip ignores [tool.uv.sources]\n",
        encoding="utf-8",
    )
    assert _broken_install_offenders(root=tmp_path, documents=("install.md",)) == []


# Manual test plan + telemetry doc-truth detectors: finite line/token scanners,
# planted inputs live only in tmp_path, never mutate tracked files.
_MANUAL_PLAN = "docs/references/crawlutron-manual-test-plan.md"
_TELEMETRY = "docs/references/crawlutron-telemetry.md"
_COMPOSE = "docker-compose.yml"
_DOCKERFILE = "apps/service/Dockerfile"

_SINKHOSTS = (
    "mobile.events.data.microsoft.com",
    "browser.events.data.microsoft.com",
    "default.events.data.microsoft.com",
    "settings-win.data.microsoft.com",
    "dc.services.visualstudio.com",
    "rt.services.visualstudio.com",
)

_ABSENT_DEP_CLAIMS = ("onnxruntime", "magika", "ORT_DISABLE_TELEMETRY", "grep -c telemetry")

_STALE_COUNTS = (
    "10 endpoints",
    "4 extractions",
    "12 tools",
    "12-tool",
    "max_retries=2",
    "max_discovered_links=250",
)


def _read(relative: str) -> str:
    return read_file_text(REPO_ROOT / relative)


def _compose_crawlutron_extra_hosts() -> tuple[str, ...]:
    """Parse the crawlutron service extra_hosts from docker-compose.yml."""
    import yaml

    data = yaml.safe_load(_read(_COMPOSE))
    hosts = data["services"]["crawlutron"]["extra_hosts"]
    return tuple(str(host) for host in hosts)


def _dockerfile_stages() -> tuple[str, ...]:
    stages = []
    for line in _read(_DOCKERFILE).splitlines():
        stripped = line.strip()
        if stripped.startswith("FROM ") and " AS " in stripped:
            stages.append(stripped.split(" AS ")[1].strip())
    return tuple(stages)


def _host_of(entry: str) -> str:
    return entry.split(":")[0]


_LIVE_MCP_TOOL_NAMES: frozenset[str] | None = None


def _live_mcp_tool_names() -> frozenset[str]:
    global _LIVE_MCP_TOOL_NAMES
    if _LIVE_MCP_TOOL_NAMES is None:
        from crawlutron_mcp.registry import TOOL_SPECS

        _LIVE_MCP_TOOL_NAMES = frozenset(spec.name for spec in TOOL_SPECS)
    return _LIVE_MCP_TOOL_NAMES


def _doc_host_mentions(text: str) -> list[str]:
    """Microsoft-analytics host tokens in first-seen order.

    Structured host-label match: strip punctuation, split labels, require
    >=3 labels ending microsoft.com/visualstudio.com; no substring match."""
    found: list[str] = []
    for chunk in text.replace("`", " ").split():
        token = chunk.strip(".,:;()[]<>\"'")
        labels = token.split(".")
        if len(labels) < 3:
            continue
        if (labels[-2], labels[-1]) in {("microsoft", "com"), ("visualstudio", "com")}:
            if token not in found:
                found.append(token)
    return found


def _telemetry_offenders(telemetry_text: str, compose_hosts: tuple[str, ...]) -> list[str]:
    """Offenders for the telemetry doc vs the compose sinkhole chokepoint."""
    offenders: list[str] = []
    compose_hosts_set = {_host_of(entry) for entry in compose_hosts}
    # The six known sinkhosts the doc should list must each be sinkholed in compose.
    for host in _SINKHOSTS:
        if host in _doc_host_mentions(telemetry_text) and host not in compose_hosts_set:
            offenders.append(f"{_TELEMETRY}: sinkhole missing from docker-compose.yml: {host}")
    # Any other Microsoft-analytics host the doc mentions must be sinkholed too.
    for host in _doc_host_mentions(telemetry_text):
        if host in _SINKHOSTS:
            continue
        if host not in compose_hosts_set:
            offenders.append(f"{_TELEMETRY}: sinkhole not in docker-compose.yml: {host}")
    if not _doc_host_mentions(telemetry_text):
        offenders.append(f"{_TELEMETRY}: documents no sinkholes")
    for claim in _ABSENT_DEP_CLAIMS:
        if claim in telemetry_text:
            offenders.append(f"{_TELEMETRY}: restores absent dependency claim {claim!r}")
    return offenders


def _compose_offenders(compose_hosts: tuple[str, ...]) -> list[str]:
    if not compose_hosts:
        return [f"{_COMPOSE}: crawlutron service declares no extra_hosts sinkholes"]
    return []


def _manual_plan_offenders(plan_text: str, dockerfile_stages: tuple[str, ...]) -> list[str]:
    offenders: list[str] = []
    if "docker compose up -d crawlutron" in plan_text and "api-ingress" not in plan_text:
        offenders.append(
            f"{_MANUAL_PLAN}: omits api-ingress port publishing "
            f"('docker compose up -d crawlutron' without api-ingress)"
        )
    for stale in _STALE_COUNTS:
        if stale in plan_text:
            offenders.append(f"{_MANUAL_PLAN}: stale roster/count {stale!r}")
    if "python -m camoufox fetch" in plan_text:
        offenders.append(f"{_MANUAL_PLAN}: image-build Camoufox offender ('python -m camoufox fetch')")
    if "scripts/camoufox_offline_fetch.py" not in plan_text:
        offenders.append(f"{_MANUAL_PLAN}: drops scripts/camoufox_offline_fetch.py")
    for stage in dockerfile_stages:
        if stage not in plan_text:
            offenders.append(f"{_MANUAL_PLAN}: stage list mismatch (missing {stage})")
    if "/v1/ghost" in plan_text:
        offenders.append(f"{_MANUAL_PLAN}: names ghost route /v1/ghost")
    # M-M-TOOL-LIST: a hand-listed MCP tool roster instead of deferring to tools/list.
    tool_names = _live_mcp_tool_names()
    for line in plan_text.splitlines():
        backticked = [span.strip("`") for span in line.split("`")[1::2]]
        roster = [name for name in backticked if name in tool_names]
        if len(roster) >= 2:
            offenders.append(
                f"{_MANUAL_PLAN}: hand-lists MCP tool roster {sorted(roster)}; tools/list is authoritative"
            )
            break
    return offenders


def _live_telemetry_offenders() -> list[str]:
    return _telemetry_offenders(_read(_TELEMETRY), _compose_crawlutron_extra_hosts())


def _live_compose_offenders() -> list[str]:
    return _compose_offenders(_compose_crawlutron_extra_hosts())


def _live_manual_plan_offenders() -> list[str]:
    return _manual_plan_offenders(_read(_MANUAL_PLAN), _dockerfile_stages())


def test_telemetry_doc_sinkholes_match_compose():
    assert _live_telemetry_offenders() == [], "; ".join(_live_telemetry_offenders())


def test_telemetry_sinkhole_detector_bites_missing_sink():
    """M-T-COMPOSE-DROP-SINK: T1 - compose drops settings-win sink while doc names it -> offender."""
    doc_text = _read(_TELEMETRY)
    assert host_in_text(doc_text.replace("`", ""), "settings-win.data.microsoft.com")
    compose_hosts = tuple(
        entry for entry in _compose_crawlutron_extra_hosts() if "settings-win.data.microsoft.com" not in entry
    )
    assert len(compose_hosts) == len(_SINKHOSTS) - 1
    offenders = _telemetry_offenders(doc_text, compose_hosts)
    assert any(
        "sinkhole missing from docker-compose.yml: settings-win.data.microsoft.com" in o for o in offenders
    ), offenders


def test_telemetry_sinkhole_detector_bites_ghost_sink():
    """M-T-DOC-GHOST-SINK: T2 - doc adds ghost sinkhole not in compose -> offender."""
    text = _read(_TELEMETRY) + "`ghost.events.data.microsoft.com`\n"
    offenders = _telemetry_offenders(text, _compose_crawlutron_extra_hosts())
    assert any(
        "sinkhole not in docker-compose.yml: ghost.events.data.microsoft.com" in o for o in offenders
    ), offenders


def test_telemetry_sinkhole_detector_ignores_substring_look_alike(tmp_path: pathlib.Path):
    """Kills the substring mutant: a sinkhost in a longer token is not a host-label match."""
    doc_text = "`settings-win.data.microsoft.com.evil`\n"
    compose_hosts = tuple(
        entry for entry in _compose_crawlutron_extra_hosts() if "settings-win.data.microsoft.com" not in entry
    )
    offenders = _telemetry_offenders(doc_text, compose_hosts)
    expected = f"{_TELEMETRY}: sinkhole missing from docker-compose.yml: settings-win.data.microsoft.com"
    assert expected not in offenders, offenders


def test_telemetry_sinkhole_detector_bites_no_sinkholes():
    """M-T-DOC-EMPTY-SINKS: doc documents no sinkholes -> offender."""
    text = _read(_TELEMETRY)
    for host in _SINKHOSTS:
        text = text.replace("`" + host + "`", "")
    offenders = _telemetry_offenders(text, _compose_crawlutron_extra_hosts())
    assert any(f"{_TELEMETRY}: documents no sinkholes" in o for o in offenders), offenders


def test_telemetry_detector_bites_absent_dep_claim():
    """M-T-ABSENT-DEP-CLAIM: doc restores absent dependency claim -> offender."""
    text = _read(_TELEMETRY) + "\nORT_DISABLE_TELEMETRY=1 is baked into the runtime image\n"
    offenders = _telemetry_offenders(text, _compose_crawlutron_extra_hosts())
    assert any("restores absent dependency claim 'ORT_DISABLE_TELEMETRY'" in o for o in offenders), offenders


def test_telemetry_detector_quiet_on_live_doc(tmp_path: pathlib.Path):
    offenders = _telemetry_offenders(_read(_TELEMETRY), _compose_crawlutron_extra_hosts())
    assert not offenders, "; ".join(offenders)


def test_doc_host_mentions_matches_real_subdomains():
    """Structured predicate matches real Microsoft-analytics subdomains."""
    text = (
        "`mobile.events.data.microsoft.com` "
        "`ghost.events.data.microsoft.com` "
        "`dc.services.visualstudio.com` "
        "`rt.services.visualstudio.com`\n"
    )
    mentions = _doc_host_mentions(text)
    assert mentions == [
        "mobile.events.data.microsoft.com",
        "ghost.events.data.microsoft.com",
        "dc.services.visualstudio.com",
        "rt.services.visualstudio.com",
    ], mentions


def test_doc_host_mentions_rejects_hostile_near_misses():
    """Hostile near-misses are NOT matched: no substring domain matching."""
    text = (
        "evil-microsoft.com microsoft.com.evil microsooft.com "
        "notmicrosoft.com xmicrosoft.com microsoftcom.evil\n"
    )
    assert _doc_host_mentions(text) == [], _doc_host_mentions(text)


def test_doc_host_mentions_requires_at_least_three_labels():
    """Bare two-label hosts (microsoft.com) are not host tokens."""
    assert _doc_host_mentions("microsoft.com visualstudio.com\n") == []
    # But a real three-label subdomain is matched.
    assert _doc_host_mentions("api.microsoft.com\n") == ["api.microsoft.com"]


def test_doc_host_mentions_strips_token_punctuation():
    """Trailing/leading punctuation does not break host-label matching."""
    text = "(ghost.events.data.microsoft.com), dc.services.visualstudio.com;"
    assert _doc_host_mentions(text) == [
        "ghost.events.data.microsoft.com",
        "dc.services.visualstudio.com",
    ]


def test_compose_declares_crawlutron_extra_hosts():
    assert _live_compose_offenders() == [], "; ".join(_live_compose_offenders())


def test_compose_no_extra_hosts_detector_bites():
    """M-M-COMPOSE-DEAD-END: compose declares no extra_hosts sinkholes -> offender."""
    offenders = _compose_offenders(())
    assert offenders == [f"{_COMPOSE}: crawlutron service declares no extra_hosts sinkholes"]


def test_manual_plan_live_defaults_and_deploy():
    assert _live_manual_plan_offenders() == [], "; ".join(_live_manual_plan_offenders())


def test_manual_plan_detector_bites_crawlutron_deploy(tmp_path: pathlib.Path):
    text = (
        "Run:\n```\ndocker compose up -d crawlutron\n```\n"
        "See the Dockerfile stages builder, camoufox-binary, runtime-base, development, runtime.\n"
    )
    offenders = _manual_plan_offenders(text, _dockerfile_stages())
    assert any("omits api-ingress port publishing" in o for o in offenders), offenders


def test_manual_plan_detector_bites_stale_counts():
    """M-M-STALE-COUNTS-DEFAULTS: stale counts plus missing camoufox step -> offender."""
    text = (
        "10 endpoints, 4 extractions, max_retries=2, max_discovered_links=250.\n"
        "See the Dockerfile stages builder, camoufox-binary, runtime-base, development, runtime.\n"
    )
    offenders = _manual_plan_offenders(text, _dockerfile_stages())
    # 4 stale-count offenders (endpoints, extractions, max_retries=2, max_discovered_links=250)
    # plus 1 missing scripts/camoufox_offline_fetch.py offender = 5 total.
    assert len(offenders) >= 5, offenders


def test_manual_plan_detector_bites_missing_camoufox_step():
    """M-M-CAMOUFOX-STEP: plan uses python -m camoufox fetch -> offender."""
    text = (
        "Fetch with python -m camoufox fetch as appuser.\n"
        "Stages: builder, camoufox-binary, runtime-base, development, runtime.\n"
    )
    offenders = _manual_plan_offenders(text, _dockerfile_stages())
    assert any("drops scripts/camoufox_offline_fetch.py" in o for o in offenders), offenders
    assert any("image-build Camoufox offender" in o for o in offenders), offenders


def test_manual_plan_detector_bites_ghost_route():
    """M-M-GHOST-ROUTE: plan names ghost route /v1/ghost -> offender."""
    text = "GET /v1/ghost returns the capability.\n"
    offenders = _manual_plan_offenders(text, _dockerfile_stages())
    assert any("names ghost route /v1/ghost" in o for o in offenders), offenders


def test_manual_plan_detector_bites_hand_listed_tool_roster(tmp_path: pathlib.Path):
    """M-M-TOOL-LIST: a hand-listed MCP tool roster -> offender."""
    text = (
        "POST /mcp exposes `search`, `crawl`, `map`, `render` as tools.\n"
        "See tools/list for the live roster.\n"
    )
    offenders = _manual_plan_offenders(text, _dockerfile_stages())
    assert any("hand-lists MCP tool roster" in o for o in offenders), offenders


def test_manual_plan_detector_bites_stale_defaults(tmp_path: pathlib.Path):
    text = "default_limits: timeout_seconds=30, max_retries=2, max_discovered_links=250.\n"
    offenders = _manual_plan_offenders(text, _dockerfile_stages())
    assert any("max_retries=2" in o for o in offenders), offenders
    assert any("max_discovered_links=250" in o for o in offenders)


def test_telemetry_detector_bites_hollow_grep(tmp_path: pathlib.Path):
    """M-T-HOLLOW-GREP: doc restores the hollow `grep -c telemetry` command -> offender."""
    text = _read(_TELEMETRY) + "\nVerify with grep -c telemetry | tail -1\n"
    offenders = _telemetry_offenders(text, _compose_crawlutron_extra_hosts())
    assert any("restores absent dependency claim 'grep -c telemetry'" in o for o in offenders), offenders


def test_manual_plan_detector_bites_stale_stage_list(tmp_path: pathlib.Path):
    """M-M-STAGES-STALE: plan renames a Dockerfile stage -> stage-list offender."""
    text = (
        "Build: docker compose build crawlutron. "
        "See the Dockerfile stages builder, camoufox-binary, runtime-base, "
        "dev-stage, runtime. The camoufox-binary stage runs "
        "scripts/camoufox_offline_fetch.py.\n"
    )
    offenders = _manual_plan_offenders(text, _dockerfile_stages())
    assert any("stage list mismatch (missing development)" in o for o in offenders), offenders
