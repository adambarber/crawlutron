"""Typed compose-volume grammar and scratch-mount roster contract rows (#2467)."""

from __future__ import annotations

import pytest

from tests._probe_counters import ProbedText
from tests.ci._compose_volume_docs import compose_document as _doc
from tests.ci._compose_volume_docs import one_document as _one
from tests.ci._egress_mounts import (
    ComposeMountType,
    ComposeVolumeError,
    ComposeVolumeOption,
    ComposeVolumeSyntax,
    ContainerTarget,
    LongVolumeBinding,
    ShortVolumeBinding,
    parse_compose_volume,
    scratch_mount_targets,
)

_LOGS = "${COMPOSE_LOGS_DIR:-./logs}"
_CACHE = "${COMPOSE_CACHE_DIR:-./cache}"
_AT = "docker-compose.yml: service 'app' volumes[0]: "
_LITERAL = "compose volume target '${TARGET}' must be a literal container path"
_RO = "compose volume long syntax read_only must be a boolean or one of true/yes/on/false/no/off, got "
_O = ComposeVolumeOption
_T = ComposeMountType


def _entry(spec: str, reason: str) -> str:
    return f"compose volume entry {spec!r} has {reason}"


def _long(reason: str) -> str:
    return f"compose volume long syntax {reason}"


def _missing(*targets: str) -> str:
    return f"compose files missing scratch bind mounts for {', '.join(targets)}"


def _sb(
    source: str | None,
    target: str,
    options: tuple[ComposeVolumeOption, ...] = (),
    read_only: bool = False,
) -> ShortVolumeBinding:
    return ShortVolumeBinding(source, ContainerTarget.parse(target), options, read_only)


def _lb(
    mount_type: ComposeMountType,
    source: str | None,
    target: str,
    read_only: bool = False,
) -> LongVolumeBinding:
    return LongVolumeBinding(mount_type, source, ContainerTarget.parse(target), read_only)


@pytest.mark.parametrize(
    ("spelling", "option", "read_only"),
    [
        ("ro", _O.RO, True),
        ("rw", _O.RW, False),
        ("z", _O.SELINUX_SHARED, False),
        ("Z", _O.SELINUX_PRIVATE, False),
        ("nocopy", _O.NOCOPY, False),
        ("cached", _O.CACHED, False),
        ("delegated", _O.DELEGATED, False),
        ("consistent", _O.CONSISTENT, False),
        ("rprivate", _O.RPRIVATE, False),
        ("private", _O.PRIVATE, False),
        ("rshared", _O.RSHARED, False),
        ("shared", _O.SHARED, False),
        ("rslave", _O.RSLAVE, False),
        ("slave", _O.SLAVE, False),
    ],
)
def test_every_short_option_parses_to_its_typed_member(
    spelling: str, option: ComposeVolumeOption, read_only: bool
) -> None:
    """Kills unknown-option-ignored, empty-option-accepted and read-only-flag-lost mutants."""
    binding = parse_compose_volume(f"./logs:/app/logs:{spelling}")
    assert binding == _sb("./logs", "/app/logs", (option,), read_only)
    assert type(binding) is ShortVolumeBinding


@pytest.mark.parametrize(
    ("spelling", "options", "read_only"),
    [
        ("ro,z", (_O.RO, _O.SELINUX_SHARED), True),
        ("ro,Z", (_O.RO, _O.SELINUX_PRIVATE), True),
        ("rw,cached", (_O.RW, _O.CACHED), False),
        ("ro,delegated", (_O.RO, _O.DELEGATED), True),
        ("cached,ro", (_O.CACHED, _O.RO), True),
        ("Z,nocopy", (_O.SELINUX_PRIVATE, _O.NOCOPY), False),
        ("delegated,z", (_O.DELEGATED, _O.SELINUX_SHARED), False),
        ("ro,rw", (_O.RO, _O.RW), False),
        ("rw,ro", (_O.RW, _O.RO), True),
        ("ro,ro", (_O.RO, _O.RO), True),
    ],
)
def test_short_option_combinations_keep_order_duplicates_and_last_ro_rw(
    spelling: str, options: tuple[ComposeVolumeOption, ...], read_only: bool
) -> None:
    """Kills options-dedup-or-sorted and rw-does-not-clear-ro mutants."""
    binding = parse_compose_volume(f"./logs:/app/logs:{spelling}")
    assert binding == _sb("./logs", "/app/logs", options, read_only)


@pytest.mark.parametrize(
    ("spec", "source", "target"),
    [
        (f"{_LOGS}:/app/logs", _LOGS, "/app/logs"),
        ("${ROOT:-${FALLBACK:-./cache}}:/app/cache", "${ROOT:-${FALLBACK:-./cache}}", "/app/cache"),
        ("${A:-{x}}:/app/logs", "${A:-{x}}", "/app/logs"),
    ],
)
def test_short_env_defaults_keep_top_level_colons_outside_braces(spec: str, source: str, target: str) -> None:
    """Kills brace-blind-colon-split mutants: no-colon nested and literal-brace defaults stay one field."""
    assert parse_compose_volume(spec) == _sb(source, target)


@pytest.mark.parametrize(
    ("spec", "source", "target"),
    [
        ("${A:+alt}:/app/logs", "${A:+alt}", "/app/logs"),
        ("${A:?err}:/app/logs", "${A:?err}", "/app/logs"),
        ("${A:-${B:+alt}}:/app/logs", "${A:-${B:+alt}}", "/app/logs"),
        ("${A:-${B:?err}}:/app/logs", "${A:-${B:?err}}", "/app/logs"),
    ],
)
def test_short_colon_operators_accept_plus_question_and_nested_interpolation(
    spec: str, source: str, target: str
) -> None:
    """Kills colon-operator-dash-only mutant: :+ and :? operators accept at top level and nested."""
    assert parse_compose_volume(spec) == _sb(source, target)


@pytest.mark.parametrize(
    "spec",
    ["${A:-x:-y}:/app/logs", "${A:-{x:-y}}:/app/logs"],
    ids=["second-operator-colon", "literal-brace-colon"],
)
def test_short_colon_second_operator_and_literal_brace_colon_are_refused(spec: str) -> None:
    """Kills operator-allowed-not-cleared and literal-brace-operator-allowed mutants: exact refusals."""
    with pytest.raises(ComposeVolumeError) as caught:
        parse_compose_volume(spec)
    assert str(caught.value) == _entry(spec, "a colon inside interpolation")


def test_short_nested_interpolation_2000_deep_preserves_default_and_linear_reads() -> None:
    """Kills brace-depth-reset and quadratic-slice spec[index:][0] read mutants on 2000-deep defaults."""
    source = "${A:-" * 2000 + "x" + "}" * 2000
    spec = f"{source}:/app/cache"
    counted = ProbedText(spec)
    assert parse_compose_volume(counted) == _sb(source, "/app/cache")
    assert sum(counted.probes) == len(spec)


@pytest.mark.parametrize(
    ("spec", "source", "target", "options", "read_only"),
    [
        ("/app/logs", None, "/app/logs", (), False),
        ("./logs:/app/logs", "./logs", "/app/logs", (), False),
        ("/app/logs:ro", "/app/logs", "ro", (), False),
        (r"C:\cache:/app/cache:ro", r"C:\cache", "/app/cache", (_O.RO,), True),
        ("C:/cache:/app/cache", "C:/cache", "/app/cache", (), False),
        ("a:b", "a", "b", (), False),
    ],
)
def test_short_anonymous_named_owner_quirk_and_windows_drive_forms(
    spec: str,
    source: str | None,
    target: str,
    options: tuple[ComposeVolumeOption, ...],
    read_only: bool,
) -> None:
    """Kills anonymous-target, field-swap and windows-drive-blind mutants."""
    assert parse_compose_volume(spec) == _sb(source, target, options, read_only)
    assert [(member.name, member.value) for member in ComposeVolumeSyntax] == [
        ("SHORT", "short"),
        ("LONG", "long"),
    ]


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        (
            {"type": "bind", "source": _LOGS, "target": "/app/logs"},
            _lb(_T.BIND, _LOGS, "/app/logs"),
        ),
        ({"type": "volume", "target": "/data"}, _lb(_T.VOLUME, None, "/data")),
        (
            {"type": "volume", "source": "named", "target": "/data"},
            _lb(_T.VOLUME, "named", "/data"),
        ),
        ({"type": "tmpfs", "target": "/run/data"}, _lb(_T.TMPFS, None, "/run/data")),
        ({"type": "cluster", "source": "c", "target": "/c"}, _lb(_T.CLUSTER, "c", "/c")),
        ({"type": "npipe", "source": "p", "target": "/p"}, _lb(_T.NPIPE, "p", "/p")),
        ({"type": "image", "source": "i", "target": "/i"}, _lb(_T.IMAGE, "i", "/i")),
        (
            {
                "type": "volume",
                "target": "/data",
                "read_only": True,
                "consistency": "cached",
                "volume": {"nocopy": True},
            },
            _lb(_T.VOLUME, None, "/data", True),
        ),
    ],
)
def test_long_syntax_mount_types_sources_and_extra_keys(
    entry: dict[str, object], expected: LongVolumeBinding
) -> None:
    """Kills long-syntax-skip, long-type-check-dropped and extras-refusal mutants."""
    binding = parse_compose_volume(entry)
    assert binding == expected and type(binding) is LongVolumeBinding


@pytest.mark.parametrize(
    ("raw", "read_only"),
    [
        (True, True),
        (False, False),
        ("true", True),
        ("YEs", True),
        ("on", True),
        ("false", False),
        ("nO", False),
        ("OFF", False),
    ],
)
def test_long_read_only_accepts_bool_and_casefolded_tokens(raw: object, read_only: bool) -> None:
    """Kills long-readonly-default-true and long-readonly-string-unmapped mutants."""
    entry = {"type": "bind", "source": "./logs", "target": "/app/logs", "read_only": raw}
    assert parse_compose_volume(entry) == _lb(_T.BIND, "./logs", "/app/logs", read_only)


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ("", _entry("", "an empty section")),
        (":/app/logs", _entry(":/app/logs", "an empty section")),
        ("./logs::/app/logs", _entry("./logs::/app/logs", "an empty section")),
        ("./logs:/app/logs:", _entry("./logs:/app/logs:", "a trailing empty section")),
        ("./logs:/app/logs:ro,", _entry("./logs:/app/logs:ro,", "a trailing empty option")),
        ("./logs:/app/logs:,ro", _entry("./logs:/app/logs:,ro", "an empty option")),
        ("./logs:/app/logs:ro,,z", _entry("./logs:/app/logs:ro,,z", "an empty option")),
        ("./logs:/app/logs:ro:extra", _entry("./logs:/app/logs:ro:extra", "too many colons")),
        ("./logs:/app/logs:unknown", _entry("./logs:/app/logs:unknown", "unknown option 'unknown'")),
        ("./logs:/app/logs:RO", _entry("./logs:/app/logs:RO", "unknown option 'RO'")),
        ("C:foo:/app/cache", _entry("C:foo:/app/cache", "unknown option '/app/cache'")),
        (
            "${HOST:-localhost:8080}:/app/logs",
            _entry("${HOST:-localhost:8080}:/app/logs", "a colon inside interpolation"),
        ),
        (
            "${A:-x:y}${B:-./logs}:/app/logs",
            _entry("${A:-x:y}${B:-./logs}:/app/logs", "a colon inside interpolation"),
        ),
        ("${A:x}:/app/logs", _entry("${A:x}:/app/logs", "a colon inside interpolation")),
        ("./logs:/app/$${X", "compose volume target '/app/$${X' contains an escaped interpolation brace"),
        ("${A:-./logs:/app/logs", _entry("${A:-./logs:/app/logs", "an unterminated interpolation")),
        ("${A:-${B:-x}:/app/logs", _entry("${A:-${B:-x}:/app/logs", "an unterminated interpolation")),
        ("./logs:${TARGET}", _LITERAL),
        ("./logs:/app/${TARGET}", "compose volume target '/app/${TARGET}' must be a literal container path"),
        ("./logs:/app/${X", _entry("./logs:/app/${X", "an unterminated interpolation")),
        ("./logs:$TARGET", "compose volume target '$TARGET' must be a literal container path"),
        ("./logs:/app/$LOGS", "compose volume target '/app/$LOGS' must be a literal container path"),
        ("/app/$LOGS", "compose volume target '/app/$LOGS' must be a literal container path"),
        ("./logs:$TARGET:ro", "compose volume target '$TARGET' must be a literal container path"),
        ("/app/${TARGET}", "compose volume target '/app/${TARGET}' must be a literal container path"),
        (
            {"type": "bind", "source": "./logs", "target": "/app/$${TARGET}"},
            "compose volume target '/app/$${TARGET}' contains an escaped interpolation brace",
        ),
        (None, "compose volume entry must be a string or mapping, got NoneType"),
        (42, "compose volume entry must be a string or mapping, got int"),
        (["/app/logs"], "compose volume entry must be a string or mapping, got list"),
        ({}, _long("requires type as a string")),
        ({"type": 1, "target": "/x"}, _long("requires type as a string")),
        ({"type": "bogus", "target": "/x"}, _long("has unknown type 'bogus'")),
        ({"type": "BIND", "source": "./x", "target": "/x"}, _long("has unknown type 'BIND'")),
        ({"type": "bind", "source": "./x"}, _long("requires target as a string")),
        ({"type": "bind", "source": "./x", "target": 3}, _long("requires target as a string")),
        ({"type": "bind", "source": "./x", "target": ""}, _long("target must not be empty")),
        ({"type": "bind", "source": "./x", "target": "${TARGET}"}, _LITERAL),
        (
            {"type": "bind", "source": "./x", "target": "$TARGET"},
            "compose volume target '$TARGET' must be a literal container path",
        ),
        (
            {"type": "bind", "source": "./x", "target": "/app/$LOGS"},
            "compose volume target '/app/$LOGS' must be a literal container path",
        ),
        (
            {"type": "bind", "source": "./x", "target": "/app/a$b"},
            "compose volume target '/app/a$b' must be a literal container path",
        ),
        ({"type": "bind", "target": "/x"}, _long("bind mount requires a source")),
        ({"type": "bind", "source": None, "target": "/x"}, _long("source must be a string, got NoneType")),
        ({"type": "volume", "source": 2, "target": "/x"}, _long("source must be a string, got int")),
        ({"type": "volume", "source": "", "target": "/x"}, _long("source must not be empty")),
        ({"type": "bind", "source": "./x", "target": "/x", "read_only": 1}, _RO + "1"),
        ({"type": "bind", "source": "./x", "target": "/x", "read_only": "1"}, _RO + "'1'"),
        ({"type": "bind", "source": "./x", "target": "/x", "read_only": "maybe"}, _RO + "'maybe'"),
    ],
)
def test_every_compose_volume_refusal_names_its_exact_reason(entry: object, message: str) -> None:
    """Kills empty-section, unterminated, trailing-empty, too-many-colons and long-refusal mutants."""
    with pytest.raises(ComposeVolumeError) as caught:
        parse_compose_volume(entry)
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("spec", "source", "target", "options", "read_only"),
    [
        ("./logs:$$TARGET", "./logs", "$$TARGET", (), False),
        ("./logs:/app/foo$", "./logs", "/app/foo$", (), False),
        ("./logs:/app/$1", "./logs", "/app/$1", (), False),
        ("./logs:/app/$-", "./logs", "/app/$-", (), False),
        ("./logs:/app/$é", "./logs", "/app/$é", (), False),
        ("$LOGS:/app/logs", "$LOGS", "/app/logs", (), False),
        ("$$LOGS:/app/logs:ro", "$$LOGS", "/app/logs", (_O.RO,), True),
    ],
)
def test_short_literal_dollar_forms_are_accepted(
    spec: str,
    source: str,
    target: str,
    options: tuple[ComposeVolumeOption, ...],
    read_only: bool,
) -> None:
    """Kills dollar-escape-unhandled, dollar-escape-single-consumed and target-any-dollar-refused."""
    assert parse_compose_volume(spec) == _sb(source, target, options, read_only)


@pytest.mark.parametrize(
    "target",
    ["$$TARGET", "/app/$$$", "/app/foo$", "/app/$1", "/app/$-", "/app/$é"],
)
def test_long_literal_dollar_targets_are_accepted(target: str) -> None:
    """Kills long target-any-dollar-refused and dollar-escape mutants."""
    entry = {"type": "bind", "source": "./logs", "target": target}
    assert parse_compose_volume(entry) == _lb(_T.BIND, "./logs", target)


@pytest.mark.parametrize("target", ["$TARGET", "/app/$LOGS", "/app/a$b", "/app/$_"])
def test_long_named_interpolation_targets_are_refused(target: str) -> None:
    """Kills long dollar-identifier-start-dropped mutants."""
    entry = {"type": "bind", "source": "./logs", "target": target}
    with pytest.raises(ComposeVolumeError) as caught:
        parse_compose_volume(entry)
    assert str(caught.value) == f"compose volume target {target!r} must be a literal container path"


def test_contract_accepts_duplicate_compliant_declarations_and_returns_targets_frozenset() -> None:
    """Kills helper-returns-empty and order-sensitive roster mutants across documents and services."""
    documents = {
        "docker-compose.yml": _doc(
            f"{_LOGS}:/app/logs:ro", f"{_CACHE}:/app/cache:cached", "./tests/ci/fixtures:/app/fixtures:ro"
        ),
        "docker-compose.test.yml": _doc(
            f"{_CACHE}:/app/cache",
            {"type": "bind", "source": _LOGS, "target": "/app/logs", "read_only": "yes"},
        ),
        "docker-compose.dev.yml": {
            "services": {
                "z": {"volumes": [f"{_LOGS}:/app/logs"]},
                "a": {"volumes": [f"{_CACHE}:/app/cache:z"]},
            }
        },
    }
    assert scratch_mount_targets(documents) == frozenset(
        {ContainerTarget.parse("/app/logs"), ContainerTarget.parse("/app/cache")}
    )


@pytest.mark.parametrize(
    ("documents", "message"),
    [
        (_one("./logs:/app/logs:ro"), _AT + "/app/logs binds './logs', not '${COMPOSE_LOGS_DIR:-./logs}'"),
        (
            _one("./cache:/app/cache:cached"),
            _AT + "/app/cache binds './cache', not '${COMPOSE_CACHE_DIR:-./cache}'",
        ),
        (
            _one("${COMPOSE_LOGS_DIR:-./wrong}:/app/logs"),
            _AT + "/app/logs binds '${COMPOSE_LOGS_DIR:-./wrong}', not '${COMPOSE_LOGS_DIR:-./logs}'",
        ),
        (
            _one({"type": "bind", "source": "./logs", "target": "/app/logs"}),
            _AT + "/app/logs binds './logs', not '${COMPOSE_LOGS_DIR:-./logs}'",
        ),
        (
            _one({"type": "volume", "source": _LOGS, "target": "/app/logs"}),
            _AT + "/app/logs long syntax must be type bind, got volume",
        ),
        (
            _one({"type": "tmpfs", "target": "/app/logs"}),
            _AT + "/app/logs long syntax must be type bind, got tmpfs",
        ),
        (_one("/app/logs"), _AT + "/app/logs binds None, not '${COMPOSE_LOGS_DIR:-./logs}'"),
        ({}, _missing("/app/cache", "/app/logs")),
        ({"docker-compose.yml": {"services": {}}}, _missing("/app/cache", "/app/logs")),
        ({"docker-compose.yml": {}}, _missing("/app/cache", "/app/logs")),
        (_one(f"{_LOGS}:/app/logs"), _missing("/app/cache")),
        (_one(f"{_CACHE}:/app/cache"), _missing("/app/logs")),
        ({"docker-compose.yml": []}, "docker-compose.yml: compose document must be a mapping"),
        ({"docker-compose.yml": {"services": []}}, "docker-compose.yml: compose services must be a mapping"),
        (
            {"docker-compose.yml": {"services": {"app": []}}},
            "docker-compose.yml: service 'app' must be a mapping",
        ),
        (
            {"docker-compose.yml": {"services": {"app": {"volumes": "./logs:/app/logs"}}}},
            "docker-compose.yml: service 'app' volumes must be a list",
        ),
    ],
)
def test_contract_refusals_name_exact_documents_and_messages(
    documents: dict[str, object], message: str
) -> None:
    """Kills source-equality-weakened, long-type-check-dropped, completeness-dropped and shape mutants."""
    with pytest.raises(AssertionError) as caught:
        scratch_mount_targets(documents)
    assert str(caught.value) == message


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        (
            "./tests/ci/fixtures:/app/fixtures:unknown",
            _AT + _entry("./tests/ci/fixtures:/app/fixtures:unknown", "unknown option 'unknown'"),
        ),
        (
            {"type": "bind", "target": "/app/logs"},
            _AT + _long("bind mount requires a source"),
        ),
        (
            "./logs:/app/$LOGS",
            _AT + "compose volume target '/app/$LOGS' must be a literal container path",
        ),
    ],
)
def test_contract_wraps_parse_errors_with_file_service_and_volume_index(entry: object, message: str) -> None:
    """Kills unparsed-entry-skip and missing-context-wrapping mutants for every volume entry."""
    with pytest.raises(ComposeVolumeError) as caught:
        scratch_mount_targets(_one(entry))
    assert str(caught.value) == message


def test_short_parser_reads_each_spec_character_once_and_scales_doubly() -> None:
    """Kills iteration and quadratic-slice spec[index:][0] read mutants: reads equal len and double at 2n."""
    source_one, source_two = "${A:-x}", "${A:-" + "x" * 18 + "}"
    spec_one, spec_two = f"{source_one}:/app/logs", f"{source_two}:/app/logs"
    assert len(spec_two) == 2 * len(spec_one)
    counted_one, counted_two = ProbedText(spec_one), ProbedText(spec_two)
    assert parse_compose_volume(counted_one) == _sb(source_one, "/app/logs")
    assert parse_compose_volume(counted_two) == _sb(source_two, "/app/logs")
    assert sum(counted_one.probes) == len(spec_one)
    assert sum(counted_two.probes) == len(spec_two)
    assert sum(counted_two.probes) == 2 * sum(counted_one.probes)
