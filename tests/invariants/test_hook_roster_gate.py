"""Mutation-grade oracles: each M-G row plants a roster defect and requires the live guard to bite."""

from __future__ import annotations

import pytest
import yaml

from tests.invariants._hook_roster_gate import (
    _assert_no_ghost_hook,
    _assert_roster_has_pin_verify_and_generated_docs,
    _assert_ruff_scope_is_derived,
    _config_text,
    _hook_commands_from_text,
)


def test_mutant_M_G_DROP_HOOK_pin_verify_missing():
    """M-G-DROP-HOOK: pin-verify removed -> roster guard bites."""
    data = yaml.safe_load(_config_text())
    hooks = data["repos"][0]["hooks"]
    before = len(hooks)
    data["repos"][0]["hooks"] = [h for h in hooks if h.get("id") != "pin-verify"]
    assert len(data["repos"][0]["hooks"]) == before - 1, "pin-verify hook was not removed"
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    assert "pin-verify" not in commands
    assert "generated-docs" in commands  # the rest of the roster is intact
    with pytest.raises(AssertionError, match="pin-verify"):
        _assert_roster_has_pin_verify_and_generated_docs(commands)


def test_mutant_M_G_MECHANISM_WRONG_generated_docs():
    """M-G-MECHANISM-WRONG: generated-docs mechanism wrong -> roster guard bites."""
    data = yaml.safe_load(_config_text())
    target = next(h for h in data["repos"][0]["hooks"] if h.get("id") == "generated-docs")
    target["entry"] = target["entry"].replace("fix_generated_docs_hook", "ghost_fix_docs")
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    assert "fix_generated_docs_hook" not in commands["generated-docs"], (
        f"generated-docs still runs the real mechanism: {commands['generated-docs']!r}"
    )
    with pytest.raises(AssertionError, match="fix_generated_docs_hook"):
        _assert_roster_has_pin_verify_and_generated_docs(commands)


def test_mutant_M_G_GHOST_HOOK():
    """M-G-GHOST-HOOK: ghost hook added -> roster guard bites."""
    data = yaml.safe_load(_config_text())
    ghost = {
        "id": "ghost-hook",
        "name": "ghost hook",
        "entry": "bash -c 'echo ghost' gate .venv/bin/python -m scripts.ghost",
        "language": "system",
        "files": "*service_trigger",
        "pass_filenames": False,
        "stages": ["pre-commit"],
    }
    data["repos"][0]["hooks"].append(ghost)
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    assert "ghost-hook" in commands
    with pytest.raises(AssertionError, match="ghost-hook"):
        _assert_no_ghost_hook(commands, "ghost-hook")


def test_mutant_M_G_RUFF_SCOPE():
    """M-G-RUFF-SCOPE: ruff scope hand-listed -> roster guard bites."""
    data = yaml.safe_load(_config_text())
    for hook in data["repos"][0]["hooks"]:
        if hook.get("id") in ("ruff", "ruff-format", "vulture"):
            hook["entry"] = hook["entry"].replace("{{SCAN_ROOTS}}", "crawlutron tests scripts")
    commands = _hook_commands_from_text(yaml.safe_dump(data, sort_keys=False))
    for hook_id in ("ruff", "ruff-format", "vulture"):
        command = commands[hook_id]
        assert "{{SCAN_ROOTS}}" not in command, f"{hook_id}: scope not mutated"
        assert "crawlutron tests scripts" in command, f"{hook_id}: {command}"
    with pytest.raises(AssertionError, match="SCAN_ROOTS"):
        _assert_ruff_scope_is_derived(commands)
