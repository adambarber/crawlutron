from __future__ import annotations

from crawlutron.extraction._contract_compile import (
    _MAX_CONTRACTS,
    _MAX_DEFS_DEPTH,
    _MAX_MESSAGE,
    _MAX_VIOLATIONS,
    _CompiledSchema,
    _is_list,
    _is_mapping,
    _refuse,
    compile_schema,
)
from crawlutron.extraction._contract_types import ContractBlock, ContractViolation
from crawlutron.safety.safe_regex import RegexTimeout, match_bounded
from crawlutron_extract import (
    DEFAULT_LIMITS,
    Extraction,
    FieldKind,
    FieldSpec,
    Schema,
    extract_records,
)
from crawlutron_extract.css_match import find_all_any
from crawlutron_extract.css_select import SelectorChain, parse_selector_list
from crawlutron_extract.html_dom import DOMNode, build_dom

# --------------------------------------------------------------------------- evaluation


def _field_chains(selector: str, path: str) -> list[SelectorChain]:
    """Parse one declared selector into chains; refuse a selector the pool cannot run."""
    try:
        return parse_selector_list(selector)
    except Exception as exc:
        _refuse(f"{path}: selector refused: {exc}")


def _match_texts(html: str, dom: DOMNode, selector: str, attribute: str | None) -> list[str]:
    """The matched text for one selector: node text, or an attribute value."""
    chains = _field_chains(selector, selector)
    nodes = find_all_any(dom, chains)
    texts: list[str] = []
    for node in nodes:
        if attribute is not None:
            value = node.get_attribute(attribute)
            if value is not None:
                texts.append(value)
        else:
            texts.append(node.get_text())
    return texts


def _selector_parts(selector: object) -> tuple[str | None, str | None, bool, bool]:
    """Extract (css, attribute, many, required) from one field selector."""
    css_raw = getattr(selector, "css", None)
    attribute_raw = getattr(selector, "attribute", None)
    css = css_raw if isinstance(css_raw, str) else None
    attribute = attribute_raw if isinstance(attribute_raw, str) else None
    many = bool(getattr(selector, "many", False))
    required = bool(getattr(selector, "required", False))
    return css, attribute, many, required


def _build_schema_from_selectors(selectors: dict[str, object]) -> Schema:
    """Map declared contract selectors onto the existing ``Schema``/``FieldSpec``."""
    fields: list[FieldSpec] = []
    for field_name, selector in selectors.items():
        css, attribute, many, required = _selector_parts(selector)
        if css is None:
            raise ValueError("field must declare 'css'")
        fields.append(
            FieldSpec(
                name=field_name,
                selector=css,
                kind=FieldKind.ATTR if attribute is not None else FieldKind.TEXT,
                attribute=attribute,
                required=required,
                many=many,
            )
        )
    return Schema(record=None, fields=tuple(fields))


def _validate_object(
    obj: object,
    spec: _CompiledSchema,
    loc: str,
    issues: list[ContractViolation],
    level: int,
) -> None:
    if not _is_mapping(obj):
        issues.append(_v(loc, "must be an object"))
        return
    if spec.enum is not None and obj not in spec.enum:
        issues.append(_v(loc, f"is not one of {spec.enum}"))
    for req in spec.required:
        if req not in obj:
            issues.append(_v(f"{loc}/{req}", "required field is missing"))
    for prop_name, prop_schema in spec.properties.items():
        if prop_name in obj:
            _validate_value(obj[prop_name], prop_schema, f"{loc}/{prop_name}", issues, level + 1)


def _validate_string(
    text: object,
    spec: _CompiledSchema,
    loc: str,
    issues: list[ContractViolation],
) -> None:
    if not isinstance(text, str):
        issues.append(_v(loc, "must be a string"))
        return
    if spec.min_length is not None and len(text) < spec.min_length:
        issues.append(_v(loc, f"shorter than minLength {spec.min_length}"))
    if spec.max_length is not None and len(text) > spec.max_length:
        issues.append(_v(loc, f"longer than maxLength {spec.max_length}"))
    if spec.pattern is not None:
        # JSON Schema "pattern" matches anywhere in the string (search), not fullmatch.
        try:
            if not match_bounded(spec.pattern, text, op="search"):
                issues.append(_v(loc, f"does not match pattern {spec.pattern.pattern}"))
        except RegexTimeout:
            issues.append(_v(loc, "pattern match timed out"))
    if spec.format is not None:
        if spec.format == "uri" and not _looks_like_uri(text):
            issues.append(_v(loc, "is not a uri"))
        if spec.format == "date" and not _looks_like_date(text):
            issues.append(_v(loc, "is not a date"))
    if spec.enum is not None and text not in spec.enum:
        issues.append(_v(loc, f"is not one of {spec.enum}"))


def _validate_number(
    num: object,
    spec: _CompiledSchema,
    loc: str,
    issues: list[ContractViolation],
) -> None:
    if isinstance(num, bool) or not isinstance(num, (int, float)):
        issues.append(_v(loc, f"must be a {spec.type}"))
        return
    if spec.type == "integer" and isinstance(num, float):
        issues.append(_v(loc, "must be an integer"))
        return
    if spec.minimum is not None and num < spec.minimum:
        issues.append(_v(loc, f"below minimum {spec.minimum}"))
    if spec.maximum is not None and num > spec.maximum:
        issues.append(_v(loc, f"above maximum {spec.maximum}"))
    if spec.enum is not None and num not in spec.enum:
        issues.append(_v(loc, f"is not one of {spec.enum}"))


def _validate_boolean(
    flag: object,
    spec: _CompiledSchema,
    loc: str,
    issues: list[ContractViolation],
) -> None:
    if not isinstance(flag, bool):
        issues.append(_v(loc, "must be a boolean"))
        return
    if spec.enum is not None and flag not in spec.enum:
        issues.append(_v(loc, f"is not one of {spec.enum}"))


def _validate_array(
    items: object,
    spec: _CompiledSchema,
    loc: str,
    issues: list[ContractViolation],
) -> None:
    if not _is_list(items):
        issues.append(_v(loc, "must be an array"))
        return
    if spec.min_items is not None and len(items) < spec.min_items:
        issues.append(_v(loc, f"fewer than minItems {spec.min_items}"))
    if spec.max_items is not None and len(items) > spec.max_items:
        issues.append(_v(loc, f"more than maxItems {spec.max_items}"))
    if spec.enum is not None and items not in spec.enum:
        issues.append(_v(loc, f"is not one of {spec.enum}"))


def _validate_value(
    value: object,
    schema: _CompiledSchema,
    path: str,
    violations: list[ContractViolation],
    depth: int,
) -> None:
    """Validate one value against a compiled schema, appending JSON-pointer violations."""
    if depth > _MAX_DEFS_DEPTH:
        violations.append(_v(path, "schema nesting exceeds the depth cap"))
        return
    if schema.ref is not None:
        target = schema.defs.get(schema.ref)
        if target is not None:
            _validate_value(value, target, path, violations, depth + 1)
        return

    if schema.type is not None:
        if schema.type == "object":
            _validate_object(value, schema, path, violations, depth)
        elif schema.type == "string":
            _validate_string(value, schema, path, violations)
        elif schema.type in ("number", "integer"):
            _validate_number(value, schema, path, violations)
        elif schema.type == "boolean":
            _validate_boolean(value, schema, path, violations)
        elif schema.type == "array":
            _validate_array(value, schema, path, violations)
    elif schema.enum is not None:
        if value not in schema.enum:
            violations.append(_v(path, f"is not one of {schema.enum}"))


def _v(path: str, message: str) -> ContractViolation:

    message = message[:_MAX_MESSAGE]
    return ContractViolation(path=path, message=message)


def _looks_like_uri(value: str) -> bool:
    return value.startswith(("http://", "https://"))


def _looks_like_date(value: str) -> bool:
    return len(value) == 10 and value[4] == "-" and value[7] == "-"


def _unsatisfied(validation: dict[str, object]) -> bool:
    """A contract is unsatisfied when validation reports any violation."""
    raw_violations = validation.get("violations")
    violation_count = len(raw_violations) if isinstance(raw_violations, list) else 0
    return not bool(validation.get("schema_valid", True)) or violation_count > 0


def evaluate_contracts(html: str, contracts: list[object]) -> dict[str, ContractBlock]:
    """Evaluate every contract against ``html``; the single evaluation entry point.

    Returns ``{name: ContractBlock}``. A contract with no matches yields empty
    data and required-field violations -- never a silent null.
    """

    blocks: dict[str, ContractBlock] = {}
    if not contracts:
        return blocks
    if len(contracts) > _MAX_CONTRACTS:
        _refuse(f"policy declares more than {_MAX_CONTRACTS} extraction contracts")
    dom, _, _ = build_dom(html, DEFAULT_LIMITS.max_dom_nodes, DEFAULT_LIMITS.max_dom_depth)
    if dom is None:
        dom = _empty_dom()
    for contract in contracts:
        name = str(getattr(contract, "name", ""))
        selectors: dict[str, object] = getattr(contract, "selectors", {}) or {}
        schema: object = getattr(contract, "schema_", {}) or {}
        compiled = compile_schema(schema)
        schema_model = _build_schema_from_selectors(selectors)
        extraction: Extraction = extract_records(html, schema_model)
        record = extraction.records[0] if extraction.records else {}
        data: dict[str, object] = dict(record) if _is_mapping(record) else {}
        citations: dict[str, list[dict[str, str]]] = {}
        for field_name, selector in selectors.items():
            css, attribute, _many, _required = _selector_parts(selector)
            if css is None:
                raise ValueError("field must declare 'css'")
            kind = "attribute" if attribute is not None else "css"
            entries: list[dict[str, str]] = []
            for text in _match_texts(html, dom, css, attribute):
                entries.append({"selector": css, "kind": kind, "text": text})
            citations[str(field_name)] = entries[:_MAX_VIOLATIONS]
        violations: list[ContractViolation] = []
        _validate_value(data, compiled, "#", violations, 0)
        # Map extractor's required-missing into validation violations too.
        if "schema_required_missing" in extraction.flags:
            violations.append(_v("#", "a required selector field matched nothing"))
        schema_valid = len(violations) == 0
        truncated = [v for v in violations][:_MAX_VIOLATIONS]
        validation: dict[str, object] = {
            "schema_valid": schema_valid,
            "violations": [{"path": v.path, "message": v.message} for v in truncated],
        }
        blocks[name] = ContractBlock(data=data, citations=citations, validation=validation)
    return blocks


def _empty_dom() -> DOMNode:
    from crawlutron_extract.html_dom import DOMNode

    node = DOMNode(tag="html", attrs={})
    return node


def evaluate_contracts_blocks(
    html: str | None, contracts: list[object]
) -> tuple[dict[str, object] | None, bool]:
    """Evaluate contracts into a wire block dict plus an unsatisfied flag.

    Shared by the HTTP and browser result builders so the evaluation shape
    lives in one owner instead of two copies.
    """
    if not contracts:
        return None, False
    if html is None:
        blocks: dict[str, object] = {}
        for contract in list(contracts):
            name = str(getattr(contract, "name", ""))
            blocks[name] = {
                "data": {},
                "citations": {},
                "validation": {
                    "schema_valid": False,
                    "violations": [{"path": "#", "message": "html is required for contract evaluation"}],
                },
            }
        return blocks, True
    raw_blocks = evaluate_contracts(html, list(contracts))
    blocks = {
        name: {
            "data": block.data,
            "citations": block.citations,
            "validation": block.validation,
        }
        for name, block in raw_blocks.items()
    }
    unsatisfied = any(
        not bool(block.get("validation", {}).get("schema_valid", True))
        or bool(block.get("validation", {}).get("violations"))
        for block in blocks.values()
        if isinstance(block, dict)
    )
    return blocks, unsatisfied
