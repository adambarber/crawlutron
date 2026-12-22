"""Shared roster-guard oracles for the pre-commit hook chain (#476 support surface)."""

from __future__ import annotations

from tests._ci_contract import CONFIG_PATH, _entry, _hook_blocks
from tests._walk_primitives import read_file_text


def _config_text() -> str:
    return read_file_text(CONFIG_PATH)


def _hook_commands_from_text(text: str) -> dict[str, str]:
    """{hook id: the full entry string pre-commit executes for every declared hook in ``text``}."""
    return {hook_id: _entry(block) for hook_id, block in _hook_blocks(text)}


def _assert_roster_has_pin_verify_and_generated_docs(commands: dict[str, str]) -> None:
    """Live roster guard: pin-verify and generated-docs (fix_generated_docs_hook) must be present."""
    assert "pin-verify" in commands, f"pin-verify missing from roster: {sorted(commands)}"
    assert "generated-docs" in commands, f"generated-docs missing from roster: {sorted(commands)}"
    assert "fix_generated_docs_hook" in commands["generated-docs"], (
        f"generated-docs does not run the fix_generated_docs_hook mechanism: {commands['generated-docs']!r}"
    )


def _assert_no_ghost_hook(commands: dict[str, str], unknown_id: str) -> None:
    """Live roster guard: no ghost/unknown hook id may be present in the roster."""
    assert unknown_id not in commands, f"ghost hook {unknown_id!r} present in roster: {sorted(commands)}"


def _assert_ruff_scope_is_derived(commands: dict[str, str]) -> None:
    """Live roster guard: ruff/ruff-format/vulture scan {{SCAN_ROOTS}}, never a hand list."""
    for hook_id in ("ruff", "ruff-format", "vulture"):
        command = commands[hook_id]
        assert "{{SCAN_ROOTS}}" in command, f"{hook_id}: scope lost {{SCAN_ROOTS}}: {command}"
        assert "crawlutron tests scripts" not in command, f"{hook_id}: hand-listed ruff scope: {command}"
