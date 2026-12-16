"""A subprocess double that records release-script command construction."""

from __future__ import annotations

import subprocess

from tests.release._recorded_runner import RecordedRunner


class FakeRun(RecordedRunner):
    """A stand-in for _run returning a fixed result and recording calls."""

    def __init__(self, *, returncode: int = 0, stderr: str = "") -> None:
        super().__init__()
        self.result = subprocess.CompletedProcess([], returncode, "", stderr)

    def answer(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        return self.result
