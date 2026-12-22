"""The documentation index links every published ledger document by a live relative target."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

import pytest

from scripts.site.placement import rows, summary_line, tracked_documents
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

PUBLISHED = "published"
INTERNAL = "internal"
_INDEX = "docs/README.md"
_EMPTY = f"{_INDEX}: documentation index is empty"


@dataclass(frozen=True)
class _Link:
    """One inline markdown link found by the finite scanner."""

    line: int
    label: str
    target: str


def _code_span_end(line: str, start: int) -> int:
    """Index after the code span opening at ``start``, or line end when unclosed."""
    run = 0
    while start + run < len(line) and line[start + run] == "`":
        run += 1
    marker = "`" * run
    close = line.find(marker, start + run)
    return len(line) if close < 0 else close + run


def _is_malformed_target(target: str) -> bool:
    """Whether a parenthesized link target is empty or carries whitespace or backticks."""
    candidate = target.strip()
    if not candidate or "`" in candidate:
        return True
    return any(char.isspace() for char in candidate)


def _fence_opening(stripped: str) -> tuple[str, int] | None:
    """The fence character and run length when a line starts a ``` or ~~~ fence."""
    if not stripped or stripped[0] not in ("`", "~"):
        return None
    fence_char = stripped[0]
    run = 0
    while run < len(stripped) and stripped[run] == fence_char:
        run += 1
    return (fence_char, run) if run >= 3 else None


def _scan_line(line: str, line_number: int) -> tuple[list[_Link], list[tuple[int, str]]]:
    """Scan one non-fence line for inline links, skipping images and code spans."""
    links: list[_Link] = []
    problems: list[tuple[int, str]] = []
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\":
            index += 2
            continue
        if char == "`":
            index = _code_span_end(line, index)
            continue
        if char == "!" and index + 1 < len(line) and line[index + 1] == "[":
            close = line.find("]", index + 2)
            if close >= 0 and close + 1 < len(line) and line[close + 1] == "(":
                end = line.find(")", close + 2)
                if end < 0:
                    problems.append((line_number, "unclosed inline link"))
                    break
                index = end + 1
                continue
        if char != "[":
            index += 1
            continue
        close = line.find("]", index + 1)
        if close < 0 or close + 1 >= len(line) or line[close + 1] != "(":
            index += 1
            continue
        end = line.find(")", close + 2)
        if end < 0:
            problems.append((line_number, "unclosed inline link"))
            break
        target = line[close + 2 : end]
        if _is_malformed_target(target):
            problems.append((line_number, "malformed inline link"))
        else:
            links.append(_Link(line_number, line[index + 1 : close], target))
        index = end + 1
    return links, problems


def _parse_inline_links(text: str) -> tuple[list[_Link], list[tuple[int, str]]]:
    """Scan inline links with a finite character walk; code spans, images, and fences are skipped."""
    links: list[_Link] = []
    problems: list[tuple[int, str]] = []
    fence: tuple[str, int] | None = None
    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        opening = _fence_opening(stripped)
        if fence is not None:
            if opening is not None and opening[0] == fence[0] and opening[1] >= fence[1]:
                fence = None
            continue
        if opening is not None:
            fence = opening
            continue
        line_links, line_problems = _scan_line(line, line_number)
        links.extend(line_links)
        problems.extend(line_problems)
    return links, problems


def _is_quiet_external(target: str) -> bool:
    """Whether a link target is an allowed absolute URL, mail address, or anchor."""
    lowered = target.lower()
    return lowered.startswith(("http://", "https://", "mailto:", "//")) or lowered.startswith("#")


def _has_foreign_scheme(target: str) -> bool:
    """Whether a target names an explicit scheme other than http(s) or mailto."""
    return "://" in target and not target.lower().startswith(("http://", "https://", "//"))


def _strip_fragment(target: str) -> str:
    """The path part of a link target before any fragment or query."""
    for separator in ("#", "?"):
        position = target.find(separator)
        if position >= 0:
            target = target[:position]
    return target


def _resolve_from_docs(target: str) -> str | None:
    """Resolve a docs-relative or root-absolute link to a repo path, or None on escape."""
    parts = [] if target.startswith("/") else ["docs"]
    for part in target.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(part)
    return "/".join(parts)


def _index_offenders(
    text: str,
    ledger_rows: Sequence[Mapping[str, str]],
    tracked: Collection[str],
) -> list[str]:
    """Every link defect in the index plus every published document it fails to link."""
    if not text.strip():
        return [_EMPTY]
    published = {row["path"] for row in ledger_rows if row["status"] == PUBLISHED}
    internal = {row["path"] for row in ledger_rows if row["status"] == INTERNAL}
    tracked_paths = frozenset(tracked)
    links, problems = _parse_inline_links(text)
    offenders = [f"{_INDEX}:{line}: {message}" for line, message in problems]
    linked: set[str] = set()
    for link in links:
        if _is_quiet_external(link.target):
            continue
        if _has_foreign_scheme(link.target):
            offenders.append(f"{_INDEX}:{link.line}: unsupported link scheme: {link.target}")
            continue
        path = _strip_fragment(link.target)
        if not path:
            continue
        if path.endswith("/"):
            offenders.append(f"{_INDEX}:{link.line}: non-file link target: {link.target}")
            continue
        resolved = _resolve_from_docs(path)
        if resolved is None:
            offenders.append(
                f"{_INDEX}:{link.line}: path traversal escapes the repository root: {link.target}"
            )
            continue
        if resolved in internal:
            offenders.append(
                f"{_INDEX}:{link.line}: link target {resolved} is internal in docs/retirement-ledger.toml"
            )
            continue
        if resolved not in published or resolved not in tracked_paths:
            offenders.append(f"{_INDEX}:{link.line}: dead link target {resolved}")
            continue
        linked.add(resolved)
    for missing in sorted(published - {_INDEX} - linked):
        offenders.append(f"{_INDEX}: published document is not linked: {missing}")
    return offenders


def _row(path: str, status: str) -> dict[str, str]:
    return {"path": path, "status": status}


_SYNTHETIC_ROWS = (
    _row("README.md", PUBLISHED),
    _row("docs/README.md", PUBLISHED),
    _row("docs/guide.md", PUBLISHED),
    _row("docs/testing.md", PUBLISHED),
    _row("docs/internal.md", INTERNAL),
)
_SYNTHETIC_TRACKED = frozenset(row["path"] for row in _SYNTHETIC_ROWS)
_VALID_INDEX = "# Index\n\n- [Guide](guide.md)\n- [Testing](testing.md)\n- [README](../README.md)\n"
_FENCE_GHOST = f"{_INDEX}:7: dead link target docs/ghost.md"
_FENCE_AFTER = f"{_INDEX}:9: dead link target docs/after.md"


def _live_index_text() -> str:
    return read_file_text(REPO_ROOT / _INDEX)


def test_live_docs_index_links_every_published_ledger_document() -> None:
    """The real index is clean against the real ledger and tracked tree."""
    full_rows = rows()
    published = {row["path"] for row in full_rows if row["status"] == PUBLISHED}
    assert _INDEX in published
    assert len(published) > 1
    assert _index_offenders(_live_index_text(), full_rows, tracked_documents()) == []


def test_live_ledger_promotes_the_index_and_audience_documents() -> None:
    """The derived census and every promoted row carry the expected audience."""
    statuses = {row["path"]: row["status"] for row in rows()}
    promoted = (
        "docs/README.md",
        "SUPPORT.md",
        "CODE_OF_CONDUCT.md",
        "GOVERNANCE.md",
        "FUNDING.md",
        "docs/references/crawlutron-manual-test-plan.md",
    )
    for path in promoted:
        assert statuses[path] == PUBLISHED, path
    assert statuses["docs/architecture-governance.md"] == INTERNAL
    assert summary_line() == "# 70 tracked markdown documents: 29 published, 41 internal."


def test_valid_index_is_quiet() -> None:
    """Valid relative links, a parent-relative link, and duplicates are all quiet."""
    assert _index_offenders(_VALID_INDEX, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == []


def test_a_missing_published_link_is_named() -> None:
    """Dropping a published link reds with the unlinked ledger path."""
    text = _VALID_INDEX.replace("- [Guide](guide.md)\n", "", 1)
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}: published document is not linked: docs/guide.md"
    ]


def test_a_dead_target_is_named_with_its_resolved_path() -> None:
    """A relative target with no ledger row reds as a dead link target."""
    text = _VALID_INDEX + "- [Ghost](ghost.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:6: dead link target docs/ghost.md"
    ]


def test_a_root_relative_shortcut_resolves_under_docs() -> None:
    """Writing docs/testing.md inside docs/ resolves to the dead path docs/docs/testing.md."""
    text = _VALID_INDEX.replace("(testing.md)", "(docs/testing.md)", 1)
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:4: dead link target docs/docs/testing.md",
        f"{_INDEX}: published document is not linked: docs/testing.md",
    ]


def test_a_leading_slash_resolves_from_the_repo_root() -> None:
    """Leading-slash /testing.md is dead repo-root testing.md; /README.md is valid."""
    dead = _VALID_INDEX.replace("(testing.md)", "(/testing.md)", 1)
    assert _index_offenders(dead, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:4: dead link target testing.md",
        f"{_INDEX}: published document is not linked: docs/testing.md",
    ]
    root_valid = _VALID_INDEX.replace("(../README.md)", "(/README.md)", 1)
    assert _index_offenders(root_valid, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == []


def test_a_trailing_slash_is_a_non_file_target() -> None:
    """A directory-shaped target gets its own non-file refusal, not traversal wording."""
    text = _VALID_INDEX.replace("(testing.md)", "(testing.md/)", 1)
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:4: non-file link target: testing.md/",
        f"{_INDEX}: published document is not linked: docs/testing.md",
    ]


def test_an_image_embed_does_not_satisfy_a_published_link() -> None:
    """An image-only embed is skipped; an escaped bang leaves a real link quiet."""
    image_only = _VALID_INDEX.replace("- [Guide](guide.md)", "- ![Test](guide.md)", 1)
    assert _index_offenders(image_only, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}: published document is not linked: docs/guide.md"
    ]
    escaped = _VALID_INDEX.replace("- [Guide](guide.md)", "- \\![Guide](guide.md)", 1)
    assert _index_offenders(escaped, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == []


def test_a_tilde_fence_hides_link_like_text() -> None:
    """Link-shaped text inside a ~~~ fence is ignored beside the ``` fence form."""
    text = _VALID_INDEX + "~~~\n- [Ghost](ghost.md)\n~~~\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == []


def test_a_mismatched_fence_close_does_not_close_and_scanning_resumes() -> None:
    """An inner ~~~ cannot close a ``` fence; the post-fence link is still scanned."""
    text = _VALID_INDEX + "```\n~~~\n- [Ghost](ghost.md)\n```\n- [After](after.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:10: dead link target docs/after.md"
    ]


def test_an_outer_longer_fence_is_not_closed_by_a_shorter_run() -> None:
    """A four-backtick fence keeps a three-backtick line and its link hidden."""
    text = _VALID_INDEX + "````\n```\n- [Ghost](ghost.md)\n````\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == []


def test_a_backtick_fence_hides_a_link_until_it_closes() -> None:
    """A backtick fence hides its ghost link and the post-fence link is flagged."""
    text = _VALID_INDEX + "```\n- [Ghost](ghost.md)\n```\n- [After](after.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [_FENCE_AFTER]


@pytest.mark.parametrize("opener", ("`", "``"), ids=("one-backtick", "two-backticks"))
def test_a_short_backtick_run_does_not_open_a_fence(opener: str) -> None:
    """One- or two-backtick lines are plain text; both surrounding dead links red."""
    text = _VALID_INDEX + f"{opener}\n- [Ghost](ghost.md)\n{opener}\n- [After](after.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [_FENCE_GHOST, _FENCE_AFTER]


def test_a_longer_closing_run_closes_a_shorter_opening_fence() -> None:
    """A four-backtick close closes a three-backtick opening fence and scanning resumes."""
    text = _VALID_INDEX + "```\n- [Ghost](ghost.md)\n````\n- [After](after.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [_FENCE_AFTER]


def _fence_matrix_expected(open_run: int, close_run: int, *, match: bool) -> list[str]:
    """Exact offenders for one opener/closer pair against the stable ghost and after lines.

    Runs under three do not open; a 3+ closer after a short opener opens its own fence.
    """
    if open_run < 3:
        return [_FENCE_GHOST, _FENCE_AFTER] if close_run < 3 else [_FENCE_GHOST]
    return [_FENCE_AFTER] if match and close_run >= open_run else []


@pytest.mark.parametrize(
    ("fence_char", "open_run", "relation", "match"),
    [
        (char, run, relation, match)
        for char in ("`", "~")
        for run in (1, 2, 3, 4)
        for relation in ("same", "longer", "shorter")
        for match in (True, False)
        if (run, relation) != (1, "shorter")
    ],
)
def test_fence_open_and_close_matrix(fence_char: str, open_run: int, relation: str, match: bool) -> None:
    """The full opener/closer run matrix over both fence chars pins exact offender lists."""
    close_run = open_run + {"same": 0, "longer": 1, "shorter": -1}[relation]
    close_char = fence_char if match else ("~" if fence_char == "`" else "`")
    text = (
        _VALID_INDEX
        + f"{fence_char * open_run}\n- [Ghost](ghost.md)\n"
        + f"{close_char * close_run}\n- [After](after.md)\n"
    )
    expected = _fence_matrix_expected(open_run, close_run, match=match)
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == expected


def test_a_foreign_scheme_fails_closed() -> None:
    """A relative-looking ftp:// target is refused rather than skipped as external."""
    text = _VALID_INDEX + "- [Ftp](ftp://testing.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:6: unsupported link scheme: ftp://testing.md"
    ]


def test_an_internal_ledger_target_reds_with_its_status() -> None:
    """A link to an internal ledger document names the internal status."""
    text = _VALID_INDEX + "- [Internal](internal.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:6: link target docs/internal.md is internal in docs/retirement-ledger.toml"
    ]


def test_malformed_and_unclosed_links_red_distinctly_from_dead_targets() -> None:
    """Bad link grammar carries its own message instead of the dead-target wording."""
    unclosed = _VALID_INDEX.replace("(guide.md)", "(guide.md", 1)
    malformed = _VALID_INDEX.replace("(guide.md)", "(guide.md extra)", 1)
    assert _index_offenders(unclosed, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:3: unclosed inline link",
        f"{_INDEX}: published document is not linked: docs/guide.md",
    ]
    assert _index_offenders(malformed, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:3: malformed inline link",
        f"{_INDEX}: published document is not linked: docs/guide.md",
    ]


def test_path_traversal_escaping_the_repository_reds() -> None:
    """A ../ chain past the repository root is refused before it resolves to any path."""
    text = _VALID_INDEX + "- [Outside](../../outside.md)\n"
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:6: path traversal escapes the repository root: ../../outside.md"
    ]


def test_external_urls_anchors_and_duplicate_links_are_quiet() -> None:
    """Absolute URLs, fragment-only anchors, fragments on files, and repeats stay quiet."""
    text = (
        _VALID_INDEX
        + "- [Guide again](guide.md)\n"
        + "- [README again](../README.md)\n"
        + "- [Guide section](guide.md#details)\n"
        + "- [External](https://example.com/page)\n"
        + "- [Anchor](#start-here)\n"
        + "- [Mail](mailto:test@example.com)\n"
    )
    assert _index_offenders(text, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == []


def test_backticked_targets_do_not_count_as_links() -> None:
    """Backticked paths and links inside code spans are not links and leave the doc unlinked."""
    backticked = _VALID_INDEX.replace("- [Guide](guide.md)", "- `guide.md`", 1)
    code_wrapped = _VALID_INDEX.replace("- [Guide](guide.md)", "- `[Guide](guide.md)`", 1)
    expected = [f"{_INDEX}: published document is not linked: docs/guide.md"]
    assert _index_offenders(backticked, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == expected
    assert _index_offenders(code_wrapped, _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == expected


def test_ledger_status_changes_drive_the_verdicts() -> None:
    """Demoting a linked document reds internal; promoting an unlinked document reds missing."""
    demoted = tuple(
        _row("docs/guide.md", INTERNAL) if row["path"] == "docs/guide.md" else row for row in _SYNTHETIC_ROWS
    )
    assert _index_offenders(_VALID_INDEX, demoted, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}:3: link target docs/guide.md is internal in docs/retirement-ledger.toml"
    ]
    promoted = tuple(
        _row("docs/internal.md", PUBLISHED) if row["path"] == "docs/internal.md" else row
        for row in _SYNTHETIC_ROWS
    )
    assert _index_offenders(_VALID_INDEX, promoted, _SYNTHETIC_TRACKED) == [
        f"{_INDEX}: published document is not linked: docs/internal.md"
    ]


def test_an_empty_index_is_refused() -> None:
    """An empty or whitespace-only index is refused by its own verdict."""
    assert _index_offenders("", _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [_EMPTY]
    assert _index_offenders(" \n\n", _SYNTHETIC_ROWS, _SYNTHETIC_TRACKED) == [_EMPTY]
