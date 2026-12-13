"""One console door: the parser builder and the caller-side connection resolution.

The apps used to hand-roll the same parser and the same ``flag or env`` ladder.
"""

from __future__ import annotations

import argparse
import ast
import importlib
import inspect
import pathlib
import random

import pytest

from crawlutron.console import (
    CLIENT_FLAGS,
    Flag,
    console_parser,
    masked_text,
    resolve_api_key,
    resolve_base_url,
    without_userinfo,
)
from crawlutron.deployment import DEFAULT_BASE_URL
from tests._mask_oracle import legacy_masked_text
from tests._probe_counters import ProbedText
from tests._walk_primitives import discovered_files, workspace_package_dirs, workspace_project
from tests.chokepoint_paths import REPO_ROOT

#: The connection knobs, and the one module that may read their env values.
_CONNECTION_ENV = ("CRAWLUTRON_BASE_URL", "CRAWLUTRON_API_KEY")
_CONNECTION_HOME = "packages/core/src/crawlutron/console.py"


def test_console_parser_installs_every_declared_flag() -> None:
    """A flag is data: its default, metavar, type, and switch shape all install."""
    flags = (
        Flag("--base-url", help="where", metavar="URL"),
        Flag("--port", help="port", default=8765, value_type=int),
        Flag("--reload", help="hot reload", switch=True),
    )
    parsed = console_parser("demo", flags).parse_args(["--port", "9000", "--reload"])
    assert parsed.base_url is None
    assert parsed.port == 9000
    assert parsed.reload is True


def test_declared_client_flags_are_the_connection_pair() -> None:
    """The shared client parser offers exactly the base URL and the API key."""
    assert [flag.name for flag in CLIENT_FLAGS] == ["--base-url", "--api-key"]


def test_resolution_prefers_the_flag_then_the_env_then_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Flag beats env beats the documented default, for both connection knobs."""
    monkeypatch.setenv("CRAWLUTRON_BASE_URL", "http://env-service")
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "env-key")
    assert resolve_base_url(DEFAULT_BASE_URL, "http://flag-service") == "http://flag-service"
    assert resolve_base_url(DEFAULT_BASE_URL, None) == "http://env-service"
    assert resolve_api_key("flag-key") == "flag-key"
    assert resolve_api_key(None) == "env-key"


def test_a_blank_key_flag_falls_back_but_an_address_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """A blank key flag is unset (fall through to env); an address of spaces is unset."""
    monkeypatch.delenv("CRAWLUTRON_BASE_URL", raising=False)
    monkeypatch.delenv("CRAWLUTRON_API_KEY", raising=False)
    assert resolve_api_key("  ") is None
    assert resolve_base_url(DEFAULT_BASE_URL, "  ") == DEFAULT_BASE_URL
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "env-key")
    assert resolve_api_key("  ") == "env-key"


def test_a_blank_env_knob_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """An exported-but-blank knob is the shell's ``:-``: it falls back."""
    monkeypatch.setenv("CRAWLUTRON_BASE_URL", "   ")
    monkeypatch.setenv("CRAWLUTRON_API_KEY", "")
    assert resolve_base_url(DEFAULT_BASE_URL, None) == DEFAULT_BASE_URL
    assert resolve_api_key(None) is None


def test_the_mcp_app_parses_through_the_shared_client_flags() -> None:
    """Drift pin: the app's parser is the shared flags, never a re-typed copy."""
    source = next(
        iter(
            discovered_files(
                REPO_ROOT / "apps/mcp/src/crawlutron_mcp_app", "__main__.py", include_content=True
            ).values()
        )
    )
    calls = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "console_parser"
    ]
    assert calls, "the app builds its parser through crawlutron.console"
    shared = any(
        isinstance(argument, ast.Name) and argument.id == "CLIENT_FLAGS"
        for call in calls
        for argument in call.args
    )
    assert shared, "the app's parser declares the shared CLIENT_FLAGS"


def test_every_single_command_app_builds_its_parser_through_the_door() -> None:
    """No console app may construct a bare ``argparse.ArgumentParser(prog=...)``.

    The command-tree CLI is excluded: its subparsers are its own vocabulary, while
    every single-command entry point is the one shared builder plus declared flags.
    """
    offenders: list[str] = []
    for path, content in discovered_files(REPO_ROOT / "apps", "*.py", include_content=True).items():
        if "__pycache__" in path.parts or path.parent.name == "crawlutron_cli":
            continue
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "ArgumentParser"
                and any(kw.arg == "prog" for kw in node.keywords)
            ):
                offenders.append(f"{path}:{node.lineno}")
    assert not offenders, f"hand-built console parsers: {offenders} -- use crawlutron.console"


def _connection_env_reads(path: pathlib.Path, content: str) -> list[str]:
    """The ``os.environ.get``/``os.getenv`` reads of a connection knob, by line."""
    tree = ast.parse(content)
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not node.args:
            continue
        callee = node.func
        literal = node.args[0]
        if not isinstance(literal, ast.Constant) or literal.value not in _CONNECTION_ENV:
            continue
        if (isinstance(callee, ast.Attribute) and callee.attr in {"get", "getenv"}) or (
            isinstance(callee, ast.Name) and callee.id == "getenv"
        ):
            found.append(f"{path}:{node.lineno}")
    return found


def test_the_connection_env_is_read_in_exactly_one_home() -> None:
    """The URL/key ladder has one home; an app re-reading its env is the old duplicate."""
    offenders: list[str] = []
    roots = [REPO_ROOT / "apps", REPO_ROOT / "packages/core/src/crawlutron"]
    for root in roots:
        for path, content in discovered_files(root, "*.py", include_content=True).items():
            if "__pycache__" in path.parts or path.as_posix().endswith(_CONNECTION_HOME):
                continue
            offenders.extend(_connection_env_reads(path, content))
    assert not offenders, (
        f"the connection env is read outside {_CONNECTION_HOME}: {offenders} -- "
        f"call resolve_base_url/resolve_api_key instead"
    )
    home = next(
        iter(
            discovered_files(
                REPO_ROOT / "packages/core/src/crawlutron", "console.py", include_content=True
            ).values()
        )
    )
    assert _connection_env_reads(pathlib.Path(_CONNECTION_HOME), home), (
        "the connection home reads no env at all"
    )


def test_the_shared_parser_is_the_one_argparse_door() -> None:
    """A parser built by the door keeps its program name."""
    parser = console_parser("crawlutron-service", (Flag("--port", help="port", value_type=int),))
    assert isinstance(parser, argparse.ArgumentParser)
    assert parser.prog == "crawlutron-service"


def _workspace_scripts() -> dict[str, str]:
    """Every console script the workspace members declare, name to ``module:attr``."""
    scripts: dict[str, str] = {}
    for directory in workspace_package_dirs().values():
        declared = workspace_project(directory).get("scripts")
        if isinstance(declared, dict):
            scripts.update({str(name): str(target) for name, target in declared.items()})
    return scripts


def _entry_point_offenders(scripts: dict[str, str]) -> list[str]:
    """Scripts whose target cannot run as a console script: imported and called with no argv."""
    offenders: list[str] = []
    for name, target in sorted(scripts.items()):
        module_name, _, attribute = target.partition(":")
        try:
            module = importlib.import_module(module_name)
        except Exception as error:
            offenders.append(f"{name} -> {target}: module does not import ({type(error).__name__})")
            continue
        func = getattr(module, attribute, None)
        if not callable(func):
            offenders.append(f"{name} -> {target}: {attribute!r} is not a callable attribute")
            continue
        try:
            inspect.signature(func).bind()
        except TypeError:
            offenders.append(f"{name} -> {target}: requires arguments a console script cannot pass")
    return offenders


def test_every_declared_console_script_runs_with_no_arguments() -> None:
    """A console script is generated as ``target()``; a required positional breaks it on every run."""
    scripts = _workspace_scripts()
    assert scripts, "the workspace declares no console scripts at all"
    assert not (offenders := _entry_point_offenders(scripts)), "; ".join(offenders)


def test_the_console_script_gate_bites_a_required_argv_target() -> None:
    """The live defect shape: ``run_up(argv)`` shipped as a script and raised TypeError."""
    scripts = {"bite": "crawlutron.console:console_parser", "quiet": "crawlutron.deployment:run_up"}
    assert _entry_point_offenders(scripts) == [
        "bite -> crawlutron.console:console_parser: requires arguments a console script cannot pass"
    ]


def test_the_console_script_gate_names_an_import_failure_differently() -> None:
    """A missing module and a wrong signature are different defects; the gate must tell them apart."""
    offenders = _entry_point_offenders({"gone": "crawlutron.no_such_module:main"})
    assert offenders == [
        "gone -> crawlutron.no_such_module:main: module does not import (ModuleNotFoundError)"
    ]
    assert _entry_point_offenders({"attr": "crawlutron.console:nope"}) == [
        "attr -> crawlutron.console:nope: 'nope' is not a callable attribute"
    ]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("http://user:secret@host:bad", "http://host:bad"),
        ("//user:secret@host:abc", "//host:abc"),
        ("user:secret@host:abc", "host:abc"),
        ("http://host:abc#frag@user:secret", "http://host:abc#frag@user:secret"),
        ("//host:abc#frag@user:secret", "//host:abc#frag@user:secret"),
        ("http://host:8765", "http://host:8765"),
    ],
)
def test_without_userinfo_strips_only_the_authority(text, expected):
    """The authority ends at /?#: a credential-looking fragment is not userinfo."""
    assert without_userinfo(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("user:secret @host", "[REDACTED]@host"),
        ("user:sec ret @host", "[REDACTED]@host"),
        ("user:secret  @host", "[REDACTED]@host"),
        ("user:secret: @host.com", "[REDACTED]@host.com"),
        ("user:secret:\t@host", "[REDACTED]@host"),
        ("user:secret:\u00a0@host", "[REDACTED]@host"),
        ("@evil.com", "[REDACTED]@evil.com"),
        ("@user", "@user"),
        ("note: @user", "note: @user"),
        ("note: user@example.com", "[REDACTED]@example.com"),
        ("http://host/@user", "http://host/@user"),
    ],
)
def test_masked_text_masks_the_whole_authority_and_leaves_prose(text, expected):
    """The span, not the word, is the unit: a split credential masks fully, prose stays."""
    assert masked_text(text) == expected


#: Bodies that pin each branch the mask has: prose '@', a stop, a marker, a credential.
_MASK_AGREEMENT_ROWS = (
    "",
    "@",
    "@@",
    "a@b",
    "@a@b",
    "a@b:c@d",
    "a:b@c:d@e:f@",
    "a://@b@c",
    "//@//@",
    "?@#@",
    "a b@c d@e",
    "user:secret@host",
    "http://user:secret@host/path",
    "https://a:b@host:8443/x?y@z",
    "prose @user",
    "email me: bob@example.com",
    "a:/b@c",
    "x:y/z@host q:r@host2",
    "u:se/cret@host",
    "user:sec ret@host",
    "a@b:c@d x:y@z",
    "c# [b\t.\x00\x00.\t:\t a@@c?]",
    "\u00fc#\t\n\x00\n ?\u4e2d?/...a.]\u00fc:c:\t\u00fc@b[\x00:@\u00fc",
    "user:\u00fcn\u00efc\u00f6de@host",
    "[::1]:80@x",
)

#: Two corpora: one prose-shaped, one where every character fights for the same span.
_MASK_ALPHABETS = ("abc@:/.?#[] \n\x00\t\u00fc\u4e2d", "@@::/ \t.a[b]")


def _seeded_texts(alphabet: str, seed: int, count: int) -> list[str]:
    """``count`` pseudo-random strings over ``alphabet`` with a pinned seed."""
    generator = random.Random(seed)
    return [
        "".join(generator.choice(alphabet) for _ in range(generator.randrange(0, 90))) for _ in range(count)
    ]


@pytest.mark.parametrize("alphabet", _MASK_ALPHABETS)
def test_the_one_pass_mask_agrees_with_the_frozen_algorithm(alphabet):
    """Randomized equivalence against the pre-rewrite algorithm, a second source.

    Killer mutant: a mask keeping a whitespace position it just removed (``spaces`` not
    popped), or an emitted mask left standing when a later '@' masks a wider span.
    """
    rows = list(_MASK_AGREEMENT_ROWS) + _seeded_texts(alphabet, seed=20261213, count=1500)
    mismatched = [text for text in rows if masked_text(text) != legacy_masked_text(text)]
    assert not mismatched, [(text, masked_text(text), legacy_masked_text(text)) for text in mismatched[:5]]
    assert any("[" in masked_text(text) for text in rows), "the corpus exercises no mask at all"


#: The probe input is non-masking: every '@' is a prose handle, so the old prefix re-scan
#: dominated and the measurement is about the algorithm, not about credential shapes.
def _many_at(length: int) -> str:
    """A ``length``-character text whose '@' are all prose handles, never a mask."""
    return (" @x" * (length // 3 + 1))[:length]


def _probe_counts(length: int) -> tuple[int, int]:
    """``(calls, characters read)`` for one mask of a ``length``-character many-'@' text."""
    text = ProbedText(_many_at(length))
    masked_text(text)
    return len(text.probes), sum(text.probes)


def test_the_mask_reads_each_character_a_bounded_number_of_times():
    """The mask is one forward pass: probes grow with the text, never with its square.

    Killer mutant: recomputing the authority span from index 0 for each '@' (the old
    ``_span_start``), which measures ~200 probe calls per character here, not ~2.
    """
    bounds = {length: _probe_counts(length) for length in (600, 1200, 2400, 4800)}
    assert all(calls and total for calls, total in bounds.values()), bounds
    over_budget = {length: counts for length, counts in bounds.items() if max(counts) > 8 * length}
    assert not over_budget, over_budget


#: A credential-dense corpus: one mask per 16 characters, so the mask count scales with
#: the text and any per-'@' re-scan is multiplied by it rather than hidden by rarity.
def _credential_dense(length: int) -> str:
    """A ``length``-character text that masks once per 16 characters."""
    return ("user:secret@host " * (length // 16 + 1))[:length]


def _dense_probe_counts(length: int) -> tuple[int, int]:
    """``(calls, characters read)`` for one pass over a ``length``-character masked text."""
    text = ProbedText(_credential_dense(length))
    masked_text(text)
    return len(text.probes), sum(text.probes)


def test_a_credential_dense_text_is_read_a_bounded_number_of_times():
    """Masks on every row still cost ~2 reads per character, so nothing re-scans them.

    Killer mutant: recomputing the authority span from index 0 for each '@' with masks
    present, which measures 9.4 -> 71.6 probe calls per character here, not ~2.
    """
    bounds = {length: _dense_probe_counts(length) for length in (300, 600, 1200, 2400)}
    assert all(calls and total for calls, total in bounds.values()), bounds
    over_budget = {length: counts for length, counts in bounds.items() if max(counts) > 3 * length}
    assert not over_budget, over_budget


#: The per-match rebuild this row forbids, in every spelling an f-string detector misses:
#: concatenation, ``+=``, and a ``"".join`` over a list both leave the output identical.
_REBUILD_SPELLINGS = """\
def f_string(text, ops):
    masked = text
    for start, at in ops:
        masked = f"{masked[:start]}{MARK}@{masked[at + 1:]}"
    return masked


def concatenation(text, ops):
    masked = text
    for start, at in ops:
        masked = masked[:start] + MARK + "@" + masked[at + 1:]
    return masked


def augmented(text, ops):
    masked = text
    for start, at in ops:
        masked += masked[at + 1:]
    return masked


def joined(text, ops):
    masked = text
    for start, at in ops:
        masked = "".join([masked[:start], MARK, "@", masked[at + 1:]])
    return masked
"""


def _per_match_rebuilds(source: str) -> list[int]:
    """The distinct line numbers where a loop assigns a name from a slice of that same name."""
    tree = ast.parse(source)
    statements = [
        node
        for loop in ast.walk(tree)
        if isinstance(loop, (ast.For, ast.While))
        for node in ast.walk(loop)
        if isinstance(node, (ast.Assign, ast.AugAssign))
    ]
    offences: set[int] = set()
    for node in statements:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        assigned = {target.id for target in targets if isinstance(target, ast.Name)}
        if not assigned:
            continue
        for part in ast.walk(node.value):
            if isinstance(part, ast.Subscript) and isinstance(part.value, ast.Name):
                if part.value.id in assigned:
                    offences.add(node.lineno)
    return sorted(offences)


def _mask_shape(source: str) -> tuple[int, int]:
    """``(masked_text definitions, loops inside it)`` so a moved or emptied mask cannot pass."""
    defs = [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.FunctionDef) and node.name == "masked_text"
    ]
    loops = [node for body in defs for node in ast.walk(body) if isinstance(node, ast.For)]
    return len(defs), len(loops)


def test_the_mask_never_rebuilds_the_whole_line_per_match():
    """The emitting phase appends slices to one list and joins once, never recopies per mask.

    Killer mutants: the four rebuild spellings in ``_REBUILD_SPELLINGS`` (f-string, plus,
    ``+=``, ``"".join``); each masks identically while copying the line per credential.
    """
    live = next(
        iter(
            discovered_files(
                REPO_ROOT / "packages/core/src/crawlutron", "console.py", include_content=True
            ).values()
        )
    )
    definitions, loops = _mask_shape(live)
    assert definitions == 1 and loops, "the mask moved out of console.py, or lost its loop"
    assert _per_match_rebuilds(live) == []
    assert _per_match_rebuilds(_REBUILD_SPELLINGS) == [4, 11, 18, 25], _REBUILD_SPELLINGS
