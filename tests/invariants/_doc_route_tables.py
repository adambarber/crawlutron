"""Finite parsers for the two human route tables; no regex, typed verdicts."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum, auto


class HttpMethod(Enum):
    """The HTTP methods a route table may name."""

    GET = auto()
    POST = auto()
    PUT = auto()
    DELETE = auto()
    PATCH = auto()
    OPTIONS = auto()
    HEAD = auto()


class _ScanFault(Enum):
    """Scanner refusal kinds shared by the path and method cell parsers."""

    STRAY_SEPARATOR = auto()
    MISSING_SEPARATOR = auto()
    UNTERMINATED = auto()
    UNEXPECTED = auto()


class RouteViolation(Enum):
    """Why a route table row or header was refused."""

    MISSING_TABLE = auto()
    MALFORMED_HEADER = auto()
    MALFORMED_SEPARATOR = auto()
    MALFORMED_ROW = auto()
    PROSE_IN_CELL = auto()
    INVALID_PATH_TOKEN = auto()
    UNKNOWN_METHOD = auto()
    DUPLICATE_PATH = auto()
    DUPLICATE_ROUTE = auto()


@dataclass(frozen=True)
class PathRow:
    """One rest-README group row: its group label and path tokens."""

    group: str
    paths: tuple[str, ...]
    line: int


@dataclass(frozen=True)
class EndpointRow:
    """One root-README endpoint row: methods, path and purpose prose."""

    methods: tuple[HttpMethod, ...]
    path: str
    purpose: str
    line: int


@dataclass(frozen=True)
class Violation:
    """One refused table shape with its document, line and kind."""

    document: str
    line: int
    kind: RouteViolation
    detail: str


@dataclass(frozen=True)
class Parsed:
    """The parsed rows and violations of one route table."""

    path_rows: tuple[PathRow, ...]
    endpoint_rows: tuple[EndpointRow, ...]
    violations: tuple[Violation, ...]

    @property
    def paths(self) -> frozenset[str]:
        """Every path named by either row shape."""
        from_rows = {path for row in self.path_rows for path in row.paths}
        from_endpoints = {row.path for row in self.endpoint_rows}
        return frozenset(from_rows | from_endpoints)

    @property
    def routes(self) -> frozenset[tuple[HttpMethod, str]]:
        """Every method/path pair named by endpoint rows."""
        return frozenset((method, row.path) for row in self.endpoint_rows for method in row.methods)


_METHOD_TOKENS = {
    "GET": HttpMethod.GET,
    "POST": HttpMethod.POST,
    "PUT": HttpMethod.PUT,
    "DELETE": HttpMethod.DELETE,
    "PATCH": HttpMethod.PATCH,
    "OPTIONS": HttpMethod.OPTIONS,
    "HEAD": HttpMethod.HEAD,
}
_OPENAPI_METHOD_TOKENS = {token.lower(): method for token, method in _METHOD_TOKENS.items()}
_REST_HEADING = "## What it serves"
_ROOT_HEADING = "## Endpoints"
_REST_HEADER = ("Group", "Paths")
_ROOT_HEADER = ("Method", "Path", "Purpose")


def _split_row(line: str) -> tuple[str, ...] | None:
    stripped = line.strip()
    if len(stripped) < 2 or not stripped.startswith("|") or not stripped.endswith("|"):
        return None
    return tuple(cell.strip() for cell in stripped[1:-1].split("|"))


def _is_separator_cell(cell: str) -> bool:
    return len(cell) >= 3 and all(char == "-" for char in cell)


def _is_path_token(token: str) -> bool:
    return (
        token.startswith("/") and len(token) > 1 and not any(char.isspace() or char == "`" for char in token)
    )


def _table_block(
    text: str, *, heading: str, header: tuple[str, ...], document: str
) -> tuple[list[tuple[int, tuple[str, ...]]], list[Violation]]:
    lines = text.splitlines()
    heading_index = next((i for i, line in enumerate(lines) if line.strip() == heading), None)
    if heading_index is None:
        return [], [Violation(document, 1, RouteViolation.MISSING_TABLE, f"missing {heading!r}")]
    index = heading_index + 1
    while index < len(lines) and not lines[index].strip().startswith("|"):
        index += 1
    if index >= len(lines):
        return [], [Violation(document, len(lines), RouteViolation.MISSING_TABLE, "table missing")]
    header_cells = _split_row(lines[index])
    if header_cells != header:
        return [], [
            Violation(
                document,
                index + 1,
                RouteViolation.MALFORMED_HEADER,
                f"expected {header}, got {header_cells}",
            )
        ]
    index += 1
    if index >= len(lines):
        return [], [Violation(document, len(lines), RouteViolation.MALFORMED_SEPARATOR, "missing")]
    separator = _split_row(lines[index])
    if (
        separator is None
        or len(separator) != len(header)
        or not all(_is_separator_cell(cell) for cell in separator)
    ):
        return [], [
            Violation(
                document,
                index + 1,
                RouteViolation.MALFORMED_SEPARATOR,
                f"bad separator {lines[index].strip()!r}",
            )
        ]
    index += 1
    rows: list[tuple[int, tuple[str, ...]]] = []
    violations: list[Violation] = []
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped.startswith("|"):
            break
        cells = _split_row(lines[index])
        if cells is None or len(cells) != len(header):
            violations.append(
                Violation(
                    document,
                    index + 1,
                    RouteViolation.MALFORMED_ROW,
                    f"malformed row {stripped!r}",
                )
            )
        else:
            rows.append((index + 1, cells))
        index += 1
    return rows, violations


_PATH_FAULT_VERDICTS: dict[_ScanFault, tuple[RouteViolation, str]] = {
    _ScanFault.STRAY_SEPARATOR: (RouteViolation.PROSE_IN_CELL, "stray comma"),
    _ScanFault.MISSING_SEPARATOR: (RouteViolation.PROSE_IN_CELL, "missing comma between paths"),
    _ScanFault.UNTERMINATED: (RouteViolation.INVALID_PATH_TOKEN, "unterminated backtick"),
}
_METHOD_FAULT_VERDICTS: dict[_ScanFault, tuple[RouteViolation, str]] = {
    _ScanFault.STRAY_SEPARATOR: (RouteViolation.PROSE_IN_CELL, "stray slash"),
    _ScanFault.MISSING_SEPARATOR: (RouteViolation.PROSE_IN_CELL, "missing slash between methods"),
    _ScanFault.UNTERMINATED: (RouteViolation.UNKNOWN_METHOD, "unterminated backtick"),
}


def _scan_tokens(cell: str, separator: str) -> tuple[list[str], _ScanFault | None, str]:
    tokens: list[str] = []
    index = 0
    need_separator = False
    while index < len(cell):
        char = cell[index]
        if char in " \t":
            index += 1
            continue
        if char == separator:
            if not need_separator:
                return [], _ScanFault.STRAY_SEPARATOR, ""
            need_separator = False
            index += 1
            continue
        if char == "`":
            if need_separator:
                return [], _ScanFault.MISSING_SEPARATOR, ""
            end = cell.find("`", index + 1)
            if end == -1:
                return [], _ScanFault.UNTERMINATED, ""
            tokens.append(cell[index + 1 : end])
            need_separator = True
            index = end + 1
            continue
        return [], _ScanFault.UNEXPECTED, cell[index:]
    return tokens, None, ""


def _parse_path_cell(cell: str) -> tuple[tuple[str, ...], RouteViolation | None, str]:
    paths, fault, fragment = _scan_tokens(cell, ",")
    if fault is _ScanFault.UNEXPECTED:
        return (), RouteViolation.PROSE_IN_CELL, f"prose in paths cell: {fragment!r}"
    if fault is not None:
        kind, detail = _PATH_FAULT_VERDICTS[fault]
        return (), kind, detail
    if not paths:
        return (), RouteViolation.INVALID_PATH_TOKEN, "no path tokens"
    for token in paths:
        if not _is_path_token(token):
            return (), RouteViolation.INVALID_PATH_TOKEN, f"invalid path token {token!r}"
    return tuple(paths), None, ""


def _parse_single_path_cell(cell: str) -> tuple[str | None, RouteViolation | None, str]:
    stripped = cell.strip()
    if len(stripped) < 3 or not stripped.startswith("`") or not stripped.endswith("`"):
        return None, RouteViolation.PROSE_IN_CELL, f"not one path token: {cell!r}"
    token = stripped[1:-1]
    if "`" in token:
        return None, RouteViolation.PROSE_IN_CELL, f"prose in path cell: {cell!r}"
    if not _is_path_token(token):
        return None, RouteViolation.INVALID_PATH_TOKEN, f"invalid path token {token!r}"
    return token, None, ""


def _parse_method_cell(cell: str) -> tuple[tuple[HttpMethod, ...], RouteViolation | None, str]:
    raw_methods, fault, fragment = _scan_tokens(cell, "/")
    if fault is _ScanFault.UNEXPECTED:
        return (), RouteViolation.PROSE_IN_CELL, f"prose in method cell: {fragment!r}"
    if fault is not None:
        kind, detail = _METHOD_FAULT_VERDICTS[fault]
        return (), kind, detail
    methods: list[HttpMethod] = []
    for token in raw_methods:
        method = _METHOD_TOKENS.get(token)
        if method is None:
            return (), RouteViolation.UNKNOWN_METHOD, f"unknown method {token!r}"
        methods.append(method)
    if not methods:
        return (), RouteViolation.UNKNOWN_METHOD, "no methods"
    return tuple(methods), None, ""


def parse_rest_readme_table(text: str, *, document: str = "packages/rest/README.md") -> Parsed:
    """Parse the rest README's `| Group | Paths |` table only."""
    rows, violations = _table_block(text, heading=_REST_HEADING, header=_REST_HEADER, document=document)
    path_rows: list[PathRow] = []
    seen: dict[str, int] = {}
    for line, cells in rows:
        group, path_cell = cells
        if not group:
            violations.append(Violation(document, line, RouteViolation.MALFORMED_ROW, "empty group cell"))
            continue
        paths, violation, detail = _parse_path_cell(path_cell)
        if violation is not None:
            violations.append(Violation(document, line, violation, detail))
            continue
        for path in paths:
            if path in seen:
                violations.append(
                    Violation(
                        document,
                        line,
                        RouteViolation.DUPLICATE_PATH,
                        f"{path} already listed at line {seen[path]}",
                    )
                )
            else:
                seen[path] = line
        path_rows.append(PathRow(group=group, paths=paths, line=line))
    return Parsed(tuple(path_rows), (), tuple(violations))


def parse_root_endpoint_table(text: str, *, document: str = "README.md") -> Parsed:
    """Parse the root README's `| Method | Path | Purpose |` table only."""
    rows, violations = _table_block(text, heading=_ROOT_HEADING, header=_ROOT_HEADER, document=document)
    endpoint_rows: list[EndpointRow] = []
    seen_paths: dict[str, int] = {}
    seen_routes: dict[tuple[HttpMethod, str], int] = {}
    for line, cells in rows:
        method_cell, path_cell, purpose = cells
        methods, violation, detail = _parse_method_cell(method_cell)
        if violation is not None:
            violations.append(Violation(document, line, violation, detail))
            continue
        path, violation, detail = _parse_single_path_cell(path_cell)
        if violation is not None:
            violations.append(Violation(document, line, violation, detail))
            continue
        if path is None:
            violations.append(Violation(document, line, RouteViolation.INVALID_PATH_TOKEN, detail))
            continue
        if path in seen_paths:
            violations.append(
                Violation(
                    document,
                    line,
                    RouteViolation.DUPLICATE_PATH,
                    f"{path} already listed at line {seen_paths[path]}",
                )
            )
            continue
        seen_paths[path] = line
        for method in methods:
            pair = (method, path)
            if pair in seen_routes:
                violations.append(
                    Violation(
                        document,
                        line,
                        RouteViolation.DUPLICATE_ROUTE,
                        f"{method.name} {path} already listed at line {seen_routes[pair]}",
                    )
                )
            else:
                seen_routes[pair] = line
        endpoint_rows.append(EndpointRow(methods=methods, path=path, purpose=purpose, line=line))
    return Parsed((), tuple(endpoint_rows), tuple(violations))


def openapi_route_pairs(spec: Mapping[str, object]) -> frozenset[tuple[HttpMethod, str]]:
    """The live app's method/path pairs from its OpenAPI document."""
    paths = spec.get("paths")
    if not isinstance(paths, Mapping):
        raise ValueError("OpenAPI document has no paths mapping")
    pairs: set[tuple[HttpMethod, str]] = set()
    for raw_path, operations in paths.items():
        if not isinstance(raw_path, str) or not isinstance(operations, Mapping):
            raise ValueError("malformed OpenAPI path entry")
        for raw_method in operations:
            if not isinstance(raw_method, str):
                raise ValueError("malformed OpenAPI method key")
            method = _OPENAPI_METHOD_TOKENS.get(raw_method)
            if method is not None:
                pairs.add((method, raw_path))
    return frozenset(pairs)


def path_offenders(actual: frozenset[str], expected: frozenset[str], *, document: str) -> list[str]:
    """Report path-set drift in both directions."""
    offenders: list[str] = []
    extra = sorted(actual - expected)
    missing = sorted(expected - actual)
    if extra:
        offenders.append(f"{document} extra paths: {extra}")
    if missing:
        offenders.append(f"{document} missing paths: {missing}")
    return offenders


def route_offenders(
    actual: frozenset[tuple[HttpMethod, str]],
    expected: frozenset[tuple[HttpMethod, str]],
    *,
    document: str,
) -> list[str]:
    """Report method/path drift in both directions."""

    def render(pair: tuple[HttpMethod, str]) -> str:
        return f"{pair[0].name} {pair[1]}"

    offenders: list[str] = []
    extra = sorted(render(pair) for pair in actual - expected)
    missing = sorted(render(pair) for pair in expected - actual)
    if extra:
        offenders.append(f"{document} extra routes: {extra}")
    if missing:
        offenders.append(f"{document} missing routes: {missing}")
    return offenders


__all__ = [
    "EndpointRow",
    "HttpMethod",
    "Parsed",
    "PathRow",
    "RouteViolation",
    "Violation",
    "openapi_route_pairs",
    "parse_rest_readme_table",
    "parse_root_endpoint_table",
    "path_offenders",
    "route_offenders",
]
