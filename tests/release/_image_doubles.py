"""Shared doubles/helpers for image release tests."""

from __future__ import annotations

import subprocess
from types import ModuleType

import pytest

from scripts.release import image_smoke

PLATFORMS = ("linux/amd64", "linux/arm64")
VERSION = "0.5.2"


def wire_image(monkeypatch: pytest.MonkeyPatch, image: ModuleType, docker: object) -> None:
    monkeypatch.setattr(image, "_validate_env", lambda: (VERSION, "owner"))
    monkeypatch.setattr(image, "_assert_checkout_matches_tag", lambda *args, **kwargs: None)
    monkeypatch.setattr(image, "_docker_login", lambda *args, **kwargs: None)
    monkeypatch.setattr(image, "_run", docker)
    monkeypatch.setattr(image_smoke, "_run", docker)


def answer_exec(command: list[str], *, version: str, render_stdout: str) -> subprocess.CompletedProcess[str]:
    if image_smoke._RENDER_PROBE_PATH in command:
        return subprocess.CompletedProcess(command, 0, render_stdout, "")
    return subprocess.CompletedProcess(command, 0, version, "")
