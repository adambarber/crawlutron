"""Shared doubles for the ``crawlutron up`` tests: scripted subprocess and spawn."""

from __future__ import annotations

import subprocess
from collections.abc import Mapping


class FakeProc:
    """A spawned-process double carrying only the liveness door run_up reads."""

    def __init__(self, poll: int | None = None, polls: tuple[int | None, ...] | None = None) -> None:
        self._polls = list(polls) if polls is not None else None
        self._poll = poll
        self.terminated = 0

    def poll(self) -> int | None:
        if self._polls:
            return self._polls.pop(0)
        return self._poll

    def terminate(self) -> None:
        self.terminated += 1


class ScriptedSpawn:
    """Records every spawn argv and answers a fake process handle."""

    def __init__(self, poll: int | None = None, polls: tuple[int | None, ...] | None = None) -> None:
        self.argvs: list[list[str]] = []
        self.procs: list[FakeProc] = []
        self._poll = poll
        self._polls = polls

    def __call__(self, argv: list[str]) -> FakeProc:
        self.argvs.append(list(argv))
        proc = FakeProc(self._poll, self._polls)
        self.procs.append(proc)
        return proc


class ScriptedRun:
    """Scripted docker/curl runner: a prefix exit map plus a curl answer queue.

    ``curl_codes`` answers curl calls in order, repeating the last value, so the
    busy pre-check and the health wait can be staged (refuse, then answer).
    """

    def __init__(
        self,
        exits: Mapping[tuple[str, ...], int] | None = None,
        curl_codes: tuple[int, ...] = (0,),
        details: Mapping[tuple[str, ...], str] | None = None,
    ) -> None:
        self.calls: list[list[str]] = []
        self._exits = dict(exits or {})
        self._details = dict(details or {})
        self._curl_codes = curl_codes
        self._curl_i = 0

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        for prefix, code in self._exits.items():
            if tuple(argv[: len(prefix)]) == prefix:
                return subprocess.CompletedProcess(argv, code, "", self._details.get(prefix, ""))
        if argv[0] == "curl":
            code = self._curl_codes[min(self._curl_i, len(self._curl_codes) - 1)]
            self._curl_i += 1
            return subprocess.CompletedProcess(argv, code, "ok" if code == 0 else "", "")
        return subprocess.CompletedProcess(argv, 0, "container-1", "")
