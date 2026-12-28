"""Derived workflow and script facts for the release rehearsal-spec claims."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

import yaml

from tests._ci_contract import RELEASE_WORKFLOW_PATH, RELEASED_WORKFLOW_PATH
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

REHEARSAL_SPEC = REPO_ROOT / "docs" / "REHEARSAL-SPEC.md"
EMIT_ROSTER_PATH = "scripts/release/emit_roster.py"
EMIT_ROSTER_WRITES = 3

EXIT_CODE_ROWS = (
    (
        "Name: scripts/release/image.py",
        ("scripts/release/image.py", "scripts/release/image_smoke.py", "scripts/release/_common.py"),
        "Exit codes: 0 success (smoke passed, pushed, published-manifest identity proved) or a no-op "
        "when `NATIVE_VERSION` is empty; 2 env/version or output error; 3 build, smoke, SBOM or stage "
        "failure; 4 checkout-tag mismatch, push, manifest/digest-read failure, or published-manifest "
        "digest-chain mismatch.",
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


@dataclass(frozen=True)
class ScriptCitation:
    """One backticked script line or line-range citation from a document."""

    line: int
    path: str
    first: int
    last: int | None


def _parse_script_citation(content: str) -> tuple[str, int, int | None] | None:
    """Parse one backticked span as a ``path.py:N`` or ``path.py:N-M`` citation."""
    if not content or any(char in " \t`" for char in content):
        return None
    marker = ".py:"
    index = content.rfind(marker)
    if index <= 0:
        return None
    path = content[: index + len(".py")]
    tail = content[index + len(marker) :]
    first_text, separator, last_text = tail.partition("-")
    if not first_text.isascii() or not first_text.isdigit():
        return None
    if separator:
        if not last_text or not last_text.isascii() or not last_text.isdigit():
            return None
        return path, int(first_text), int(last_text)
    return path, int(first_text), None


def script_citations(text: str) -> list[ScriptCitation]:
    """Every backticked ``.py`` line or range citation in a document, in source order."""
    found: list[ScriptCitation] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        start = 0
        while True:
            opening = line.find("`", start)
            if opening < 0:
                break
            closing = line.find("`", opening + 1)
            if closing < 0:
                break
            parsed = _parse_script_citation(line[opening + 1 : closing])
            if parsed is not None:
                path, first, last = parsed
                found.append(ScriptCitation(line_number, path, first, last))
            start = closing + 1
    return found


def emit_roster_write_span(source: str) -> tuple[int, int]:
    """Derive the line span of the three out.write calls in the github_output with-block."""
    tree = ast.parse(source)
    writes: list[ast.Call] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.With):
            continue
        for item in node.items:
            context = item.context_expr
            target = item.optional_vars
            if not isinstance(target, ast.Name) or target.id != "out":
                continue
            if not (
                isinstance(context, ast.Call)
                and isinstance(context.func, ast.Name)
                and context.func.id == "open"
                and context.args
                and isinstance(context.args[0], ast.Name)
                and context.args[0].id == "github_output"
            ):
                continue
            writes.extend(
                inner
                for inner in ast.walk(node)
                if isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Attribute)
                and inner.func.attr == "write"
                and isinstance(inner.func.value, ast.Name)
                and inner.func.value.id == "out"
            )
    if len(writes) != EMIT_ROSTER_WRITES:
        raise ValueError(
            f"{EMIT_ROSTER_PATH}: expected {EMIT_ROSTER_WRITES} out.write calls in the "
            f"github_output with-block, found {len(writes)}"
        )
    first = min(call.lineno for call in writes)
    last = max(call.end_lineno if call.end_lineno is not None else call.lineno for call in writes)
    return first, last


def _derived_script_spans(root: Path) -> dict[str, tuple[int, int]]:
    """Every cited script whose span is derived from its AST."""
    return {EMIT_ROSTER_PATH: emit_roster_write_span(read_file_text(root / EMIT_ROSTER_PATH))}


def script_citation_offenders(
    text: str,
    root: Path = REPO_ROOT,
    derived_spans: dict[str, tuple[int, int]] | None = None,
    label: str = "docs/REHEARSAL-SPEC.md",
) -> list[str]:
    """Every script citation whose path, bounds or derived write span disagrees with the tree."""
    spans = _derived_script_spans(root) if derived_spans is None else derived_spans
    offenders: list[str] = []
    for citation in script_citations(text):
        target = root / citation.path
        if not target.is_file():
            offenders.append(f"{label}:{citation.line}: {citation.path} does not exist")
            continue
        line_count = len(read_file_text(target).splitlines())
        last = citation.last if citation.last is not None else citation.first
        cited = f"{citation.path}:{citation.first}"
        if citation.last is not None:
            cited += f"-{citation.last}"
        if citation.first < 1 or last < citation.first or last > line_count:
            offenders.append(f"{label}:{citation.line}: {cited} is outside the file bounds 1-{line_count}")
            continue
        derived = spans.get(citation.path)
        if derived is not None and (citation.first, last) != derived:
            offenders.append(
                f"{label}:{citation.line}: {cited} is not the derived write span {derived[0]}-{derived[1]}"
            )
    return offenders
