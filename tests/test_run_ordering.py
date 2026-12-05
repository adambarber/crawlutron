"""Tests run in a random order, always, and the enforcement is mechanical: the suite
passed in its written order until asked for another, so randomising is enforced from
both sides -- the live run and the gate configs -- because an ad-hoc opt-out is invisible to either alone.
"""

from __future__ import annotations

import dataclasses
import os
import shlex
from typing import Protocol

import pytest

from tests.chokepoint_paths import REPO_ROOT

# The root both path derivations start from: this file is `tests/<name>.py`, so the service root is two
# parents up.
SERVICE_ROOT = REPO_ROOT

#: Configs that decide what the gates run, and so can decide that a run does not vary.
ORDER_PINNING_CONFIGS = (
    "pytest.ini",
    ".pre-commit-config.yaml",
    "Makefile",
    "scripts/gate",
    ".github/workflows/ci.yml",
)

#: Ways a run can be pinned: any explicit --randomly-seed value (the plugin's
#: unset default "default" is a fresh random draw), plus the order flags.
_PINNING_SEED_DEFAULT = "default"
_ORDER_PINNING_FLAGS = ("--randomly-dont-reorganize", "--randomly-dont-reset-seed")


def _seed_pinned_by_argv(argv) -> str | None:
    """Return the pinning token if argv pins the order via an explicit seed or flag."""
    for index, token in enumerate(argv):
        if token.startswith("--randomly-seed="):
            value = token.split("=", 1)[1]
            if value != _PINNING_SEED_DEFAULT:
                return token
        elif token == "--randomly-seed":
            if index + 1 < len(argv) and argv[index + 1] != _PINNING_SEED_DEFAULT:
                return f"--randomly-seed {argv[index + 1]}"
        elif token in _ORDER_PINNING_FLAGS:
            return token
    return None


def _effective_argv(pytestconfig: _OrderConfig) -> list[str]:
    """Every way pytest assembles its command line: argv, PYTEST_ADDOPTS, ini addopts.
    A pin delivered anywhere but argv is invisible to invocation_params.args.
    """
    sources: list[str] = list(pytestconfig.invocation_params.args)
    sources.extend(shlex.split(os.environ.get("PYTEST_ADDOPTS", "")))
    try:
        addopts = pytestconfig.getini("addopts")
    except (KeyError, ValueError):
        addopts = ""
    sources.extend(addopts if isinstance(addopts, list) else shlex.split(str(addopts)))
    return sources


@dataclasses.dataclass(frozen=True)
class _Invocation:
    """``pytestconfig.invocation_params``, reduced to the field the probe reads."""

    args: tuple[str, ...]


class _OrderConfig(Protocol):
    """Every ``pytest.Config`` surface the live probe reads, and nothing else."""

    @property
    def invocation_params(self) -> _Invocation: ...

    def getoption(self, name: str, default: object = None) -> object: ...

    def getini(self, name: str) -> object: ...


@dataclasses.dataclass(frozen=True)
class _RunConfig:
    """One run, described by the three channels a pin can arrive through."""

    seed: str | None = "default"
    reorganize: bool = True
    argv: tuple[str, ...] = ()
    ini_addopts: tuple[str, ...] = ()

    @property
    def invocation_params(self) -> _Invocation:
        return _Invocation(self.argv)

    def getoption(self, name: str, default: object = None) -> object:
        options = {"randomly_seed": self.seed, "randomly_reorganize": self.reorganize}
        return options.get(name, default)

    def getini(self, name: str) -> object:
        return list(self.ini_addopts)


def test_this_run_was_randomized(pytestconfig: _OrderConfig) -> None:
    """Fail unless the running process is actually varying test order: ``randomly_seed``
    defaults to ``"default"`` when the plugin loads and is absent under `-p no:randomly`,
    and ``randomly_reorganize`` catches `--randomly-dont-reorganize`, which leaves it present.
    """
    seed = pytestconfig.getoption("randomly_seed", None)
    if seed is None:
        pytest.fail(
            "this run loaded no random-order plugin, so it proved nothing about "
            "order independence. pytest-randomly is a dev dependency and is on "
            "by default; something passed `-p no:randomly`."
        )
    reorganize = pytestconfig.getoption("randomly_reorganize", True)
    if not reorganize:
        pytest.fail(
            "this run was seeded but its order was left as declared, so the seed "
            "varied and the ordering did not. That is the flag that looks like it "
            "is enabling randomization."
        )
    pinned = _seed_pinned_by_argv(_effective_argv(pytestconfig))
    if pinned is not None:
        pytest.fail(
            f"this run pinned its order via {pinned!r}: the seed is fixed, not "
            "fresh, so the order did not vary. Repro runs deselect this test by "
            "NAME, never with a seed or order flag."
        )


def _probe(config: _OrderConfig, monkeypatch: pytest.MonkeyPatch, env_addopts: str | None) -> None:
    """Run the live probe against ``config`` with PYTEST_ADDOPTS the only ambient channel."""
    if env_addopts is None:
        monkeypatch.delenv("PYTEST_ADDOPTS", raising=False)
    else:
        monkeypatch.setenv("PYTEST_ADDOPTS", env_addopts)
    test_this_run_was_randomized(config)


_PINNED_RUNS: tuple[tuple[str, _RunConfig, str | None, str], ...] = (
    ("numeric seed in PYTEST_ADDOPTS", _RunConfig(), "--randomly-seed=12345", "pinned its order"),
    ("space-form seed in PYTEST_ADDOPTS", _RunConfig(), "--randomly-seed 12345", "pinned its order"),
    ("numeric seed in argv", _RunConfig(argv=("--randomly-seed=12345",)), None, "pinned its order"),
    (
        "seed inside multi-token ini addopts",
        _RunConfig(ini_addopts=("--randomly-seed=last", "-x")),
        None,
        "pinned its order",
    ),
    ("dont-reset-seed flag", _RunConfig(), "--randomly-dont-reset-seed", "pinned its order"),
    (
        "dont-reorganize flag",
        _RunConfig(reorganize=False),
        "--randomly-dont-reorganize",
        "order was left as declared",
    ),
    ("no random-order plugin", _RunConfig(seed=None), None, "loaded no random-order plugin"),
)


@pytest.mark.parametrize(("label", "config", "env_addopts", "expected"), _PINNED_RUNS)
def test_a_pinned_run_fails_through_the_live_probe(
    label: str,
    config: _RunConfig,
    env_addopts: str | None,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pin arriving anywhere must red the live probe itself, not a helper beside it."""
    with pytest.raises(pytest.fail.Exception) as refusal:
        _probe(config, monkeypatch, env_addopts)
    assert expected in str(refusal.value), f"{label}: the probe refused without naming the channel"


_ACCEPTED_RUNS: tuple[tuple[str, _RunConfig, str | None], ...] = (
    ("unset default seed", _RunConfig(), "--randomly-seed=default"),
    (
        "originally declared order with unrelated flags",
        _RunConfig(argv=("-x",), ini_addopts=("-n", "8", "--dist", "worksteal")),
        "--tb=short",
    ),
)


@pytest.mark.parametrize(("label", "config", "env_addopts"), _ACCEPTED_RUNS)
def test_a_freshly_seeded_run_passes_the_live_probe(
    label: str, config: _RunConfig, env_addopts: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``--randomly-seed=default`` is the plugin's own unset form, so it must not red."""
    _probe(config, monkeypatch, env_addopts)


def test_no_enforcement_config_pins_the_order() -> None:
    """Fail if any config that invokes the suite can pin its order: read per line as text
    because ``scripts/gate`` and the Makefile are shell and make -- a YAML-only scan would
    cover one of three ways a flag gets back in and call itself complete.
    """
    offences: list[str] = []
    for relative in ORDER_PINNING_CONFIGS:
        path = SERVICE_ROOT / relative
        assert path.is_file(), f"enforcement config vanished: {relative}"
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            tokens = line.split()
            for flag in _ORDER_PINNING_FLAGS:
                if any(flag in token for token in tokens):
                    offences.append(f"{relative}:{number}: {line.strip()}")
    assert not offences, (
        "a config that decides what the gates run pins the test order, so every "
        "run through it is one interleaving reported as a passing suite:\n" + "\n".join(offences)
    )
