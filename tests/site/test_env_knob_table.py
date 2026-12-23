"""README.md's Configuration table is the live env-census render; red first on main (22 vs 50 rows).
Mutants replay singly against pristine scratch copies; tracked README stays byte-identical."""

from __future__ import annotations

import ast
import pathlib

import pytest

from crawlutron.config.env_reader_keys import RECOGNIZED_ENV_NAMES
from scripts.site import env_knob_table
from scripts.walk_primitives import read_file_text

_TABLE_HEADER = "| Variable | Default | Meaning |"

_CACHE_FUNS = (
    env_knob_table._cached_field_defaults,
    env_knob_table._cached_field_names,
    env_knob_table._cached_field_meanings,
    env_knob_table._cached_read_sites,
)


def _clear_site_caches() -> None:
    for fun in _CACHE_FUNS:
        fun.cache_clear()


@pytest.fixture(autouse=True)
def _clear_site_caches_around_each_test():
    _clear_site_caches()
    yield
    _clear_site_caches()


def _table_variables(text: str) -> list[str]:
    """The knob names the table's Variable column names, in document order."""
    lines = text.splitlines()
    try:
        start = lines.index(_TABLE_HEADER)
    except ValueError:
        return []
    names: list[str] = []
    for line in lines[start + 1 :]:
        if not line.startswith("| "):
            break  # end of the table
        if not line.startswith("| `CRAWLUTRON_"):
            continue  # the divider row
        names.append(line.split("`")[1])
    return names


def test_readme_configuration_table_is_the_live_render() -> None:
    """The committed table is the generator's own render.

    Red first on main: 22 committed rows vs 50 census knobs; --render closes the gap.
    """
    assert read_file_text(env_knob_table.DOC) == env_knob_table.render()


def test_a_stale_table_reds_with_the_pinned_verdict(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A committed table that differs from the render exits 1, states its pinned
    verdict, and leaves the tracked README byte-identical."""
    stale = tmp_path / "README.md"
    stale.write_text(
        env_knob_table.render().replace("| `CRAWLUTRON_HOST` |", "| `CRAWLUTRON_HOST` | hand-written. |", 1),
        encoding="utf-8",
    )
    before = read_file_text(env_knob_table.DOC)
    status = env_knob_table.main([], document=stale)
    assert status == 1, "a stale table must fail the drift check"
    assert env_knob_table.DRIFT_VERDICT in capsys.readouterr().out
    assert read_file_text(env_knob_table.DOC) == before, "the tracked README must stay byte-identical"


def test_rendering_elsewhere_leaves_the_tracked_readme_untouched_and_is_idempotent(
    tmp_path: pathlib.Path,
) -> None:
    """``--render`` writes the target it is handed, never README.md, and a second
    run prints it already live."""
    target = tmp_path / "README.md"
    target.write_text("stale\n", encoding="utf-8")
    before = read_file_text(env_knob_table.DOC)
    assert env_knob_table.main(["--render"], document=target) == 0
    assert read_file_text(target) == env_knob_table.render()
    assert read_file_text(env_knob_table.DOC) == before
    assert env_knob_table.main(["--render"], document=target) == 0
    assert read_file_text(target) == env_knob_table.render()


def test_readme_table_names_are_exactly_the_recognized_env_names() -> None:
    """No ghost knob, no omitted knob: the table names the recognized set."""
    names = _table_variables(read_file_text(env_knob_table.DOC))
    assert len(names) == len(RECOGNIZED_ENV_NAMES)
    assert set(names) <= set(RECOGNIZED_ENV_NAMES)


def test_m1_deleting_one_row_reds_the_drift_gate(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """M1: a deleted table row is drift, not a silent no-op."""
    lines = env_knob_table.render().splitlines()
    victim = next(line for line in lines if line.startswith("| `CRAWLUTRON_HOST` |"))
    stale = "\n".join(line for line in lines if line != victim) + "\n"
    target = tmp_path / "README.md"
    target.write_text(stale, encoding="utf-8")
    before = read_file_text(env_knob_table.DOC)
    assert env_knob_table.main([], document=target) == 1
    out = capsys.readouterr().out
    assert env_knob_table.DRIFT_VERDICT in out
    assert read_file_text(env_knob_table.DOC) == before


def test_m2_phantom_knob_is_rejected(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    """M2: CRAWLUTRON_NO_SUCH_KNOB is not a reader knob; the table names must stay
    a subset of the recognized env names, and the drift gate must exit 1."""
    phantom = "| `CRAWLUTRON_NO_SUCH_KNOB` | unset | No such knob. |"
    lines = env_knob_table.render().splitlines()
    anchor = next(
        index for index, line in enumerate(lines) if line.startswith("| `CRAWLUTRON_ADAPTIVE_THROTTLING` |")
    )
    lines.insert(anchor + 1, phantom)
    target = tmp_path / "README.md"
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = read_file_text(env_knob_table.DOC)
    names = _table_variables(read_file_text(target))
    assert "CRAWLUTRON_NO_SUCH_KNOB" in names
    assert not set(names) <= set(RECOGNIZED_ENV_NAMES)
    assert env_knob_table.main([], document=target) == 1
    assert env_knob_table.DRIFT_VERDICT in capsys.readouterr().out
    assert read_file_text(env_knob_table.DOC) == before


def test_m3_drift_checker_exits_one_and_states_the_verdict(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """M3: a drift checker that exits 0 on drift, or that drops the pinned
    verdict, is red here: the row asserts exit 1 and the verbatim verdict."""
    target = tmp_path / "README.md"
    target.write_text(
        env_knob_table.render().replace(
            "| `CRAWLUTRON_LOG_LEVEL` |", "| `CRAWLUTRON_LOG_LEVEL` | hand-written. |", 1
        ),
        encoding="utf-8",
    )
    before = read_file_text(env_knob_table.DOC)
    assert env_knob_table.main([], document=target) == 1
    verdict_out = capsys.readouterr().out
    assert env_knob_table.DRIFT_VERDICT in verdict_out
    assert read_file_text(env_knob_table.DOC) == before


def _render_with_synthetic_reader(tmp_path, monkeypatch, filename, content):
    """Write one synthetic app module, route the reader walk through it, and render."""
    synthetic = tmp_path / filename
    synthetic.write_text(content, encoding="utf-8")

    def fake_discovered(_root, _pattern, _include_content=False):
        return (synthetic,)

    monkeypatch.setattr(env_knob_table, "discovered_files", fake_discovered)
    try:
        return env_knob_table.render()
    finally:
        _clear_site_caches()


def test_reader_call_with_no_args_is_not_a_knob(tmp_path, monkeypatch):
    """Line 117: a get_env_* call with no arguments is not a knob read.

    The reader detector walks every app module; a reader call carrying no
    name argument must be skipped (return None), never treated as a knob.
    """
    rendered = _render_with_synthetic_reader(
        tmp_path,
        monkeypatch,
        "synthetic_noargs.py",
        "from crawlutron.config.env import get_env_int\nRESULT = get_env_int()\n",
    )
    assert "| `CRAWLUTRON_BASE_URL` |" in rendered


def test_non_knob_constant_reader_arg_is_skipped(tmp_path, monkeypatch):
    """Line 123: a reader call whose name is not a CRAWLUTRON_* knob is skipped.

    A constant first argument that does not share the knob prefix is not a
    recognized environment knob, so the detector returns None for it.
    """
    rendered = _render_with_synthetic_reader(
        tmp_path,
        monkeypatch,
        "synthetic_nonknob.py",
        'from crawlutron.config.env import get_env_int\nRESULT = get_env_int("NOT_A_KNOB", 5)\n',
    )
    assert "| `CRAWLUTRON_BASE_URL` |" in rendered


def test_service_port_missing_raises_refusal(tmp_path, monkeypatch):
    """Line 162: _service_port refuses when deployment.py holds no _SERVICE_PORT.

    CRAWLUTRON_BASE_URL has no read-site default, so render resolves it through
    _service_port; a deployment module without the port constant is refused.
    """
    real_canonical = env_knob_table.canonical_tree

    def fake_canonical(path):
        if path.name == "deployment.py" and "crawlutron" in str(path):
            return ast.parse("x = 1\n")
        return real_canonical(path)

    monkeypatch.setattr(env_knob_table, "canonical_tree", fake_canonical)
    try:
        with pytest.raises(env_knob_table.SiteRefusal) as raised:
            env_knob_table.render()
        assert env_knob_table.DRIFT_VERDICT in str(raised.value)
    finally:
        _clear_site_caches()


def test_format_default_falls_back_to_str_for_non_scalar_default(monkeypatch):
    """Line 223: _format_default falls back to str() for a non-scalar default.

    A CrawlerSettings field whose default is neither bool/int/float/str/tuple
    (e.g. a mapping) reaches the _format_default fallback branch.
    """
    monkeypatch.setattr(env_knob_table, "_cached_field_defaults", lambda: {"host": {"nested": "dict"}})
    try:
        rendered = env_knob_table.render()
    finally:
        _clear_site_caches()
    assert "'nested': 'dict'" in rendered or "{'nested': 'dict'}" in rendered


def test_meaning_for_uses_read_site_comment_default(tmp_path, monkeypatch):
    """Line 239: _meaning_for returns the comment above a non-field read site.

    CRAWLUTRON_WORKERS is not a CrawlerSettings field; when its read site has
    a comment directly above it, that comment becomes the meaning cell.
    """
    synthetic = tmp_path / "synthetic_workers.py"
    synthetic.write_text("# rearms the worker pool\nx = 1\n", encoding="utf-8")

    monkeypatch.setattr(
        env_knob_table,
        "_cached_read_sites",
        lambda: {"CRAWLUTRON_WORKERS": (synthetic, 2, 1)},
    )
    try:
        rendered = env_knob_table.render()
    finally:
        _clear_site_caches()
    assert "rearms the worker pool" in rendered


def test_render_refuses_readme_without_table_header(tmp_path, monkeypatch):
    """M-RENDER-REFUSAL (lines 257-258): render refuses a README that carries no table header."""
    headerless = tmp_path / "README.md"
    headerless.write_text("# Configuration\n\nSome prose.\n", encoding="utf-8")
    monkeypatch.setattr(env_knob_table, "DOC", headerless)
    with pytest.raises(env_knob_table.SiteRefusal) as raised:
        env_knob_table.render()
    assert env_knob_table.DRIFT_VERDICT in str(raised.value)
