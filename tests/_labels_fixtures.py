"""Shared fixtures for the issue-label tagger suites: a manifest, a plan, and a `gh` stub."""

from __future__ import annotations

import json
import runpy
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from scripts.labels import GhError
from scripts.labels_classify import Plan, derive_labels, plan_issue
from scripts.labels_manifest import load_config
from tests._gh_cli_calls import record_argv
from tests.chokepoint_paths import REPO_ROOT

ALIASES = {"severity-minor": "severity:low"}

LABELS = {
    "managed:tagger": {"color": "ededed", "description": "tagger"},
    "kind:defect": {"color": "6c757d", "description": "defect"},
    "kind:security": {"color": "6c757d", "description": "security"},
    "kind:enhancement": {"color": "0E8A16", "description": "enhancement"},
    "severity:low": {"color": "c2e0c6", "description": ""},
    "severity:medium": {"color": "fbca04", "description": ""},
    "severity:high": {"color": "e99695", "description": ""},
    "area:transport": {"color": "0075ca", "description": ""},
    "area:tests": {"color": "0075ca", "description": ""},
    "area:api": {"color": "0075ca", "description": ""},
    "area:storage": {"color": "0075ca", "description": ""},
    "area:release": {"color": "0075ca", "description": ""},
    "area:orchestration": {"color": "0075ca", "description": ""},
    "area:auth-keys": {"color": "0075ca", "description": ""},
    "autorelease: pending": {"color": "ededed", "description": ""},
    "milestone:M1 Security & isolation": {"color": "1D76DB", "description": ""},
    "dependencies": {"color": "0366d6", "description": ""},
    "Picked Up By Opencode Agent": {"color": "5319E7", "description": ""},
}


def document(**overrides: object) -> dict[str, object]:
    """The test manifest document, with ``overrides`` replacing whole sections."""
    base: dict[str, object] = {
        "version": 1,
        "marker": "managed:tagger",
        "milestone": {"prefix": "milestone:"},
        "protect": {
            "names": ["dependencies", "github_actions", "python:uv"],
            "prefixes": ["autorelease:", "milestone:"],
        },
        "fields": {
            "kind": {"prefix": "kind:", "single": True, "synonyms": {}},
            "area": {"prefix": "area:", "synonyms": {}},
            "severity": {"prefix": "severity:", "single": True, "synonyms": {"moderate": "medium"}},
        },
        "inline": r"(?<![a-z])(?P<field>{fields})\s*:\s*(?P<value>[a-z][a-z-]*)(?![a-z0-9])",
        "title": {
            "pattern": r"^(?P<type>[a-z]+)(?:\((?P<scope>[^)]*)\))?!?:",
            "types": {"fix": "kind:defect"},
            "scopes": {"transport": "area:transport"},
        },
        "aliases": {},
        "labels": LABELS,
    }
    base.update(overrides)
    return base


def manifest(tmp_path: Path, **overrides: object) -> dict[str, object]:
    """A small manifest in the shipped schema, with its own vocabulary."""
    path = tmp_path / "labels.yml"
    path.write_text(yaml.safe_dump(document(**overrides)), encoding="utf-8")
    return load_config(path)


def refuse(tmp_path: Path, **overrides: object) -> None:
    """Load a document that must be refused, so every refusal has its offender."""
    path = tmp_path / "labels.yml"
    path.write_text(yaml.safe_dump(document(**overrides)), encoding="utf-8")
    load_config(path)


def assert_script_help(module_name: str, usage: str) -> None:
    """Run ``python -m <module> --help`` the way the workflow invokes it."""
    done = subprocess.run(
        [sys.executable, "-m", module_name, "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert done.returncode == 0
    assert usage in done.stdout


def assert_module_entrypoint(module_file: str | None, argv0: str, monkeypatch) -> None:
    """Run ``module_file`` as ``__main__`` and assert a clean help exit."""
    monkeypatch.setattr(sys, "argv", [argv0, "--help"])
    assert module_file is not None
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(module_file, run_name="__main__")
    assert caught.value.code == 0


def derive(
    config: dict[str, object], *, title: str = "chore: tidy", body: str = ""
) -> tuple[set[str], list[str]]:
    """Every derived label, plus the tokens no vocabulary owns."""
    unknown: list[str] = []
    return derive_labels(title=title, body=body, manifest=config, unknown=unknown), unknown


def plan(
    config: dict[str, object],
    *,
    number: int = 7,
    title: str = "chore: tidy",
    body: str = "",
    carried: Sequence[str] = (),
) -> Plan:
    """One issue's plan, built from the four things a `gh` read yields."""
    return plan_issue(number=number, title=title, body=body, labels=frozenset(carried), manifest=config)


@dataclass
class Stub:
    """A `gh` stand-in that answers by argv shape and records every call."""

    issues: Sequence[object] = ()
    labels: list[dict[str, object]] = field(default_factory=list)
    calls: list[list[str]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    pages: object = None
    label_payload: object = None
    milestones: object = None
    comments: list[dict[str, object]] = field(default_factory=list)

    @property
    def writes(self) -> list[list[str]]:
        """Every call that would change the repository, by verb rather than by program."""
        verbs = {"edit", "create", "delete"}
        return [argv for argv in self.calls if len(argv) > 1 and argv[1] in verbs]

    @property
    def patches(self) -> list[list[str]]:
        """Every REST write the stub was asked to make."""
        return [argv for argv in self.calls if "PATCH" in argv]

    @property
    def rest_writes(self) -> list[list[str]]:
        """Every REST call carrying a write verb, whatever resource it names."""
        return [argv for argv in self.calls if argv[0] == "api" and {"POST", "PATCH", "DELETE"} & set(argv)]

    def _every_issue(self) -> list[object]:
        """Every issue entry the stub holds, whether through `pages` or `issues`."""
        if self.pages is None:
            return list(self.issues)
        if not isinstance(self.pages, list):
            return []
        return [entry for page in self.pages if isinstance(page, list) for entry in page]

    def _single(self, number: int) -> object:
        """The payload `gh api repos/{owner}/{repo}/issues/N` answers, in the live CLI's shape."""
        for payload in self._every_issue():
            if isinstance(payload, dict) and payload.get("number") == number:
                return payload
        return self.issues[0] if self.issues else {}

    def _answer_api(self, argv: Sequence[str]) -> str:
        """The REST payload for one `api` call, by the resource it names."""
        endpoint = next((part for part in argv if part.startswith("repos/")), argv[1])
        if any("milestones" in part for part in argv):
            return json.dumps(self.milestones if self.milestones is not None else [])
        if endpoint.endswith("/comments") and "-X" not in argv:
            return json.dumps([self.comments])
        tail = endpoint.rsplit("/", 1)[-1]
        if tail.isdigit():
            return json.dumps(self._single(int(tail)))
        if self.pages is not None:
            return json.dumps(self.pages)
        return json.dumps([[*self.issues, {"number": 99, "pull_request": {"url": "x"}}]])

    def __call__(self, argv: Sequence[str]) -> str:
        record_argv(self.calls, argv)
        if self.failures:
            raise GhError(self.failures.pop(0))
        if argv[0] == "api":
            if {"POST", "PATCH", "DELETE"} & set(argv):
                return "{}"
            return self._answer_api(argv)
        if self.label_payload is not None:
            return json.dumps(self.label_payload)
        return json.dumps(self.labels)
