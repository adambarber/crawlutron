"""Every knob .env.example documents is read somewhere, and every value it shows is the code's default."""

from __future__ import annotations

import ast
from functools import cache

from scripts.env_knob_walk import default_site_index, reader_knob_names
from tests._walk_primitives import SCAN_ROOTS, python_files_under, string_constants
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import canonical_tree
from tests.invariants._env_knobs import _consumed_knobs, documented_env_values


#: The .env.example lines that document a live knob (not commented-out examples).
def _documented_env() -> dict[str, str]:
    return documented_env_values((REPO_ROOT / ".env.example").read_text(encoding="utf-8"))


@cache
def _app_and_scripts_sources() -> list[tuple[str, ast.Module]]:
    """(relative path, tree) for every source the env-documentation sweeps read."""
    found: list[tuple[str, ast.Module]] = []
    for base in SCAN_ROOTS:
        for path in python_files_under(base):
            found.append((path.relative_to(REPO_ROOT).as_posix(), canonical_tree(path)))
    return found


def _default_site_index() -> dict[str, tuple[tuple[str, int, object], ...]]:
    """Every knob's literal default read sites, through the one shared walk."""
    return default_site_index(REPO_ROOT, roots=tuple(REPO_ROOT / root for root in SCAN_ROOTS))


def _code_default_sites(
    knob: str, index: dict[str, tuple[tuple[str, int, object], ...]] | None = None
) -> list[tuple[str, int, object]]:
    """Every (file, line, default) where crawlutron/ or scripts/ reads ``knob`` with a literal default."""
    sites = _default_site_index() if index is None else index
    return list(sites.get(knob, ()))


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _value_matches(raw: str, default: object) -> bool:
    if isinstance(default, bool):
        return _parse_bool(raw) == default
    if isinstance(default, (int, float)):
        try:
            return type(default)(raw) == default
        except (ValueError, TypeError):
            return False
    if isinstance(default, (str, bytes)):
        return raw == default
    return False


def _dead_documented_knobs() -> list[str]:
    """Documented knobs no crawlutron/ or scripts/ module even mentions."""
    documented = set(_documented_env())
    mentioned: set[str] = set()
    for _relative, tree in _app_and_scripts_sources():
        mentioned.update(value for _line, value in string_constants(tree) if value in documented)
    return sorted(documented - mentioned)


def _reader_names_in_calls(tree: ast.Module) -> set[str]:
    """Every knob name passed in a reader call's positional arguments in this tree."""
    return set(reader_knob_names(tree))


def _script_consumed_undocumented() -> list[str]:
    """Knobs scripts/ reads through a reader that .env.example does not document."""
    documented = set(_documented_env())
    found: set[str] = set()
    for relative, tree in _app_and_scripts_sources():
        if relative.startswith("scripts/"):
            found |= _reader_names_in_calls(tree)
    return sorted(name for name in found if name not in documented and name.startswith("CRAWLUTRON_"))


def _value_drift_offenders() -> list[str]:
    """Documented values disagreeing with the code default at every read site. Test files ride the
    sweep for name-coverage walks only: a suite-harness env face (conftest's scratch cache dir) is
    not a knob default, so drift checks read production and scripts/ sites alone.
    """
    offenders: list[str] = []
    index = _default_site_index()
    for knob, raw in sorted(_documented_env().items()):
        for relative, line, default in _code_default_sites(knob, index):
            if "tests/" not in relative and not _value_matches(raw, default):
                offenders.append(
                    f"{knob}={raw} in .env.example but {relative}:{line} defaults to {default!r}"
                )
    return offenders


def test_every_documented_env_knob_is_read():
    assert not (dead := _dead_documented_knobs()), (
        "documented knobs nothing reads (a dead operator control): " + ", ".join(dead)
    )
    assert not (undocumented := _script_consumed_undocumented()), (
        "knobs scripts/ reads but .env.example never documents: " + ", ".join(undocumented)
    )
    # The name-coverage walk must still find real consumers, or an empty .env.example goes green.
    assert _consumed_knobs(), "the consumer walk stopped finding real knob reads"


def test_documented_env_values_match_code_defaults():
    assert not (drift := _value_drift_offenders()), (
        ".env.example values disagree with the code defaults:\n  " + "\n  ".join(drift)
    )


def test_documented_env_values_parser_handles_comments_malformed_quoted():
    """The finite ``=``-split parser skips comments, malformed lines and invalid suffixes.

    Kills M-env-suffix-guard, M-env-empty-suffix and M-env-suffix-charset.
    """
    text = (
        "# a comment line with CRAWLUTRON_COMMENTED=ignored\n"
        "# another comment\n"
        "CRAWLUTRON_REAL=plain\n"
        'CRAWLUTRON_QUOTED="hello world"\n'
        "CRAWLUTRON_MALFORMED\n"
        "not_a_knob=ignored\n"
        "CRAWLUTRON_=empty suffix\n"
        "CRAWLUTRON_BAD-NAME=hyphen\n"
        "CRAWLUTRON_lower=lowercase\n"
        "CRAWLUTRON_SPACED =space before equals\n"
        "  CRAWLUTRON_SPACED= spaced value  \n"
    )
    values = documented_env_values(text)
    assert values == {
        "CRAWLUTRON_REAL": "plain",
        "CRAWLUTRON_QUOTED": '"hello world"',
        "CRAWLUTRON_SPACED": "spaced value",
    }
    assert "CRAWLUTRON_COMMENTED" not in values
    assert "CRAWLUTRON_MALFORMED" not in values
    assert "not_a_knob" not in values
    assert "CRAWLUTRON_" not in values
    assert "CRAWLUTRON_BAD-NAME" not in values
    assert "CRAWLUTRON_lower" not in values
    assert "CRAWLUTRON_SPACED " not in values
