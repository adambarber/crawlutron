"""Hostile TOML shapes for the release pin and metadata planner."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest

from scripts import render_release_pins
from scripts.requirement_parse import RequirementOperator, normalize_name, parse_requirement
from scripts.toml_document import KeyPath, TextEdit, TomlTableHeader, lex_toml
from tests._walk_primitives import read_file_text
from tests.release._pin_tree import (
    CLASSIFIER_BLOCK,
    CLASSIFIERS,
    URLS_BLOCK,
    project,
    write_tree,
)
from utils.paths import file_bytes

URLS = (("Homepage", "https://example.invalid/sample"), ("Issues", "https://example.invalid/sample/issues"))


def _member(root: Path, text: str, *, path: str = "packages/core") -> Path:
    target = root / path / "pyproject.toml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target


def _manager(root: Path, text: str) -> Path:
    target = root / "pyproject.toml"
    target.write_text(text, encoding="utf-8")
    return target


def _bytes(root: Path) -> dict[str, bytes]:
    return {
        name: file_bytes(root / name)
        for name in (
            "pyproject.toml",
            "packages/core/pyproject.toml",
            "packages/extract/pyproject.toml",
            "SECURITY.md",
        )
        if (root / name).exists()
    }


def _assert_nested_table_refused(tmp_path: Path, member_text: str, expected: str) -> None:
    """Assert a nested table header is refused with no writes, via render and check."""
    _member(tmp_path, member_text)
    before = _bytes(tmp_path)
    with pytest.raises(ValueError) as raised:
        render_release_pins.render(tmp_path)
    assert str(raised.value) == expected
    assert _bytes(tmp_path) == before
    with pytest.raises(ValueError) as checked:
        render_release_pins.check(tmp_path)
    assert str(checked.value) == expected


def test_absent_project_manifest_refuses_with_the_named_message(tmp_path: Path) -> None:
    """Kills mutant: rendering metadata into a manifest that declares no [project] table."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    member = _member(tmp_path, '[tool.demo]\nname = "sample-core"\n')
    with pytest.raises(
        ValueError, match=r"packages/core/pyproject\.toml: manifest declares no \[project\] table"
    ):
        render_release_pins.render(tmp_path)
    assert "classifiers" not in read_file_text(member)


@pytest.mark.parametrize(
    "text",
    [
        'project = { name = "sample-core", version = "0.6.0", dependencies = [] }\n',
        'project.name = "sample-core"\nproject.version = "0.6.0"\nproject.dependencies = []\n',
    ],
    ids=["inline-project", "dotted-project-only"],
)
def test_inline_or_dotted_only_project_fails_closed_named(tmp_path: Path, text: str) -> None:
    """Kills mutant: accepting an inline/dotted project as the explicit [project] table."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    _member(tmp_path, text)
    expected = (
        "packages/core/pyproject.toml: unsupported TOML spelling for owned metadata: "
        "project is not a [project] table"
    )
    with pytest.raises(ValueError) as raised:
        render_release_pins.check(tmp_path)
    assert str(raised.value) == expected


def test_invalid_toml_is_plain_value_error_with_label_prefix(tmp_path: Path) -> None:
    """Kills mutant: leaking tomllib.TOMLDecodeError or a lexer error before parse."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    _member(tmp_path, '[project]\nname = "unterminated\n')
    with pytest.raises(ValueError) as raised:
        render_release_pins.check(tmp_path)
    assert type(raised.value) is ValueError
    text = str(raised.value)
    assert text.startswith("packages/core/pyproject.toml: not valid TOML:")


def test_scalar_dependencies_refused_as_not_a_toml_array(tmp_path: Path) -> None:
    """Kills mutant: scalar project.dependencies accepted instead of a TOML array."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    member = tmp_path / "packages/core/pyproject.toml"
    member.write_text(
        '[project]\nname = "sample-core"\nversion = "0.6.0"\ndependencies = "not-an-array"\n',
        encoding="utf-8",
    )
    before = {path: file_bytes(path) for path in (tmp_path / "pyproject.toml", member)}
    expected = "packages/core/pyproject.toml: project.dependencies is not a TOML array statement"
    with pytest.raises(ValueError) as raised:
        render_release_pins.check(tmp_path)
    assert str(raised.value) == expected
    assert {path: file_bytes(path) for path in before} == before


def test_classifiers_line_replacement_replaces_trailing_comment_and_keeps_neighbours(
    tmp_path: Path,
) -> None:
    """Kills mutant: leaving the owned line's trailing comment or duplicating classifiers."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    text = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        'classifiers = ["old"] # owned trailing note\n'
        'dependencies = ["sample-extract>=0.6.0"]\n'
        "# outside project comment\n\n"
        "[project.urls]\n"
        'Homepage = "https://old.invalid"\n'
        "# owned urls comment\n"
        'Issues = "https://old.invalid/issues"\n'
        "\n[tool.demo]\n# kept\nvalue = 1\n"
    )
    member = _member(tmp_path, text)
    render_release_pins.render(tmp_path)
    rendered = read_file_text(member)
    assert "# owned trailing note" not in rendered
    assert "# owned urls comment" not in rendered
    assert "# outside project comment" in rendered
    assert "# kept" in rendered
    assert rendered.count("\nclassifiers = [\n") == 1
    parsed = project(member)
    assert parsed["classifiers"] == list(CLASSIFIERS)
    assert parsed["urls"] == dict(URLS)


def test_inline_urls_statement_is_deleted_and_canonical_table_appended(tmp_path: Path) -> None:
    """Kills mutant: replacing an inline urls statement in place with a table header."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    text = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        'dependencies = ["sample-extract>=0.6.0"]\n'
        'urls = { Homepage = "https://old.invalid" } # inline owned\n'
        "\n[tool.demo]\nkeep = 1\n"
    )
    member = _member(tmp_path, text)
    render_release_pins.render(tmp_path)
    rendered = read_file_text(member)
    assert "https://old.invalid" not in rendered
    assert "inline owned" not in rendered
    assert rendered.endswith(URLS_BLOCK)
    assert "\n[tool.demo]\nkeep = 1\n" in rendered
    assert project(member)["urls"] == dict(URLS)


def test_dotted_url_statements_are_deleted_and_canonical_table_appended(tmp_path: Path) -> None:
    """Kills mutant: only deleting the exact urls key, leaving dotted Homepage statements."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    text = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        'dependencies = ["sample-extract>=0.6.0"]\n'
        'urls.Homepage = "https://old.invalid"\n'
        'urls.Issues = "https://old.invalid/issues"\n'
        "\n[tool.demo]\nkeep = 1\n"
    )
    member = _member(tmp_path, text)
    render_release_pins.render(tmp_path)
    rendered = read_file_text(member)
    assert "https://old.invalid" not in rendered
    assert "[project.urls]\nHomepage =" in rendered
    assert "\n[tool.demo]\nkeep = 1\n" in rendered
    assert project(member)["urls"] == dict(URLS)


def test_missing_urls_append_does_not_add_unowned_blank_bytes(tmp_path: Path) -> None:
    """Kills mutant: inserting a blank-line prefix outside the owned appended table."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    original = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        'dependencies = ["sample-extract>=0.6.0"]\n'
        "\n[tool.demo]\nkeep = 1\n"
    )
    _member(tmp_path, original)
    render_release_pins.render(tmp_path)
    rendered = read_file_text(tmp_path / "packages/core/pyproject.toml")
    assert rendered == original + URLS_BLOCK


def test_crlf_bytes_survive_outside_owned_spans_and_canonical_blocks_use_crlf(tmp_path: Path) -> None:
    """Kills mutant: normalising CRLF to LF through text reads or canonical blocks."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    original = (
        '[project]\r\nname = "sample-core"\r\nversion = "0.6.0"\r\n'
        'classifiers = ["old"]\r\n'
        'dependencies = ["sample-extract>=0.5.0", "other-pin==1.0.0"]\r\n'
        "# keep crlf comment\r\n\r\n"
        "[project.urls]\r\n"
        'Homepage = "https://old.invalid"\r\n'
    )
    member = _member(tmp_path, original)
    render_release_pins.render(tmp_path)
    rendered_bytes = file_bytes(member).decode("utf-8")
    assert "\r\n" in rendered_bytes
    assert rendered_bytes.replace("\r\n", "").find("\n") == -1
    assert "# keep crlf comment\r\n" in rendered_bytes
    assert '"sample-extract>=0.6.0", "other-pin==1.0.0"' in rendered_bytes
    assert CLASSIFIER_BLOCK.replace("\n", "\r\n") in rendered_bytes
    assert URLS_BLOCK.replace("\n", "\r\n") in rendered_bytes
    assert "https://old.invalid" not in rendered_bytes


@pytest.mark.parametrize(
    ("dependency", "expected"),
    [
        ('"sample-core[extra]>=0.5.0"', '"sample-core[extra]>=0.6.0"'),
        (
            "'sample_core == 0.5.0 ; python_version > \"3.10\"'",
            "'sample_core == 0.6.0 ; python_version > \"3.10\"'",
        ),
        ('"sample.core>=0.5.0"', '"sample.core>=0.6.0"'),
    ],
    ids=["extras", "literal-whitespace-marker", "name-dots-canonicalized"],
)
def test_internal_pin_rewrites_only_version_bytes_preserving_spelling(
    tmp_path: Path, dependency: str, expected: str
) -> None:
    """Kills mutant: rebuilding a requirement string and losing extras/spacing/style."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    text = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        f"dependencies = [{dependency}]\n"
        f"{URLS_BLOCK}"
    )
    member = _member(tmp_path, text)
    render_release_pins.render(tmp_path)
    rendered = read_file_text(member)
    assert expected in rendered
    assert render_release_pins.check(tmp_path) == []


@pytest.mark.parametrize(
    "dependency",
    [
        '"sample-core-extra>=0.5.0"',
        '"sample-corex>=0.5.0"',
        '"my-sample-core>=0.5.0"',
    ],
    ids=["suffix-name", "prefix-name", "unknown-member"],
)
def test_pin_lookalike_names_are_byte_preserved(tmp_path: Path, dependency: str) -> None:
    """Kills mutant: matching a member name by substring instead of the parsed name."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    text = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        f"dependencies = [{dependency}]\n"
        f"{URLS_BLOCK}"
    )
    _member(tmp_path, text)
    render_release_pins.render(tmp_path)
    rendered = read_file_text(tmp_path / "packages/core/pyproject.toml")
    assert f"dependencies = [{dependency}]" in rendered


def test_unrenderable_internal_pin_forms_are_refused(tmp_path: Path) -> None:
    """Kills mutant: accepting an internal pin operator outside >=/==."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    text = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        'dependencies = ["sample-extract~=0.5.0"]\n'
        f"{URLS_BLOCK}"
    )
    _member(tmp_path, text)
    with pytest.raises(ValueError) as raised:
        render_release_pins.check(tmp_path)
    assert str(raised.value) == (
        "packages/core/pyproject.toml: internal pin 'sample-extract~=0.5.0' is not a >=/== pin"
    )


def test_multiline_array_pins_pair_with_their_item_spans(tmp_path: Path) -> None:
    """Kills mutant: rewriting the whole dependencies statement and dropping array comments."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    text = (
        '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
        f"{CLASSIFIER_BLOCK}"
        "dependencies = [\n"
        "  # keep pin comment\n"
        '  "sample-extract>=0.5.0",\n'
        "]\n"
        f"{URLS_BLOCK}"
    )
    member = _member(tmp_path, text)
    render_release_pins.render(tmp_path)
    rendered = read_file_text(member)
    assert "# keep pin comment" in rendered
    assert '"sample-extract>=0.6.0"' in rendered


def test_render_invokes_the_preservation_oracle_for_every_manifest(tmp_path: Path) -> None:
    """Kills mutant: skipping assert_preserved via the approved public manifest_oracle seam."""
    write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    original = render_release_pins.assert_preserved
    seen: list[str] = []

    def witness(
        before: str, after: str, owned: Iterable[KeyPath], label: str, edits: Sequence[TextEdit] = ()
    ) -> None:
        seen.append(label)
        original(before, after, owned, label, edits=edits)

    render_release_pins.rendered_files(tmp_path, manifest_oracle=witness)
    assert seen == [
        "pyproject.toml",
        "packages/core/pyproject.toml",
        "packages/extract/pyproject.toml",
    ]


def test_all_manifests_are_validated_before_the_first_write(tmp_path: Path) -> None:
    """Kills mutant: writing the first member before a later member's refusal."""
    write_tree(tmp_path, pin=">=0.5.0", security_line="0.5")
    _member(tmp_path, '[project]\nname = "broken"\n', path="packages/extract")
    before = _bytes(tmp_path)
    with pytest.raises(
        ValueError, match="not valid TOML|project dependencies|array statement|manifest declares"
    ):
        render_release_pins.render(tmp_path)
    assert _bytes(tmp_path) == before


def test_requirement_parser_typed_operators_canonical_names_and_lookalikes() -> None:
    """Kills mutant: regex-like substring matching accepting ~= or partial names."""
    ge = parse_requirement('sample_core[x] >=0.5.0 ; sys_platform == "linux"')
    assert ge is not None
    assert ge.name == "sample-core"
    assert ge.operator is RequirementOperator.GE
    assert ge.version == "0.5.0"
    eq = parse_requirement("sample-core==0.5.0")
    assert eq is not None
    assert eq.operator is RequirementOperator.EQ
    assert parse_requirement("sample-core~=0.5.0") is None
    assert parse_requirement("sample-core>=0.5.0,<1") is None
    assert parse_requirement("sample-core") is None
    leading = parse_requirement("  sample-core >=0.5.0")
    assert leading is not None and leading.name == "sample-core" and leading.version == "0.5.0"
    assert parse_requirement("") is None
    assert parse_requirement(">=0.5.0") is None
    assert parse_requirement("sample-core[extra>=0.5.0") is None
    assert parse_requirement("sample-core>=") is None
    assert normalize_name("A__b..C--d") == "a-b-c-d"


def test_parse_requirement_operator_and_typed_fields() -> None:
    """Kills mutant: returning strings for operator/name instead of typed values."""
    parsed = parse_requirement("sample-core>=0.5.0")
    assert parsed is not None
    assert type(parsed.operator) is RequirementOperator
    assert parsed.version_start == 13 and parsed.version_end == 18
    assert type(parsed.name) is str


def test_table_region_and_find_contracts_on_member_document() -> None:
    """Kills mutant: exposing relative key paths or a header-only table region."""
    text = '[project]\nclassifiers = ["a"]\ndependencies = []\n[project.urls]\nHomepage = "x"\n\n[tool]\n'
    document = lex_toml(text)
    assert document.find(KeyPath(("project", "classifiers")))[0].path.segments == ("project", "classifiers")
    assert len(document.descendants(KeyPath(("project", "urls")))) == 2
    assert document.key_value_spans(KeyPath(("project", "urls", "Homepage")))[0].start < len(text)
    header = next(
        statement
        for statement in document.statements
        if isinstance(statement, TomlTableHeader) and statement.path == KeyPath(("project", "urls"))
    )
    region = document.table_region(header)
    assert text[region.start : region.end] == '[project.urls]\nHomepage = "x"\n'


_PROJECT_HEAD = '[project]\nname = "sample-core"\nversion = "0.6.0"\n'
_DEPENDENCIES = 'dependencies = ["sample-extract>=0.6.0"]\n'


def _shape(
    *,
    classifiers: str = CLASSIFIER_BLOCK,
    dependencies: str = _DEPENDENCIES,
    project_extra: str = "",
    urls: str = URLS_BLOCK,
    tail: str = "",
) -> str:
    """One member manifest with the supplied owned-metadata spelling in place."""
    return _PROJECT_HEAD + classifiers + dependencies + project_extra + urls + tail


@pytest.mark.parametrize(
    ("member_text", "child"),
    [
        (_shape(tail='[project.classifiers.sub]\nDocs = "test"\n'), "project.classifiers.sub"),
        (
            _shape(tail='[project."classifiers".sub]\nDocs = "test"\n'),
            "project.classifiers.sub",
        ),
        (_shape(tail='[project."classifiers"]\nDocs = "test"\n'), "project.classifiers"),
        (_shape(tail='[project.classifiers]\nDocs = "test"\n'), "project.classifiers"),
        (_shape(project_extra='classifiers.sub = "x"\n'), "project.classifiers.sub"),
        (_shape(classifiers='classifiers = { sub = "x" }\n'), "project.classifiers.sub"),
        (
            _shape(tail='[[project.classifiers.sub]]\nDocs = "test"\n'),
            "project.classifiers.sub",
        ),
        (_shape(tail='[project.dependencies.sub]\nName = "test"\n'), "project.dependencies.sub"),
        (
            _shape(tail='[project."dependencies".sub]\nName = "test"\n'),
            "project.dependencies.sub",
        ),
        (_shape(tail='[project.dependencies]\nName = "test"\n'), "project.dependencies"),
        (_shape(tail='[project."dependencies"]\nName = "test"\n'), "project.dependencies"),
        (
            _shape(project_extra='dependencies.sub = "x"\n'),
            "project.dependencies.sub",
        ),
        (
            _shape(tail='[[project.dependencies.sub]]\nName = "test"\n'),
            "project.dependencies.sub",
        ),
        (
            _shape(dependencies='dependencies = { sub = "x" }\n'),
            "project.dependencies.sub",
        ),
        (_shape(tail='[project.urls.sub]\nDocs = "https://old.invalid"\n'), "project.urls.sub"),
        (_shape(tail='[[project.urls.sub]]\nDocs = "https://old.invalid"\n'), "project.urls.sub"),
        (_shape(tail='[project."urls".sub]\nDocs = "https://old.invalid"\n'), "project.urls.sub"),
        (_shape(tail='[project."urls"]\nDocs = "https://old.invalid"\n'), "project.urls"),
        (
            _shape(project_extra='urls.sub.Docs = "https://old.invalid"\n'),
            "project.urls.sub.Docs",
        ),
        (
            _shape(project_extra='urls.sub = { Docs = "https://old.invalid" }\n'),
            "project.urls.sub",
        ),
        (
            _shape(urls='urls = { sub = { Docs = "https://old.invalid" } }\n'),
            "project.urls.sub",
        ),
        (
            _shape(urls='[project.urls]\nsub = { Docs = "https://old.invalid" }\n'),
            "project.urls.sub",
        ),
        (
            _shape(
                classifiers="",
                tail='[project.classifiers]\nDocs = "test"\n[project.classifiers]\nMore = "test"\n',
            ),
            "project.classifiers",
        ),
        (
            _shape(
                urls="",
                tail='[project.urls]\nDocs = "https://old.invalid"\n[project.urls]\nMore = "https://old.invalid"\n',
            ),
            "project.urls",
        ),
    ],
)
def test_unsupported_owned_metadata_spellings_are_refused_without_writes(
    tmp_path: Path, member_text: str, child: str
) -> None:
    """Kills mutants M-OWNED-NOOP, M-OWNED-STARTS and M-OWNED-NOKV across every statement kind."""
    write_tree(tmp_path, pin=">=0.6.0", security_line="0.6")
    owned = ".".join(child.split(".")[:2])
    expected = (
        "packages/core/pyproject.toml: unsupported TOML spelling for owned metadata: "
        f"{owned} cannot contain nested table {child}"
    )
    _assert_nested_table_refused(tmp_path, member_text, expected)
