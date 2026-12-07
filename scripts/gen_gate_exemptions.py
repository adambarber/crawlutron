"""Render the live gate-exemption inventory from Rule objects (skip/excludes/scope).

Only Rule-declared exemptions appear; nothing is hand-typed. The committed
docs/gate-exemption-live.md must equal this output (see the drift test).
"""

from __future__ import annotations

import pathlib
import sys

from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT))
from tests.invariants.test_rule_meta_gate import ADMITTED_NARROWING, _all_rules, _rule_named

DOC = REPO_ROOT / "docs" / "gate-exemption-live.md"
HEADER = "## Live exemption inventory"
FENCE = "```"
#: The one line its compare mode prints when the committed inventory is stale.
DRIFT_VERDICT = "committed doc differs from generated live inventory"


def _relative(path) -> str:
    p = pathlib.Path(path)
    try:
        return p.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def _skip_rows() -> list[str]:
    rows: list[str] = []
    for rule in _all_rules():
        for skip_path in sorted(rule.skip, key=_relative):
            rows.append(
                f"| `{rule.name}` | `{_relative(skip_path)}` | skip (path-keyed) | reason at call site |"
            )
    return rows


def _excludes_rows() -> list[str]:
    rows: list[str] = []
    for rule in _all_rules():
        for exclude in sorted(rule.excludes):
            rows.append(f"| `{rule.name}` | `{exclude}` | excludes (basename-keyed) | reason at call site |")
    return rows


def _scope_rows() -> list[str]:
    rows: list[str] = []
    for rule in _all_rules():
        if rule.scope is None:
            continue
        claimed = rule.surface is not None
        status = "declares surface" if claimed else "no declared surface"
        rows.append(f"| `{rule.name}` | scope={status} | scope declaration | — |")
    return rows


def _admitted_rows() -> list[str]:
    rows: list[str] = []
    for name, (claimed, reason) in sorted(ADMITTED_NARROWING.items()):
        walked = _rule_named(name).trees()
        rows.append(
            f"| `{name}` | {len(walked)} walked of {len(claimed)} claimed | admitted narrowing | {reason} |"
        )
    return rows


def render() -> str:
    """The full live inventory text, derived entirely from Rule objects."""
    lines: list[str] = [
        "# Gate-exemption live inventory",
        "",
        "Derived from the live :class:`Rule` objects in ``tests/invariants/``. "
        "Nothing here is hand-typed; re-render with "
        "``.venv/bin/python -m scripts.gen_gate_exemptions --render``.",
        "",
    ]
    lines.append(HEADER)
    lines.append("")
    lines.append("### skip rows (path-keyed)")
    lines.append("| Rule | skip path | kind | reason |")
    lines.append("| --- | --- | --- | --- |")
    lines.extend(_skip_rows())
    lines.append("")
    lines.append("### excludes rows (basename-keyed)")
    lines.append("| Rule | exclude basename | kind | reason |")
    lines.append("| --- | --- | --- | --- |")
    lines.extend(_excludes_rows())
    lines.append("")
    lines.append("### scope declarations")
    lines.append("| Rule | scope status | kind | reason |")
    lines.append("| --- | --- | --- | --- |")
    lines.extend(_scope_rows())
    lines.append("")
    lines.append("### ADMITTED_NARROWING entries")
    lines.append("| Rule | walked / claimed | kind | reason |")
    lines.append("| --- | --- | --- | --- |")
    lines.extend(_admitted_rows())
    lines.append("")
    lines.append(
        "Detector-internal filename gates are not declarative on :class:`Rule` "
        "(they live inside detector call bodies), so they are not enumerated here."
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str], document: pathlib.Path | None = None) -> int:
    """Print offenders vs the committed doc, or rewrite it with ``--render``."""
    path = document or DOC
    generated = render()
    try:
        committed = read_file_text(path)
    except FileNotFoundError:
        committed = ""
    if "--render" in argv:
        if committed != generated:
            path.write_text(generated, encoding="utf-8")
            print(f"rewrote {path.name}")
        else:
            print(f"{path.name} is already live")
        return 0
    if committed != generated:
        print(f"{path.name}: {DRIFT_VERDICT}")
        return 1
    print(f"{path.name} matches the generated live inventory")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
