"""A recording subprocess double shared by the release script test suites."""

from __future__ import annotations

import subprocess

_MISSING = object()


class RecordedRunner:
    """Record every call's command and environment, then delegate the answer."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.environments: list[dict[str, str] | None] = []
        self.inputs: list[str | None] = []
        self.timeouts: list[object] = []

    def __call__(
        self,
        command: list[str],
        *,
        capture: bool = True,
        check: bool = False,
        env: dict[str, str] | None = None,
        input: str | None = None,
        timeout: object = _MISSING,
    ) -> subprocess.CompletedProcess[str]:
        self.commands.append(list(command))
        self.environments.append(env)
        self.inputs.append(input)
        self.timeouts.append(timeout)
        return self.answer(command)

    def answer(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        raise NotImplementedError
