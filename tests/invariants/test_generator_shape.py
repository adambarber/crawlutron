"""The write classifier: a module is a generator only when it writes a declared document."""

from __future__ import annotations

import pathlib

import pytest

from scripts.site.declarations import declared_documents
from scripts.site.generator_shape import binds_a_document
from tests._walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT


def test_the_sweep_classifies_by_the_write_not_by_a_variable_name() -> None:
    """Kills a name-keyed sweep in both directions, measured on planted sources, no tree writes.

    Mutant: a ``{"DOC", "DOCUMENT"}`` allow-list misses a renderer calling its target ``PAGE``
    and credits ``DOC = []`` beside a ``main`` that writes nothing.
    """
    documents = frozenset({"docs/x.md"})
    assert binds_a_document(
        'import pathlib\nPAGE = pathlib.Path("docs/x.md")\ndef main():\n    PAGE.write_text("x")\n',
        documents=documents,
    ), "a renderer that names its target PAGE is invisible to a name-keyed sweep"
    assert not binds_a_document(
        'DOC = []\ndef main():\n    print("nothing written")\n', documents=documents
    ), "an empty placeholder beside a main that writes nothing is not a generator"


_SWEEP_SHAPES = (
    (
        "helper write",
        "import pathlib\nDOC = pathlib.Path('data/target.toml')\n"
        "def _write(path):\n    path.write_text('x')\n"
        "def main():\n    _write(DOC)\n",
        frozenset({"data/target.toml"}),
        True,
    ),
    (
        "open write",
        "import pathlib\nDOC = pathlib.Path('data/target.yml')\n"
        "def main():\n    with open(DOC, 'w') as handle:\n        handle.write('x')\n",
        frozenset({"data/target.yml"}),
        True,
    ),
    (
        "boolop receiver",
        "import pathlib\nDOC = pathlib.Path('docs/x.md')\n"
        "def main(document=None):\n    (document or DOC).write_text('x')\n",
        frozenset({"docs/x.md"}),
        True,
    ),
    (
        "door with declared path",
        "import pathlib\nDOC = pathlib.Path('docs/x.md')\n"
        "def main():\n    compare_or_render(['--render'], path=DOC, generated='', verdict='v')\n",
        frozenset({"docs/x.md"}),
        True,
    ),
    (
        "door with no document",
        "def main():\n    compare_or_render(['--render'], generated='', verdict='v')\n",
        frozenset({"docs/x.md"}),
        False,
    ),
    (
        "door with a non-document path",
        "def main():\n"
        "    compare_or_render(['--render'], path='data/other.toml', generated='', verdict='v')\n",
        frozenset({"docs/x.md"}),
        False,
    ),
)


@pytest.mark.parametrize(
    ("source", "documents", "expected"),
    [row[1:] for row in _SWEEP_SHAPES],
    ids=[row[0] for row in _SWEEP_SHAPES],
)
def test_the_write_arm_recognises_each_measured_shape(
    source: str, documents: frozenset[str], expected: bool
) -> None:
    """The write arm follows the act through helpers, open and BoolOp, and checks the roster."""
    assert binds_a_document(source, documents=documents) is expected


@pytest.mark.parametrize("suffix", (".toml", ".yml", ".json"))
def test_a_literal_target_of_any_suffix_is_found_when_declared(suffix: str) -> None:
    """The suffix list is gone: the declared roster decides, whatever the extension."""
    target = f"data/target{suffix}"
    source = f"import pathlib\nDOC = pathlib.Path('{target}')\ndef main():\n    DOC.write_text('x')\n"
    assert binds_a_document(source, documents=frozenset({target}))


def test_a_python_projection_without_a_declaration_stays_quiet() -> None:
    """``generate_taxonomies`` writes projections nobody declared as generated documents."""
    declared = set(declared_documents())
    source = read_file_text(REPO_ROOT / "scripts/generate_taxonomies.py")
    assert not binds_a_document(source, documents=declared)
    pin_source = read_file_text(REPO_ROOT / "scripts/pin_verify.py")
    assert not binds_a_document(pin_source, documents=declared)


def test_an_unreadable_declaration_head_is_not_silently_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a vanished file is empty; an unreadable tracked head must surface, not drop its doc."""

    def denied(path: pathlib.Path, limit: int) -> str:
        del path, limit
        raise PermissionError("denied")

    monkeypatch.setattr("scripts.site.declarations.read_head_text", denied)
    with pytest.raises(PermissionError):
        declared_documents()
