"""A recording subprocess double shared by the release script test suites."""

from __future__ import annotations

import subprocess
from inspect import signature
from typing import cast

from scripts.release._common import _run

_MISSING = object()


class RecordedRunner:
    """Record every call's command and environment, then delegate the answer."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.environments: list[dict[str, str] | None] = []
        self.inputs: list[str | None] = []
        self.timeouts: list[object] = []

    def __call__(self, *args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        bound = signature(_run).bind(*args, **kwargs)
        command = cast(list[str], bound.arguments["cmd"])
        self.commands.append(list(command))
        self.environments.append(cast(dict[str, str] | None, bound.arguments.get("env")))
        self.inputs.append(cast(str | None, bound.arguments.get("input")))
        self.timeouts.append(bound.arguments.get("timeout", _MISSING))
        return self.answer(command)

    def answer(self, command: list[str]) -> subprocess.CompletedProcess[str]:
        raise NotImplementedError


RecordedRunner.__call__.__dict__["__signature__"] = signature(_run)
