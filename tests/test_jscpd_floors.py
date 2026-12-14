"""One floor per root; thin scans, lax floors and unowned configs fail."""

from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

import pytest

from scripts import _jscpd_pair_resolution as res
from scripts import jscpd_gate as gate
from scripts.walk_primitives import read_file_text
from tests._jscpd_gate_helpers import (
    _CONFIGURED_MIN_LINES,
    _CONFIGURED_MIN_TOKENS,
    _GATE_ARGV,
    _args,
    _args_for,
    _duplicate,
    _roots_of,
    _run_against_empty_tree,
    _stub_report,
    scan_run_stub,
    stub_resolver_probe,
)
from utils.paths import python_bearing_roots


def test_the_test_suite_reads_the_floor_the_hook_runs() -> None:
    """The argv these tests gate on is the hook's own floor, not a copy of it."""
    argv = _GATE_ARGV
    assert (argv[argv.index("--min-lines") + 1], argv[argv.index("--min-tokens") + 1]) == (
        str(_CONFIGURED_MIN_LINES),
        str(_CONFIGURED_MIN_TOKENS),
    )
    assert _args_for().min_tokens == _CONFIGURED_MIN_TOKENS


def test_the_jscpd_gate_helpers_live_in_the_helper_namespace() -> None:
    """A test_* file with zero tests is a lie; the gate helpers are _-prefixed.

    This suite reads its fixtures off ``tests/_jscpd_gate_helpers.py`` (above);
    that file must itself define no collectible test.
    """
    helper = Path(__file__).resolve().parent / "_jscpd_gate_helpers.py"
    tree = ast.parse(helper.read_text(encoding="utf-8"))
    test_defs = [
        n.name
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("test")
    ]
    assert test_defs == [], f"a helper file must not also define test_* defs: {test_defs}"


def test_a_laxer_floor_is_refused_because_it_cannot_report_the_truth() -> None:
    """A run handed a looser floor than the hook enforces fails, naming the run's numbers."""
    laxer = _args_for(
        min_lines=_CONFIGURED_MIN_LINES + 1,
        min_tokens=_CONFIGURED_MIN_TOKENS + 1,
        threshold=100.0,
    )
    with pytest.raises(ValueError, match="laxer than the enforced floor") as exc:
        gate._require_configured_floor(laxer)
    message = str(exc.value)
    assert "100.0%" in message, "the refusal must name the RUN's threshold, not the floor's"
    assert f"{_CONFIGURED_MIN_LINES + 1} lines" in message
    assert f"{_CONFIGURED_MIN_TOKENS + 1} tokens" in message


def test_the_enforced_floor_and_a_stricter_one_are_both_accepted() -> None:
    """The floor itself, and anything below it, are legitimate runs."""
    gate._require_configured_floor(_args_for())
    gate._require_configured_floor(
        _args_for(min_lines=_CONFIGURED_MIN_LINES, min_tokens=_CONFIGURED_MIN_TOKENS - 1)
    )


def test_a_floor_the_hook_does_not_state_is_unreadable_rather_than_defaulted(monkeypatch, tmp_path) -> None:
    """Bites: a hook entry missing a threshold raises instead of reading as one."""
    stripped = (tmp_path / "config.yaml").write_text(
        gate.PRECOMMIT_CONFIG_PATH.read_text(encoding="utf-8").replace(
            f"--min-tokens {_CONFIGURED_MIN_TOKENS}",
            "",
        ),
        encoding="utf-8",
    )
    assert "--min-tokens" not in (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert stripped
    monkeypatch.setattr(res, "PRECOMMIT_CONFIG_PATH", tmp_path / "config.yaml")
    with pytest.raises(ValueError, match="declares no --min-tokens"):
        gate.configured_floor()


def test_fail_on_empty_is_no_longer_a_required_cli_flag(monkeypatch, capsys) -> None:
    """Bites: the gate runs with argv carrying no --fail-on-empty at all.

    The flag was required and read by nothing, so it was deleted as dead gate
    machinery; the gate still fails closed.
    """
    commands = _stub_report(monkeypatch, [])
    monkeypatch.setattr(sys, "argv", _GATE_ARGV)
    assert "--fail-on-empty" not in _GATE_ARGV
    assert gate.main() == 0
    assert commands, "the gate really ran, it did not no-op"
    for command in commands:
        assert "--fail-on-empty" in command, "a fail-closed gate keeps the flag on the jscpd command"


def test_source_floor_fails_on_thin_scan(monkeypatch, capsys) -> None:
    """An aggregate below MIN_SOURCES is refused: the gate names the thin scan.

    A whole-repo report under the 200-source floor cannot be a real scan of the
    tree, so the gate refuses it rather than ceding a clean.
    """
    _stub_report(monkeypatch, [], sources=30)

    assert gate._run(_args()) == 1
    assert "analyzed only 30 sources" in capsys.readouterr().err, "the thin scan must be named"


def test_a_declared_row_that_hides_nothing_is_refused(monkeypatch, capsys) -> None:
    """Bites: a row whose glob no longer hides a declared root reds the gate by name.

    ``tests/**`` hiding nothing is exactly the shape a stale exemption wears: the
    gate would still claim its scope while the row excluded nothing at all.
    """
    _stub_report(monkeypatch, [], sources=200, hidden={"tests/**": 0})

    assert gate._run(_args()) == 1
    refused = capsys.readouterr().err
    assert "'tests/**'" in refused, "the refusal must name the stale row's own glob"
    assert "hides 0 source(s), below its pinned minimum" in refused


def test_a_cache_row_that_hides_source_is_refused_by_name(monkeypatch, capsys) -> None:
    """Bites the pin-0 exemption: a cache row is a scope claim too, so one that hides
    real sources must be named, never read as 'hidden by no declared row'."""
    _stub_report(monkeypatch, [], sources=200, hidden={"**/__pycache__/**": 3})

    assert gate._run(_args()) == 1
    refused = capsys.readouterr().err
    assert "'**/__pycache__/**'" in refused, refused
    assert "pinning a minimum of 0" in refused


def test_a_source_no_row_declares_is_refused_by_the_gate(monkeypatch, capsys) -> None:
    """Bites: hiding the ignore list does not declare reds the gate, naming the count."""
    _stub_report(monkeypatch, [], sources=200, extra=7)

    assert gate._run(_args()) == 1
    assert "7 source(s) are hidden by no single declared row" in capsys.readouterr().err


def test_a_green_run_prints_every_declared_exemption(monkeypatch, capsys) -> None:
    """The exemption surface is countable and printed, never a docstring's silence."""
    _run_against_empty_tree(monkeypatch)
    printed = capsys.readouterr().out
    for glob, _reason, _minimum in res.declared_hiding_rules():
        assert glob in printed, f"the run hid {glob!r} without saying so"


def test_every_sanctioned_glob_is_one_declared_row() -> None:
    """The ignore list and the declared rows are one table, so a glob cannot be orphaned.

    Compared against the config FILE, a different source: a re-export of the same table
    would agree with itself no matter which glob was orphaned.
    """
    config = json.loads(read_file_text(gate.CONFIG_PATH))["ignore"]
    assert tuple(config) == tuple(res.IGNORE_RULES), (
        ".jscpd.json and IGNORE_RULES disagree, so a glob hides without a reason or a row "
        "names a glob the scan never applies"
    )
    assert all(reason for (reason, _minimum) in res.IGNORE_RULES.values()), "every row needs a reason"


def test_a_declared_row_the_caller_did_not_measure_is_refused() -> None:
    """Bites the silent-skip: an unmeasured row would never have its pin read, so a
    caller that drops one row from the mapping must be refused by name."""
    measured = _measured("")
    dropped = next(iter(res.declared_hiding_rules()))[0]
    measured.pop(dropped)
    with pytest.raises(ValueError, match="was never measured"):
        res.require_declared_scope(100, 100 + _pin_total(), measured)


def _measured(rule_minus: str) -> dict[str, int]:
    return {
        glob: minimum - (1 if glob == rule_minus else 0)
        for glob, _reason, minimum in res.declared_hiding_rules()
    }


def _pin_total() -> int:
    return sum(minimum for _glob, _reason, minimum in res.declared_hiding_rules())


def test_a_leaning_row_is_named_with_its_own_counts() -> None:
    """The refusal names the row, what it hid, and what it promised."""
    short_glob, _reason, short_minimum = res.declared_hiding_rules()[0]
    with pytest.raises(ValueError, match=re.escape(short_glob)) as exc:
        res.require_declared_scope(100, 100 + _pin_total() - 1, _measured(short_glob))
    message = str(exc.value)
    assert f"hides {short_minimum - 1} source(s)" in message
    assert f"pinned minimum {short_minimum}" in message


def test_a_hidden_source_no_row_declares_is_refused() -> None:
    """The positive residue names its two real causes: an undeclared glob, or two rows
    covering one region so each reveals only what the other still hides."""
    with pytest.raises(ValueError, match="7 source\\(s\\) are hidden by no single declared row"):
        res.require_declared_scope(100, 100 + _pin_total() + 7, _measured(""))


def test_every_row_at_its_pin_is_quiet() -> None:
    """QUIET half: the real rows, measured at their own pins, pass without a word."""
    res.require_declared_scope(100, 100 + _pin_total(), _measured(""))


def _unpinned_glob() -> str:
    return next(glob for glob in res.IGNORE_RULES if glob not in _pinned_globs())


def _pinned_globs() -> set[str]:
    return {glob for glob, _reason, _minimum in res.declared_hiding_rules()}


def test_an_unpinned_row_that_hides_nothing_is_quiet() -> None:
    """Kills the deleted-``hides <= 0``-skip mutant: a cache row measured at 0 is the
    normal case, so the unpinned loop must pass over it instead of refusing it."""
    swept = {**_measured(""), _unpinned_glob(): 0}
    res.require_declared_scope(100, 100 + _pin_total(), swept)


def test_an_unpinned_row_that_hides_source_is_named() -> None:
    """Kills the never-swept mutant: attribution can balance while a pin-0 row hides
    source, and then only this loop can name the row instead of the residue branch."""
    unpinned = _unpinned_glob()
    swept = {**_measured(""), unpinned: 3}
    with pytest.raises(ValueError, match="a cache row that hides source") as exc:
        res.require_declared_scope(100, 100 + _pin_total() + 3, swept)
    assert repr(unpinned) in str(exc.value)


def test_a_disagreeing_verdict_scan_is_refused() -> None:
    """Kills the positive-only mutant: per-row counts are disjoint marginals, so a part
    larger than the whole means the verdict and census scans disagree about the tree, and
    a one-sided guard would read that disagreement as honesty."""
    with pytest.raises(ValueError, match="the two scans disagree"):
        res.require_declared_scope(110, 100 + _pin_total(), _measured(""))


def test_a_foreign_glob_measured_at_zero_is_named_not_crashed() -> None:
    """Kills the membership-mutant: a measured key with no table row is refused by name
    even when it claims to hide nothing, so a renamed glob cannot traceback mid-run."""
    swept = {**_measured(""), "apps/**": 0}
    with pytest.raises(ValueError, match="has no row in IGNORE_RULES"):
        res.require_declared_scope(100, 100 + _pin_total(), swept)


@pytest.mark.parametrize(
    ("glob", "pinned"),
    [
        ("tests/**", 1100),
        ("**/packages/core/src/crawlutron/storage/migrations/**", 25),
    ],
)
def test_each_pin_stays_at_or_above_its_literal_floor(glob: str, pinned: int) -> None:
    """Kills the lowered-pin mutant: the table's own numbers were the only source the
    other rows read, so lowering a pin redded nothing. These floors are literals."""
    assert res.IGNORE_RULES[glob][1] >= pinned, (
        f"{glob!r} pins {res.IGNORE_RULES[glob][1]}, below the {pinned} sources it is known to "
        f"hide; a lowered pin makes the staleness ratchet unexercised"
    )


def _configure_scan_config(monkeypatch, tmp_path, ignore: list[str]) -> list[list[str]]:
    """Point the gate at a tampered .jscpd.json and record whether jscpd was ever run."""
    config = tmp_path / "jscpd.json"
    config.write_text(json.dumps({"ignore": ignore}), encoding="utf-8")
    monkeypatch.setattr(res, "CONFIG_PATH", config)
    monkeypatch.setattr(
        sys,
        "argv",
        _GATE_ARGV,
    )
    commands: list[list[str]] = []

    def scan(command) -> object:
        raise AssertionError("jscpd must not run against an unvalidated scan config")

    stub_resolver_probe(monkeypatch)
    scan_run_stub(monkeypatch, commands, scan)
    return commands


@pytest.mark.parametrize("drift", ["added-glob", "removed-glob", "whole-tree-glob"])
def test_unowned_ignore_list_fails_before_any_scan(monkeypatch, tmp_path, drift) -> None:
    sanctioned = gate.SANCTIONED_IGNORE_GLOBS
    if drift == "added-glob":
        ignore = [*sanctioned, "**/zz_probe_clone.py"]
    elif drift == "removed-glob":
        ignore = list(sanctioned[:-1])
    else:
        ignore = [*sanctioned, "**"]

    commands = _configure_scan_config(monkeypatch, tmp_path, ignore)
    assert gate.main() == 1
    assert commands == []


def test_checked_in_scan_config_is_owned_by_the_gate() -> None:
    """`.jscpd.json` is enforcement configuration, so the gate validates it."""
    assert gate.CONFIG_PATH == gate.SERVICE_ROOT / ".jscpd.json"
    res._validate_scan_config(gate.CONFIG_PATH)


@pytest.mark.parametrize(
    "glob",
    [
        "**/*.py",
        "packages/core/crawlutron/*.py",
        "**/zz_probe_clone.py",
        "**/packages/core/src/crawlutron/_version.py",
        "*",
        "**",
    ],
)
def test_python_source_globs_are_never_a_sanctioned_exception(glob) -> None:
    """The ignore list exists to skip caches and vendored trees, never source."""
    with pytest.raises(ValueError, match="Python source|whole tree"):
        res._reject_source_masking([glob])


@pytest.mark.parametrize(
    "unsanctioned",
    [{"maxLines": 500}, {"skipLocal": True}],
    ids=["maxLines", "skipLocal"],
)
def test_jscpd_json_rejects_unknown_keys(tmp_path, unsanctioned) -> None:
    """Bites: only ``ignore`` is allowed in .jscpd.json."""
    config = tmp_path / "jscpd.json"
    config.write_text(
        json.dumps({"ignore": gate.SANCTIONED_IGNORE_GLOBS, **unsanctioned}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="unknown keys"):
        res._validate_scan_config(config)


def test_jscpd_json_accepts_only_ignore(tmp_path) -> None:
    """A config with only `ignore` passes."""
    config = tmp_path / "jscpd.json"
    config.write_text(
        json.dumps({"ignore": gate.SANCTIONED_IGNORE_GLOBS}),
        encoding="utf-8",
    )
    res._validate_scan_config(config)


def test_every_root_is_scanned_by_one_whole_repo_invocation() -> None:
    """The single invocation hands jscpd every root at once, so a clone spanning
    roots is seen by the same scan as a within-root pair.
    """
    roots = [root for tree_roots in gate.TREE_ROOTS.values() for root in tree_roots]
    assert len(set(roots)) == len(roots), f"a root scanned twice is ambiguous: {roots}"
    assert gate.PROFILE_PATHS["all"] == tuple(roots)
    assert "." not in roots, "the whole-repo scan names concrete roots, never a wildcard"


def test_the_whole_repo_is_scanned_exactly_once(monkeypatch) -> None:
    """ONE verdict invocation for the entire repo, plus one census scan per declared row.

    The census scans drop one declared glob each, so they answer "what does this row
    hide?" -- a second verdict scan would be no such thing.
    """
    commands = _run_against_empty_tree(monkeypatch)
    verdicts = [command for command in commands if _config_of(command) == res.CONFIG_PATH]
    assert len(verdicts) == 1, f"expected one verdict invocation, got {len(verdicts)}"
    assert _roots_of(verdicts[0]) == list(gate.PROFILE_PATHS["all"])


def _config_of(command: list[str]) -> Path:
    return Path(command[command.index("--config") + 1])


def test_the_scope_census_runs_one_scan_per_declared_row(monkeypatch) -> None:
    """A row is proved by a scan that drops exactly that glob and keeps the rest."""
    seen: list[set[str]] = []
    _run_against_empty_tree(monkeypatch, seen=seen)
    rows = {glob for glob, _reason, _minimum in res.declared_hiding_rules()}
    assert len(seen) == len(rows) + 2, (
        f"one ignore-free census, one scan per pinned row, and one scan with every "
        f"unpinned row dropped at once (no baseline pass: the gate's own verdict count is it): {seen}"
    )
    assert sum(1 for keep in seen if not keep) == 1, "the ignore-free census is one scan"
    unpinned = {glob for glob in res.IGNORE_RULES if glob not in rows}
    pinned_only = set(gate.SANCTIONED_IGNORE_GLOBS) - unpinned
    combined = [keep for keep in seen if keep == pinned_only]
    assert len(combined) == 1, f"exactly one scan applies the pinned rows alone: {seen}"
    assert sorted(sum(1 for keep in seen if keep and glob not in keep) for glob in rows) == [1] * len(rows), (
        "every row is dropped by exactly one per-row scan, so its count is its own"
    )


def test_one_floor_is_applied_to_the_whole_repo(monkeypatch) -> None:
    """The single invocation carries the configured floor; no root is scored looser."""
    commands = _run_against_empty_tree(monkeypatch)
    verdict = next(command for command in commands if _config_of(command) == res.CONFIG_PATH)
    assert (
        verdict[verdict.index("--min-lines") + 1],
        verdict[verdict.index("--min-tokens") + 1],
    ) == (str(_CONFIGURED_MIN_LINES), str(_CONFIGURED_MIN_TOKENS))


def test_the_same_content_in_two_trees_is_two_findings_not_one(monkeypatch, capsys) -> None:
    """Keyed by content AND tree so the two cannot collapse: one whole-tree scan sees
    a crawlutron/ and tests/ fragment as one content hash, which names neither tree nor
    floor -- test boilerplate must not cover production code.
    """
    _stub_report(
        monkeypatch,
        [
            _duplicate(
                "packages/core/src/crawlutron/one.py",
                "packages/core/src/crawlutron/two.py",
                fragment="shared",
            ),
            _duplicate("tests/one.py", "tests/two.py", fragment="shared"),
        ],
    )
    monkeypatch.setattr(sys, "argv", _GATE_ARGV)

    assert gate.main() == 1
    reported = capsys.readouterr().err
    assert reported.count("[production] duplicate:") == 1, f"one production finding, not none:\n{reported}"
    assert reported.count("[test] duplicate:") == 1, f"one test finding, not none:\n{reported}"


#: The whole governed trees the sanctioned table still exempts, as a pinned literal:
#: a second one cannot arrive with its own plausible row, and this reaches 0 with the pin.
WHOLE_ROOT_EXEMPTIONS = 1


def _whole_root_exemptions(table: dict[str, tuple[str, int]]) -> list[str]:
    """Sanctioned globs that can hide an entire python-bearing root, not a slice of one."""
    roots = set(python_bearing_roots())
    return sorted(glob for glob in table if glob.rstrip("/").removesuffix("/**") in roots)


def _assert_the_exempt_roots(table: dict[str, tuple[str, int]]) -> None:
    exempted = _whole_root_exemptions(table)
    assert exempted == ["tests/**"], (
        "a whole governed tree may be exempted only by the pin this campaign is burning out, "
        f"and the table now exempts {exempted}"
    )
    assert len(exempted) == WHOLE_ROOT_EXEMPTIONS, (
        f"{len(exempted)} whole roots exempted, pinned at {WHOLE_ROOT_EXEMPTIONS}; lower the pin "
        "with the deletion, never widen the table"
    )


def test_only_one_whole_governed_root_is_exempt_from_the_duplication_gate() -> None:
    """A gate's ignore set may exempt a whole governed tree only as the measured residual.

    Mutant killed: adding `scripts/**` (or any second whole-root row) to `IGNORE_RULES`,
    which every other row here accepts because the config and the table agree.
    """
    _assert_the_exempt_roots(res.IGNORE_RULES)


def test_a_second_whole_root_row_is_named_not_absorbed() -> None:
    """Bites the pinned count: the widest table must be refused by the assertion itself.

    This row exists because the mutant it kills is a *plausible* row: a second exempted
    tree arrives with a reason and a minimum, passes config parity, and blinds a tree.
    """
    widened = dict(res.IGNORE_RULES) | {"scripts/**": ("moving boilerplate out", 40)}

    with pytest.raises(AssertionError) as refused:
        _assert_the_exempt_roots(widened)
    assert "scripts/**", refused.value.args[0]
    assert _whole_root_exemptions(res.IGNORE_RULES) == ["tests/**"], "the real table is untouched"
