"""Derived workflow and script facts for the release rehearsal-spec claims."""

from __future__ import annotations

import ast
from pathlib import Path

import yaml

from tests._ci_contract import RELEASE_WORKFLOW_PATH, RELEASED_WORKFLOW_PATH
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

REHEARSAL_SPEC = REPO_ROOT / "docs" / "REHEARSAL-SPEC.md"

EXIT_CODE_ROWS = (
    (
        "Name: scripts/release/image.py",
        ("scripts/release/image.py", "scripts/release/image_smoke.py", "scripts/release/_common.py"),
        "Exit codes: 0 success (smoke passed, pushed) or a no-op when `NATIVE_VERSION` is empty; "
        "2 env/version or output error; 3 build, smoke, SBOM or stage failure; "
        "4 checkout-tag mismatch, push, manifest or digest-read failure.",
    ),
    (
        "Name: scripts/release/sbom.py",
        ("scripts/release/sbom.py", "scripts/release/_common.py"),
        "Exit codes: 0 success; 2 env error; 3 export or SBOM generation failure; 4 upload failure.",
    ),
    (
        "Name: scripts/release/release_artifacts.py",
        ("scripts/release/release_artifacts.py", "scripts/release/_common.py"),
        "Exit codes: 0 success; 2 env error; 3 checksum failure; 4 upload failure.",
    ),
)


def job_spans_from_text(text: str) -> dict[str, tuple[int, int]]:
    """Derive every job's inclusive line span from parsed job names and source lines."""
    document = yaml.safe_load(text)
    assert isinstance(document, dict), "the workflow is not a mapping"
    jobs = document.get("jobs")
    assert isinstance(jobs, dict) and jobs, "the workflow declares no jobs"
    lines = text.splitlines()
    starts: dict[str, int] = {}
    for name in jobs:
        needle = f"  {name}:"
        hits = [number for number, line in enumerate(lines, 1) if line == needle]
        assert len(hits) == 1, f"job {name!r} matched {len(hits)} lines"
        starts[str(name)] = hits[0]
    ordered = sorted((start, name) for name, start in starts.items())
    spans: dict[str, tuple[int, int]] = {}
    for index, (start, name) in enumerate(ordered):
        end = ordered[index + 1][0] - 1 if index + 1 < len(ordered) else len(lines)
        while end > start and not lines[end - 1].strip():
            end -= 1
        spans[name] = (start, end)
    return spans


def job_spans(path: Path) -> dict[str, tuple[int, int]]:
    """Derived job spans from one workflow file on disk."""
    return job_spans_from_text(read_file_text(path))


def live_job_spans() -> dict[str, dict[str, tuple[int, int]]]:
    """Derived job spans for both workflows the rehearsal spec cites."""
    return {
        "release.yml": job_spans(RELEASE_WORKFLOW_PATH),
        "released.yml": job_spans(RELEASED_WORKFLOW_PATH),
    }


def doc_citations(text: str) -> list[tuple[int, str, int, int | None]]:
    """Every workflow line/range citation in a document, in source order."""
    found: list[tuple[int, str, int, int | None]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        for needle in ("released.yml:", "release.yml:"):
            cursor = 0
            while True:
                hit = raw.find(needle, cursor)
                if hit < 0:
                    break
                pos = hit + len(needle)
                start = pos
                while pos < len(raw) and raw[pos].isdigit():
                    pos += 1
                if pos == start:
                    cursor = pos
                    continue
                first = int(raw[start:pos])
                second: int | None = None
                if pos < len(raw) and raw[pos] == "-":
                    pos += 1
                    tail = pos
                    while pos < len(raw) and raw[pos].isdigit():
                        pos += 1
                    if pos > tail:
                        second = int(raw[tail:pos])
                found.append((lineno, needle.removesuffix(":"), first, second))
                cursor = pos
    return found


def stale_citation_offenders(
    spec_text: str, spans_by_file: dict[str, dict[str, tuple[int, int]]]
) -> list[str]:
    """Every citation whose line/range is not inside a live derived job span."""
    offenders: list[str] = []
    for lineno, filename, first, second in doc_citations(spec_text):
        spans = spans_by_file.get(filename)
        if spans is None:
            continue
        if second is not None:
            if (first, second) not in spans.values():
                live = ", ".join(f"{name} {a}-{b}" for name, (a, b) in sorted(spans.items()))
                offenders.append(
                    f"docs/REHEARSAL-SPEC.md:{lineno}: {filename}:{first}-{second} "
                    f"is not a live job span ({live})"
                )
        elif not any(a <= first <= b for a, b in spans.values()):
            offenders.append(f"docs/REHEARSAL-SPEC.md:{lineno}: {filename}:{first} is outside every job")
    return offenders


def sbom_wording_offenders(spec: str, filename: str, artifact: str) -> list[str]:
    """The first-platform SBOM sentence must name the derived filename and artifact."""
    lines = [line for line in spec.splitlines() if "first platform" in line]
    if len(lines) != 1:
        return [f"docs/REHEARSAL-SPEC.md: expected one first-platform SBOM sentence, found {len(lines)}"]
    line = lines[0]
    offenders: list[str] = []
    if filename not in line:
        offenders.append(f"docs/REHEARSAL-SPEC.md: first-platform SBOM omits derived filename {filename}")
    if artifact not in line:
        offenders.append(f"docs/REHEARSAL-SPEC.md: first-platform SBOM omits derived artifact {artifact}")
    if "PLATFORMS[0]" not in line:
        offenders.append("docs/REHEARSAL-SPEC.md: first-platform SBOM omits PLATFORMS[0]")
    return offenders


def derived_exit_codes(relatives: tuple[str, ...]) -> set[int]:
    """Exit codes a script family can emit, read from sys.exit literals and main returns."""
    codes: set[int] = set()
    for relative in relatives:
        tree = ast.parse(read_file_text(REPO_ROOT / relative))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "exit":
                    call_value = node.args[0]
                    if isinstance(call_value, ast.Constant) and isinstance(call_value.value, int):
                        codes.add(call_value.value)
            elif isinstance(node, ast.Return):
                return_value = node.value
                if isinstance(return_value, ast.Constant) and isinstance(return_value.value, int):
                    codes.add(return_value.value)
    return codes


def documented_exit_codes(line: str) -> set[int]:
    """The leading code number of each semicolon-separated ``Exit codes:`` segment."""
    codes: set[int] = set()
    body = line.removeprefix("Exit codes:").strip()
    for segment in body.split(";"):
        digits = ""
        for char in segment.strip():
            if char.isdigit():
                digits += char
            else:
                break
        if digits:
            codes.add(int(digits))
    return codes


def exit_code_offenders(
    spec: str, rows: tuple[tuple[str, tuple[str, ...], str], ...] = EXIT_CODE_ROWS
) -> list[str]:
    """Every documented exit-code row must match derived codes and its exact sentence."""
    lines = spec.splitlines()
    offenders: list[str] = []
    for name_line, relatives, expected in rows:
        starts = [index for index, line in enumerate(lines) if line == name_line]
        if len(starts) != 1:
            offenders.append(f"docs/REHEARSAL-SPEC.md: expected one section for {name_line}")
            continue
        exit_lines = [line for line in lines[starts[0] + 1 :] if line.startswith("Exit codes:")]
        if not exit_lines:
            offenders.append(f"docs/REHEARSAL-SPEC.md: {name_line} has no Exit codes line")
            continue
        line = exit_lines[0]
        derived = derived_exit_codes(relatives)
        documented = documented_exit_codes(line)
        if documented != derived:
            offenders.append(
                f"{name_line}: documented exit codes {sorted(documented)} != derived {sorted(derived)}"
            )
        if line != expected:
            offenders.append(f"{name_line}: exit-code sentence drifted: {line}")
    return offenders
