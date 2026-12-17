"""Run doubles and report fixtures shared by the install-graph wait suites."""

from __future__ import annotations

import subprocess

NOT_FOUND = "ERROR: No matching distribution found for crawlutron-mcp-sdk>=0.7.0"


def result_of(returncode: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    """A stand-in CompletedProcess carrying only the verdict and stderr."""
    return subprocess.CompletedProcess([], returncode, "", stderr)


def sequenced_run(*results: subprocess.CompletedProcess[str]):
    """A _run double replaying one seed per real command (sleeps answer 0), recording commands."""
    next_index = [0]
    commands: list[list[str]] = []

    def run(command, *, capture=True, check=False, env=None, input=None, timeout=None):
        commands.append(list(command))
        if command[0] == "sleep":
            return result_of(0)
        index = min(next_index[0], len(results) - 1)
        next_index[0] = index + 1
        return results[index]

    return run, commands
