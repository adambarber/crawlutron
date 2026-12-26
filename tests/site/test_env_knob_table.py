"""README.md's Configuration table is rendered from the live tree through public doors.

Planted trees in tmp_path prove reader shapes, refusals, prefix filtering, and drift behavior.
"""

from __future__ import annotations

import pathlib
from functools import partial

import pytest

from crawlutron.config.env_reader_keys import RECOGNIZED_ENV_NAMES
from crawlutron.deployment import DEFAULT_BASE_URL
from scripts.env_knob_walk import default_site_index
from scripts.generated_document import checker
from scripts.site import env_knob_table
from scripts.walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT

_TABLE_HEADER = "| Variable | Default | Meaning |"
_README_HEAD = "# Planted README\n\nIntro prose stays.\n\n"
_README_TAIL = "\nTail prose stays.\n"
_PLANTED_README = (
    _README_HEAD
    + _TABLE_HEADER
    + "\n| --- | --- | --- |\n"
    + "| `CRAWLUTRON_ALPHA` | unset | stale |\n"
    + _README_TAIL
)
_PLANTED_SOURCE = (
    'from crawlutron.config.env import get_env_int\n\nVALUE = get_env_int("CRAWLUTRON_ALPHA", 7)\n'
)


@pytest.fixture(scope="module")
def live_render() -> str:
    """The committed README render, computed once for the read-only rows of this module."""
    return env_knob_table.render()


def _write(root: pathlib.Path, relative: str, text: str) -> pathlib.Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _expected_readme(rows: list[str]) -> str:
    return (
        _README_HEAD
        + _TABLE_HEADER
        + "\n| --- | --- | --- |\n"
        + "".join(f"{row}\n" for row in rows)
        + _README_TAIL
    )


def _manifest_source(*knobs: str) -> str:
    rows = "".join(f'        "{knob}",\n' for knob in knobs)
    return (
        '"""Planted manifest."""\n\nfrom __future__ import annotations\n\n'
        "RECOGNIZED_ENV_NAMES: frozenset[str] = frozenset(\n    {\n" + rows + "    }\n)\n"
    )


def _meanings_source(entries: dict[str, str]) -> str:
    return "".join(f'{knob} = "{value}"\n' for knob, value in entries.items())


def _plant(
    root: pathlib.Path,
    *,
    knobs: tuple[str, ...] = ("CRAWLUTRON_ALPHA",),
    meanings: dict[str, str] | None = None,
    sources: dict[str, str] | None = None,
    readme: str = _PLANTED_README,
) -> pathlib.Path:
    """Plant one real minimal tree whose README table, manifest, meanings, and sources are on disk."""
    _write(root, "README.md", readme)
    _write(root, "packages/core/src/crawlutron/config/env_reader_keys.py", _manifest_source(*knobs))
    chosen = meanings if meanings is not None else {knob: f"{knob} operator guidance." for knob in knobs}
    _write(root, "docs/operator-env-meanings.toml", _meanings_source(chosen))
    planted_sources = (
        sources if sources is not None else {"packages/core/src/crawlutron/planted.py": _PLANTED_SOURCE}
    )
    for relative, text in planted_sources.items():
        _write(root, relative, text)
    return root


def _door(root: pathlib.Path):
    """The shared checker door over the real generator rendering the planted tree at ``root``."""
    return checker(
        default=root / "README.md",
        render=partial(env_knob_table.render, root),
        refusal=env_knob_table.SiteRefusal,
        verdict=env_knob_table.DRIFT_VERDICT,
    )


def _table_names(text: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index(_TABLE_HEADER)
    names: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("| "):
            break
        if not line.startswith("| `CRAWLUTRON_"):
            continue
        names.append(line.split("`")[1])
    return names


def _line_for(text: str, knob: str) -> str:
    return next(line for line in text.splitlines() if line.startswith(f"| `{knob}` |"))


def _row(knob: str, default: str, meaning: str) -> str:
    return f"| `{knob}` | {default} | {meaning} |"


def test_the_committed_readme_is_the_live_render(live_render: str) -> None:
    """The committed table is the generator's own render of the real tree."""
    assert read_file_text(REPO_ROOT / "README.md") == live_render
    assert env_knob_table.render(REPO_ROOT) == live_render


def test_cli_compare_mode_names_its_document(capsys: pytest.CaptureFixture[str]) -> None:
    """The no-argument compare door reads README.md and states the match verdict."""
    assert env_knob_table.main([]) == 0
    output = capsys.readouterr().out
    assert "README.md matches the generated live inventory" in output


def test_table_names_equal_the_recognized_set_with_no_duplicates(live_render: str) -> None:
    """Set equality and uniqueness: a replacement or duplicate row cannot hide.

    Kills M-duplicate-row (51 rows reds length) and M-replacement-row (WORKERZ
    differs from RECOGNIZED_ENV_NAMES).
    """
    names = _table_names(live_render)
    assert len(names) == len(set(names))
    assert set(names) == set(RECOGNIZED_ENV_NAMES)
    assert len(names) == len(RECOGNIZED_ENV_NAMES)


def test_exact_value_rows_for_trusted_proxy_hops_and_private_targets(live_render: str) -> None:
    """Exact values and operator meanings for the two mis-rendered live defaults.

    Kills M-get-env-count-roster: without get_env_count in the reader roster,
    TRUSTED_PROXY_HOPS renders unset instead of 0.
    """
    assert _line_for(live_render, "CRAWLUTRON_TRUSTED_PROXY_HOPS") == (
        "| `CRAWLUTRON_TRUSTED_PROXY_HOPS` | 0 | Reverse-proxy hops the anonymous per-IP meter trusts. "
        "0 keys on the direct peer and reads no forwarded header; N keys on the rightmost "
        "X-Forwarded-For entry N hops back. Set it only when exactly N proxies front the service. |"
    )
    assert _line_for(live_render, "CRAWLUTRON_ALLOW_PRIVATE_TARGETS") == (
        "| `CRAWLUTRON_ALLOW_PRIVATE_TARGETS` | false | Local-mode SSRF bypass: 1/true/yes/on allows "
        "loopback and private targets and logs a WARNING at first use; leave it off in public "
        "deployments because it opens cloud metadata endpoints. Any other value refuses the hatch. |"
    )
    assert _line_for(live_render, "CRAWLUTRON_BASE_URL").startswith(
        f'| `CRAWLUTRON_BASE_URL` | "{DEFAULT_BASE_URL}" |'
    )
    assert _line_for(live_render, "CRAWLUTRON_MAX_CONCURRENT_PAGES").startswith(
        "| `CRAWLUTRON_MAX_CONCURRENT_PAGES` | 3 | Maximum concurrent browser pages"
    )


def test_generated_meanings_keep_curated_operator_guidance(live_render: str) -> None:
    """Curated warnings and constraints survive; dev-history notes never reach the README."""
    for phrase in (
        "the first unsigned delivery logs one warning",
        "docs/policy-file.md",
        "normalized",
        "/app/logs/crawlutron.jsonl",
        "storage_state paths are honored only under CRAWLUTRON_CACHE_DIR",
        "out-of-range is refused with a WARNING",
    ):
        assert phrase in live_render, phrase
    for leak in ("default_factory", "class-body", "Operator knobs parsed once"):
        assert leak not in live_render, leak


def test_planted_tree_renders_every_shared_reader_shape_exactly(tmp_path: pathlib.Path) -> None:
    """One planted tree exercises count, memo keyword, arithmetic, constant, keyword and unset reads."""
    knobs = (
        "CRAWLUTRON_ALPHA",
        "CRAWLUTRON_BETA",
        "CRAWLUTRON_DELTA",
        "CRAWLUTRON_EPSILON",
        "CRAWLUTRON_ETA",
        "CRAWLUTRON_GAMMA",
        "CRAWLUTRON_ZETA",
    )
    meanings = {knob: f"{knob} guidance." for knob in knobs}
    source = (
        "from __future__ import annotations\n"
        "import os\n"
        "from crawlutron.config.env import EnvDecisionMemo, get_env_count, get_env_int, get_env_text\n\n"
        "_DEFAULT_DELTA = 2 * 4\n"
        'ALPHA = get_env_int("CRAWLUTRON_ALPHA", 2 * 3)\n'
        'BETA = get_env_count("CRAWLUTRON_BETA", 0, logger_name=__name__, warning="beta %s")\n'
        "GAMMA = EnvDecisionMemo(\n"
        '    "CRAWLUTRON_GAMMA", default=False, logger_name=__name__, warning="gamma %s"\n'
        ").decide()\n"
        'DELTA = get_env_int("CRAWLUTRON_DELTA", _DEFAULT_DELTA)\n'
        'EPSILON = get_env_int("CRAWLUTRON_EPSILON", default=11)\n'
        'ZETA = os.environ.get("CRAWLUTRON_ZETA")\n'
        'ETA = get_env_text("CRAWLUTRON_ETA")\n'
    )
    _plant(
        tmp_path,
        knobs=knobs,
        meanings=meanings,
        sources={"packages/core/src/crawlutron/planted.py": source},
    )
    expected = _expected_readme(
        [
            _row("CRAWLUTRON_ALPHA", "6", "CRAWLUTRON_ALPHA guidance."),
            _row("CRAWLUTRON_BETA", "0", "CRAWLUTRON_BETA guidance."),
            _row("CRAWLUTRON_DELTA", "8", "CRAWLUTRON_DELTA guidance."),
            _row("CRAWLUTRON_EPSILON", "11", "CRAWLUTRON_EPSILON guidance."),
            _row("CRAWLUTRON_ETA", "unset", "CRAWLUTRON_ETA guidance."),
            _row("CRAWLUTRON_GAMMA", "false", "CRAWLUTRON_GAMMA guidance."),
            _row("CRAWLUTRON_ZETA", "unset", "CRAWLUTRON_ZETA guidance."),
        ]
    )
    assert env_knob_table.render(tmp_path) == expected


def test_planted_door_compares_then_renders_the_planted_readme(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The checker door turns the planted stale README into drift (1), repairs it, then matches (0)."""
    _plant(tmp_path)
    door = _door(tmp_path)
    expected = env_knob_table.render(tmp_path)
    assert door([]) == 1
    assert env_knob_table.DRIFT_VERDICT in capsys.readouterr().out
    assert read_file_text(tmp_path / "README.md") != expected
    assert door(["--render"]) == 0
    assert read_file_text(tmp_path / "README.md") == expected
    assert door([]) == 0
    assert "README.md matches the generated live inventory" in capsys.readouterr().out


def test_missing_meaning_is_refused_through_the_public_door(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A knob without an operator meaning refuses with exit 2, never a label.

    Kills M-missing-meaning-fallback: neutralizing the missing-meaning refusal
    lets the render proceed with a derived label instead of refusing.
    """
    _plant(
        tmp_path,
        knobs=("CRAWLUTRON_ALPHA", "CRAWLUTRON_BETA"),
        meanings={"CRAWLUTRON_ALPHA": "Alpha guidance."},
        sources={
            "packages/core/src/crawlutron/planted.py": (
                "from crawlutron.config.env import get_env_int\n"
                'ALPHA = get_env_int("CRAWLUTRON_ALPHA", 7)\n'
                'BETA = get_env_int("CRAWLUTRON_BETA", 8)\n'
            )
        },
    )
    before = read_file_text(tmp_path / "README.md")
    with pytest.raises(env_knob_table.SiteRefusal) as refused:
        env_knob_table.render(tmp_path)
    assert refused.value.verdict == env_knob_table.MISSING_MEANING
    assert "CRAWLUTRON_BETA" in str(refused.value)
    assert _door(tmp_path)([]) == 2
    output = capsys.readouterr().out
    assert env_knob_table.MISSING_MEANING in output
    assert "Traceback" not in output
    assert read_file_text(tmp_path / "README.md") == before


def test_refusals_cover_missing_and_invalid_meaning_model_entries(tmp_path: pathlib.Path) -> None:
    """The meaning owner refuses a missing file, a blank value, and an unrecognized knob."""
    blank = tmp_path / "blank"
    _plant(blank, meanings={"CRAWLUTRON_ALPHA": ""})
    with pytest.raises(env_knob_table.SiteRefusal) as invalid:
        env_knob_table.render(blank)
    assert invalid.value.verdict == env_knob_table.INVALID_MEANING

    unknown = tmp_path / "unknown"
    _plant(
        unknown,
        meanings={"CRAWLUTRON_ALPHA": "Alpha guidance.", "CRAWLUTRON_GHOST": "Ghost guidance."},
    )
    with pytest.raises(env_knob_table.SiteRefusal) as ghost:
        env_knob_table.render(unknown)
    assert ghost.value.verdict == env_knob_table.UNKNOWN_MEANING

    missing_model = tmp_path / "missing_model"
    _plant(missing_model)
    (missing_model / "docs/operator-env-meanings.toml").unlink()
    with pytest.raises(env_knob_table.SiteRefusal) as absent:
        env_knob_table.render(missing_model)
    assert absent.value.verdict == env_knob_table.MISSING_MEANING


def test_refusals_cover_a_missing_or_empty_manifest(tmp_path: pathlib.Path) -> None:
    """The recognized-knob manifest is read from the planted tree and refused when unusable."""
    missing = tmp_path / "missing"
    _plant(missing)
    (missing / "packages/core/src/crawlutron/config/env_reader_keys.py").unlink()
    with pytest.raises(env_knob_table.SiteRefusal) as absent:
        env_knob_table.render(missing)
    assert absent.value.verdict == env_knob_table.MISSING_MANIFEST

    empty = tmp_path / "empty"
    _plant(empty)
    _write(
        empty,
        "packages/core/src/crawlutron/config/env_reader_keys.py",
        "RECOGNIZED_ENV_NAMES: frozenset[str] = frozenset()\n",
    )
    with pytest.raises(env_knob_table.SiteRefusal) as bare:
        env_knob_table.render(empty)
    assert bare.value.verdict == env_knob_table.MISSING_MANIFEST


def test_non_scalar_default_is_an_explicit_refusal_through_the_door(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A dict default refuses with its own verdict instead of str().

    Kills M-non-scalar-fallback: neutralizing the unsupported-default refusal
    lets str() be used instead of refusing.
    """
    _plant(
        tmp_path,
        sources={
            "packages/core/src/crawlutron/planted.py": (
                "from crawlutron.config.env import get_env_int\n"
                'VALUE = get_env_int("CRAWLUTRON_ALPHA", {"nested": "dict"})\n'
            )
        },
    )
    with pytest.raises(env_knob_table.SiteRefusal) as refused:
        env_knob_table.render(tmp_path)
    assert refused.value.verdict == env_knob_table.UNSUPPORTED_DEFAULT
    assert _door(tmp_path)([]) == 2
    output = capsys.readouterr().out
    assert env_knob_table.UNSUPPORTED_DEFAULT in output
    assert "Traceback" not in output


def test_readme_without_the_table_header_is_refused_through_the_door(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A README with no Configuration table header refuses with exit 2, never a traceback."""
    _plant(tmp_path, readme="# Planted\n\nNo table here.\n")
    with pytest.raises(env_knob_table.SiteRefusal) as refused:
        env_knob_table.render(tmp_path)
    assert refused.value.verdict == env_knob_table.TABLE_HEADER_MISSING
    assert _door(tmp_path)([]) == 2
    output = capsys.readouterr().out
    assert env_knob_table.TABLE_HEADER_MISSING in output
    assert "Traceback" not in output


def test_non_knob_constant_reader_arg_is_ignored_and_render_is_exact(tmp_path: pathlib.Path) -> None:
    """A non-prefix reader argument leaves the exact render and index unchanged.

    Kills M-prefix-guard: dropping the PREFIX check leaks NOT_A_KNOB into the
    site index, so the default_site_index equality reds.
    """
    clean = _plant(tmp_path / "clean")
    noisy = _plant(tmp_path / "noisy")
    _write(
        noisy,
        "packages/core/src/crawlutron/noise.py",
        "import os\nfrom crawlutron.config.env import get_env_int\n"
        'NOT_A_KNOB = get_env_int("NOT_A_KNOB", 9)\n'
        'OTHER = os.environ.get("NOT_A_KNOB")\n',
    )
    expected = _expected_readme([_row("CRAWLUTRON_ALPHA", "7", "CRAWLUTRON_ALPHA operator guidance.")])
    assert env_knob_table.render(clean) == expected
    assert env_knob_table.render(noisy) == expected
    assert set(default_site_index(noisy)) == {"CRAWLUTRON_ALPHA"}


def test_live_stale_copy_is_drift_and_render_repairs_only_the_given_copy(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Compare mode exits 1 with its pinned verdict; --render repairs the copy and leaves README."""
    live_before = read_file_text(env_knob_table.DOC)
    stale = tmp_path / "README.md"
    stale.write_text(
        live_before.replace("## Configuration\n", "## Configuration\n\nHand edit outside the table.\n", 1),
        encoding="utf-8",
    )
    assert read_file_text(stale) != live_before
    assert env_knob_table.main([], document=stale) == 1
    assert env_knob_table.DRIFT_VERDICT in capsys.readouterr().out
    assert read_file_text(env_knob_table.DOC) == live_before
    assert env_knob_table.main(["--render"], document=stale) == 0
    assert read_file_text(stale) == live_before
    assert read_file_text(env_knob_table.DOC) == live_before
    assert env_knob_table.main(["--render"], document=stale) == 0
    assert "README.md is already live" in capsys.readouterr().out
