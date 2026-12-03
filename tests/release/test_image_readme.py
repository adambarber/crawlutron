"""README quickstart contract: published refs, host probe first, browser posture."""

from __future__ import annotations

import json

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT
from tests.release._script_loader import load_script


def _live_version() -> str:
    """The released root version, derived from the manifest, never hand-maintained."""
    return json.loads(read_file_text(REPO_ROOT / ".release-please-manifest.json"))["."]


def _quickstart_section(readme: str) -> str:
    """The quickstart section, from its heading to the next top-level heading."""
    lines = readme.splitlines()
    start = None
    for index, raw in enumerate(lines):
        if raw.strip() == "## Quickstart — first crawl in 30 seconds":
            start = index
            break
    if start is None:
        return ""
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if lines[index].startswith("## "):
            end = index
            break
    return "\n".join(lines[start:end])


def _live_health_route() -> str:
    """The liveness probe path, derived from the live health router — never a literal denylist."""
    from fastapi.routing import APIRoute

    from crawlutron_rest.discovery.health import create_health_router

    router, _ = create_health_router()
    for route in router.routes:
        if not isinstance(route, APIRoute):
            continue
        if getattr(route.endpoint, "__name__", "") == "health":
            return route.path
    raise AssertionError("health endpoint not found on the live router")


def _quickstart_offenders(readme: str) -> list[str]:
    """Offenders found in the quickstart section of the given readme text."""
    section = _quickstart_section(readme)
    offenders: list[str] = []
    if not section:
        return ["README.md: quickstart section is missing"]
    tags = load_script("image")._image_tags(_live_version(), "adambarber")
    latest = tags[1] if len(tags) > 1 else tags[0]
    if latest not in section:
        offenders.append(f"README.md: quickstart does not use the published {latest} ref from _image_tags()")

    health_path = _live_health_route()
    lines = section.splitlines()
    curl_lines = [raw for raw in lines if raw.lstrip().startswith("curl")]
    probes = [
        raw
        for raw in curl_lines
        if health_path in raw and "-X POST" not in raw and "-d " not in raw and "--data" not in raw
    ]
    posts = [raw for raw in curl_lines if "-X POST" in raw or "/v1/crawl" in raw]

    if not probes:
        offenders.append(
            f"README.md: quickstart has no GET probe curl to {health_path} before the crawl POST"
        )
    elif len(probes) > 1:
        offenders.append(
            f"README.md: quickstart has {len(probes)} probe curls to {health_path}; exactly one is required"
        )
    for raw in probes:
        if "-d " in raw or "--data" in raw:
            offenders.append(
                f"README.md: probe curl to {health_path} carries a JSON body; the probe must have no body"
            )
            break
    if not posts:
        offenders.append("README.md: quickstart has no crawl POST curl")
    elif probes and posts:
        probe_index = lines.index(probes[0])
        post_index = lines.index(posts[0])
        if probe_index > post_index:
            offenders.append(
                f"README.md: probe curl to {health_path} is ordered after"
                " the crawl POST; probe must come first"
            )

    if "docker compose up" in section:
        offenders.append("README.md: quickstart still requires docker compose up")
    if "fresh clone" in section.lower():
        offenders.append("README.md: quickstart still requires a fresh clone")
    if "amd64" not in section.lower():
        offenders.append("README.md: quickstart does not document the amd64-only image")
    if "baked in" not in section:
        offenders.append("README.md: quickstart does not document the baked-in browser runtime")
    return offenders


def test_readme_quickstart_uses_published_image_and_health_smoke() -> None:
    """The quickstart pulls :latest from _image_tags() and probes /health first."""
    assert not (failures := _quickstart_offenders(read_file_text(REPO_ROOT / "README.md"))), "; ".join(
        failures
    )


def test_readme_quickstart_does_not_require_fresh_clone_or_compose_up() -> None:
    failures = [
        hit
        for hit in _quickstart_offenders(read_file_text(REPO_ROOT / "README.md"))
        if "docker compose up" in hit or "fresh clone" in hit
    ]
    assert not failures, "; ".join(failures)


def test_readme_documents_amd64_only_and_browser_posture() -> None:
    failures = [
        hit
        for hit in _quickstart_offenders(read_file_text(REPO_ROOT / "README.md"))
        if "amd64" in hit or "baked in" in hit
    ]
    assert not failures, "; ".join(failures)


def test_readme_quickstart_rejects_duplicate_probe_curl() -> None:
    """Two GET probe curls to the health path produce the duplicate-probe offender."""
    health_path = _live_health_route()
    tags = load_script("image")._image_tags(_live_version(), "adambarber")
    latest = tags[1] if len(tags) > 1 else tags[0]
    section = "\n".join(
        [
            "## Quickstart — first crawl in 30 seconds",
            "",
            f"docker pull {latest}",
            f"curl {health_path}",
            f"curl {health_path}",
            "curl -X POST http://localhost:8000/v1/crawl -d '{}'",
            "",
            "amd64-only image, baked in browser runtime",
            "## Next section",
        ]
    )
    failures = _quickstart_offenders(section)
    assert any("probe curls to" in hit and "exactly one is required" in hit for hit in failures), (
        f"expected the duplicate-probe offender, got: {failures}"
    )
