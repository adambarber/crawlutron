"""The URL-secrets law, as one zero-exemption AST gate over the whole app tree: every rule here sweeps
``crawlutron/`` with no allowlist, no budget and no per-file exclusions.
"""

from __future__ import annotations

import ast
import pathlib

from tests.chokepoint_paths import APP_ROOT, REPO_ROOT, relative_posix
from tests.chokepoint_walks import (
    app_trees,
    enclosing_function,
    functions,
    nodes_of,
    offender_at,
    parent_map,
    resolved_expr_name,
)
from tests.rules import Bites, Registry, Rule, Silent

#: The rest package's api dir, for the path-keyed bite proofs that must prove
#: a silenced site in the moved surface (relative_posix renders it rest-form).
_REST_API = REPO_ROOT / "packages" / "rest" / "src" / "crawlutron_rest" / "api"

# The two admission edges (watch + async crawl) and the delivery POST site:
# the only modules a raw ``webhook_url: str`` may appear in a signature of.
_ADMISSION_EDGES = frozenset(
    {
        "packages/rest/src/crawlutron_rest/api/watch_router.py",
        "packages/rest/src/crawlutron_rest/api/crawl_endpoint.py",
    }
)

#: The delivery POST site and its validation helpers: raw str is the wire
#: form here, inside the one delivery module.
_DELIVERY_SITE = "packages/core/src/crawlutron/service/webhooks.py"

#: The persistence/identity owner: the durable text is stored and read back
#: here, and every consumer re-admits it.
_PERSISTENCE_SITE = "packages/core/src/crawlutron/storage/watch_store.py"

#: The model that owns the raw durable text; its projections are all redacted.
_RAW_OWNER = "packages/core/src/crawlutron/models/watch_state.py"

_SANCTIONED_RAW_STR_MODULES = _ADMISSION_EDGES | {_DELIVERY_SITE, _PERSISTENCE_SITE, _RAW_OWNER}


def _annotation_text(annotation: ast.expr | None) -> str:
    """An annotation as text, ``""`` when absent."""
    return ast.unparse(annotation) if annotation is not None else ""


def _is_target_or_normalized(annotation: ast.expr | None) -> bool:
    """True for a parameter typed ``WebhookTarget`` or ``NormalizedUrl`` (either side of a union)."""
    text = _annotation_text(annotation)
    return "WebhookTarget" in text or "NormalizedUrl" in text


def _raw_webhook_url_param_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """Flag any production parameter named ``webhook_url`` that holds raw ``str``. Outside the two admission
    edges, the delivery POST site and the persistence owner, the sanctioned shape is WebhookTarget /
    NormalizedUrl / None -- a ``str`` parameter is a sink the type system cannot guard.
    """
    if relative_posix(path) in _SANCTIONED_RAW_STR_MODULES:
        return []
    offenders: list[str] = []
    for func in functions(tree):
        for arg in (*func.args.args, *func.args.kwonlyargs, *func.args.posonlyargs):
            if arg.arg != "webhook_url" or _is_target_or_normalized(arg.annotation):
                continue
            text = _annotation_text(arg.annotation) or "<untyped>"
            offenders.append(
                offender_at(
                    path,
                    arg,
                    f"{func.name}() takes webhook_url: {text} -- "
                    "raw webhook URLs may enter only as WebhookTarget",
                )
            )
    return offenders


# The union ban (clause 4) is the same signature walk widened to every
# parameter of every module: a union is a str door wearing the type's name.
def _union_atoms(annotation: ast.expr | None) -> set[str]:
    """The base type names one annotation spells, subscripts and ``|`` alike.

    ``typing.Union[A, B]`` and ``A | B`` are the same annotation to a reader and
    to the type checker, so the detector reads one shape (#1815).
    """
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return _union_atoms(annotation.left) | _union_atoms(annotation.right)
    if isinstance(annotation, ast.Subscript):
        if _annotation_text(annotation.value).rsplit(".", 1)[-1] not in {"Union", "Optional"}:
            return set()
        inner = annotation.slice
        items = inner.elts if isinstance(inner, ast.Tuple) else [inner]
        return set().union(*(_union_atoms(item) for item in items))
    if isinstance(annotation, ast.Name):
        return {annotation.id}
    if isinstance(annotation, ast.Attribute):
        return {annotation.attr}
    return set()


def _webhook_target_str_union_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """Flag a production signature spelling ``WebhookTarget | str`` (either order)."""
    offenders: list[str] = []
    for func in functions(tree):
        args = (*func.args.args, *func.args.kwonlyargs, *func.args.posonlyargs)
        if func.args.vararg is not None:
            args = (*args, func.args.vararg)
        if func.args.kwarg is not None:
            args = (*args, func.args.kwarg)
        for arg in args:
            if not {"WebhookTarget", "str"} <= _union_atoms(arg.annotation):
                continue
            offenders.append(
                offender_at(
                    path,
                    arg,
                    f"{func.name}() declares a WebhookTarget | str union -- "
                    "str converts to WebhookTarget only at the admission edge",
                )
            )
    return offenders


# ``delivery_url()`` may be read only at the sanctioned webhook_url sites
# plus the pre-delivery validation edge (watch_router).
_RAW_ACCESSOR_READER_SITES = _SANCTIONED_RAW_STR_MODULES | {
    "packages/rest/src/crawlutron_rest/api/watch_router.py"
}


#: Names whose ``.raw`` IS the webhook credential: the admitted target, any
#: ``<holder>.target`` (the spelling inside WebhookTarget itself), and its type.
_RAW_TARGET_HOLDERS = frozenset({"WebhookTarget", "target"})


def _is_admitted_target_holder(tree: ast.AST, expr: ast.expr) -> bool:
    """True when ``expr`` names the admitted target (``target``, ``self.target``)."""
    name = resolved_expr_name(tree, expr)
    return name in _RAW_TARGET_HOLDERS or name.endswith(".target")


def _feeds_the_redaction_chokepoint(node: ast.Attribute, parents: dict[int, ast.AST]) -> bool:
    """True when the raw read is an argument to a redaction call.

    Reading the raw value in order to mask it is the sanctioned reason the value
    exists: ``redact_url(target.raw)`` never emits the raw form.
    """
    owner = parents.get(id(node))
    return (
        isinstance(owner, ast.Call)
        and any(arg is node for arg in owner.args)
        and ast.unparse(owner.func).rsplit(".", 1)[-1] == "redact_url"
    )


def _raw_delivery_url_read_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """Flag a read of the raw webhook URL accessor, or of ``.raw`` on the admitted
    target, outside the sanctioned sites. Both are attribute READS -- the old walk
    required an ``ast.Call``, so its ``.raw`` half could never fire (#1815).
    """
    if relative_posix(path) in _RAW_ACCESSOR_READER_SITES:
        return []
    offenders: list[str] = []
    parents = parent_map(tree)
    for node in nodes_of(tree):
        if not isinstance(node, ast.Attribute):
            continue
        if node.attr == "delivery_url":
            offenders.append(
                offender_at(path, node, "delivery_url() read outside the delivery/persistence doors")
            )
        elif node.attr == "raw" and _is_admitted_target_holder(tree, node.value):
            owner = enclosing_function(node, parents)
            name = owner.name if isinstance(owner, ast.FunctionDef | ast.AsyncFunctionDef) else ""
            if name != "delivery_url" and not _feeds_the_redaction_chokepoint(node, parents):
                offenders.append(offender_at(path, node, "WebhookTarget raw read outside the delivery door"))
    return offenders


RAW_WEBHOOK_URL_MOVES_THROUGH_THE_ADMITTED_TARGET = Rule(
    name="raw-webhook-url-moves-through-the-admitted-target",
    find=_raw_webhook_url_param_offenders,
    summary=(
        "Every webhook_url consumer outside the admission/delivery/persistence doors "
        "must hold WebhookTarget or NormalizedUrl -- a raw str parameter is a sink the "
        "type system cannot stop receiving a credential-carrying URL"
    ),
    bite=lambda: (
        Bites(
            "def _deliver_webhook(webhook_url: str | None, payload: dict) -> None:\n    return None\n",
            "raw webhook URLs may enter only as WebhookTarget",
        ),
        Bites(
            "def _deliver_webhook(webhook_url, payload: dict) -> None:\n    return None\n",
            "raw webhook URLs may enter only as WebhookTarget",
        ),
        # The path-keyed half: the same raw-str parameter IS flagged at the
        # pipeline, which no sanctioned door covers.
        Bites(
            "def crawl(webhook_url: str | None) -> None:\n    return None\n",
            "raw webhook URLs may enter only as WebhookTarget",
            at=APP_ROOT / "orchestration" / "request_pipeline.py",
        ),
    ),
    clean=lambda: (
        # A WebhookTarget | None parameter is the sanctioned shape.
        Silent(
            "async def _deliver_webhook(webhook_url: WebhookTarget | None, payload: dict) -> None:\n"
            "    return None\n",
            at=APP_ROOT / "service" / "async_crawl_runner.py",
        ),
        # Inside a sanctioned door the raw str parameter is the wire form.
        Silent(
            "def ensure_https_webhook_url(webhook_url: str) -> None:\n    return None\n",
            at=APP_ROOT / "service" / "webhooks.py",
        ),
        Silent(
            "def store(webhook_url: str | None) -> None:\n    return None\n",
            at=APP_ROOT / "storage" / "watch_store.py",
        ),
        Silent(
            "def admit(payload, *, webhook_url: str | None) -> None:\n    return None\n",
            at=_REST_API / "watch_router.py",
        ),
    ),
)

WEBHOOK_TARGET_IS_THE_BOUNDARY_TYPE = Rule(
    name="webhook-target-is-the-boundary-type",
    find=_webhook_target_str_union_offenders,
    summary=(
        "Zero WebhookTarget | str unions in production signatures: str->WebhookTarget "
        "conversion happens once at the outermost admission edge, never per caller"
    ),
    bite=lambda: (
        Bites(
            "def post(target: WebhookTarget | str, payload: dict) -> None:\n    return None\n",
            "WebhookTarget | str union",
        ),
        # #1815: the union was split on `|` only, so typing.Union[..] escaped.
        Bites(
            "def post(target: typing.Union[WebhookTarget, str], payload: dict) -> None:\n    return None\n",
            "WebhookTarget | str union",
        ),
    ),
    clean=lambda: (
        "def post(target: WebhookTarget, payload: dict) -> None:\n    return None\n",
        "def admit(raw: str | None) -> None:\n    return None\n",
        "def post(target: typing.Optional[WebhookTarget], payload: dict) -> None:\n    return None\n",
    ),
)

RAW_URL_ESCAPES_ONLY_THROUGH_THE_DELIVERY_DOOR = Rule(
    name="raw-url-escapes-only-through-the-delivery-door",
    find=_raw_delivery_url_read_offenders,
    summary=(
        "The raw webhook URL leaves WebhookTarget only through delivery_url() at the "
        "delivery/persistence sites; a new consumer anywhere else re-opens the secret"
    ),
    bite=lambda: (
        Bites(
            "def log_target(target: WebhookTarget) -> None:\n    print(target.delivery_url())\n",
            "delivery_url() read outside the delivery/persistence doors",
            at=APP_ROOT / "orchestration" / "request_pipeline.py",
        ),
        # #1815: `node` was proven an ast.Call, so the ast.Attribute test at the
        # `.raw` half was always False -- the branch had never run.
        Bites(
            'def log_target(target: WebhookTarget) -> None:\n    logger.info("hook %s", target.raw)\n',
            "WebhookTarget raw read outside the delivery door",
        ),
        Bites(
            "def describe(self) -> str:\n    return message(self.target.raw)\n",
            "WebhookTarget raw read outside the delivery door",
        ),
    ),
    clean=lambda: (
        Silent(
            "def show(target: WebhookTarget) -> None:\n    print(target.redacted())\n",
            at=APP_ROOT / "orchestration" / "request_pipeline.py",
        ),
        # The delivery door's own `self.target.raw` is the sanctioned read.
        Silent(
            "def delivery_url(self) -> str:\n    return self.target.raw\n",
            at=APP_ROOT / "models" / "webhook_target.py",
        ),
        # Reading the raw value IN ORDER TO mask it is the value's whole purpose.
        Silent(
            "def redacted(self) -> str:\n    return redact_url(self.target.raw)\n",
            at=APP_ROOT / "models" / "webhook_target.py",
        ),
        # The path-keyed second half: a sanctioned reader stays quiet (this is
        # the shape the doors actually spell, proved at the delivery edge).
        Silent(
            "def deliver(target: WebhookTarget) -> None:\n    print(target.delivery_url())\n",
            at=_REST_API / "crawl_endpoint.py",
        ),
    ),
)

# ========================================================================= clause 2: the redaction chokepoint

#: The ONE redaction mechanism; nowhere else is credential masking spelled.
_REDACTION_CHOKEPOINT = "packages/safe-url/src/safe_url/url_redaction.py"

_SECRET_NAME_WORDS = ("token", "secret", "password", "passwd", "apikey", "api_key", "key=")
_MASK_TOKENS = ("[redacted]", "***", "*****")
_MASK_NAME_WORDS = ("mask", "redact", "scrub", "hidden")


def _argument_text(expr: ast.expr) -> str:
    """An argument as source text, for the shapes a literal cannot prove."""
    return ast.unparse(expr)


def _masks_credential(replacement: ast.expr) -> bool:
    """True when the replacement spells a mask, by value or by identifier.

    A literal is read by value; a named constant by name, because
    ``url.replace(name, MASK)`` hides the mask from a Constant-only read (#1815).
    """
    if isinstance(replacement, ast.Constant) and isinstance(replacement.value, str):
        return replacement.value.lower() in _MASK_TOKENS
    lowered = _argument_text(replacement).rsplit(".", 1)[-1].lower()
    return any(word in lowered for word in _MASK_NAME_WORDS)


def _manual_masking_offenders(tree: ast.AST, path: pathlib.Path) -> list[str]:
    """Flag hand-rolled credential masking outside the chokepoint: a two-arg ``.replace(...)`` whose
    arguments read as a secret name or a mask -- the law says redact_url, not a site-local mask.
    """
    if relative_posix(path) == _REDACTION_CHOKEPOINT:
        return []
    offenders: list[str] = []
    for node in nodes_of(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr != "replace" or len(node.args) != 2:
            continue
        needle, replacement = node.args
        needle_text = _argument_text(needle)
        if not _masks_credential(replacement) and not any(
            word in needle_text.lower() for word in _SECRET_NAME_WORDS
        ):
            continue
        offenders.append(
            offender_at(
                path,
                node,
                f"manual credential masking {needle_text} -> {_argument_text(replacement)} -- "
                "route every redaction through safe_url.url_redaction",
            )
        )
    return offenders


MANUAL_CREDENTIAL_MASKING_IS_BANNED = Rule(
    name="manual-credential-masking-is-banned",
    find=_manual_masking_offenders,
    summary=(
        "url_redaction.redact_url is the ONE redaction mechanism; ad-hoc "
        ".replace masking of token/secret values anywhere else is a mask that "
        "will drift from the chokepoint's bypass shapes"
    ),
    bite=lambda: (
        Bites(
            'def scrub(url: str) -> str:\n    return url.replace("token", "[REDACTED]")\n',
            "manual credential masking",
        ),
        Bites(
            'def scrub(url: str) -> str:\n    return url.replace("secret", "***")\n',
            "manual credential masking",
        ),
        # #1815: a named mask constant hid the mask from the Constant-only read.
        Bites(
            'MASK = "[REDACTED]"\n\n\ndef scrub(url: str, name: str) -> str:\n'
            "    return url.replace(name, MASK)\n",
            "manual credential masking",
        ),
    ),
    clean=lambda: (
        'def scrub(url: str) -> str:\n    return url.replace("http://", "https://")\n',
        'def rewrite(url: str) -> str:\n    return url.replace("old.example", "new.example")\n',
        "def rewrite(url: str, host: str, NEW_HOST: str) -> str:\n    return url.replace(host, NEW_HOST)\n",
    ),
)

RULES = Registry(
    (
        RAW_WEBHOOK_URL_MOVES_THROUGH_THE_ADMITTED_TARGET,
        WEBHOOK_TARGET_IS_THE_BOUNDARY_TYPE,
        RAW_URL_ESCAPES_ONLY_THROUGH_THE_DELIVERY_DOOR,
        MANUAL_CREDENTIAL_MASKING_IS_BANNED,
    )
)


def test_no_url_secrets_rule_violations():
    """The whole app tree holds the URL-secrets law: redacted-by-default
    webhook plumbing, one redaction chokepoint, the raw URL behind delivery_url()."""
    RULES.check_all_clean()


def test_url_secrets_rules_bite():
    """Each injected violation fires with its named message; lookalikes stay quiet."""
    RULES.check_all_bite()


def test_the_gate_sweeps_the_whole_production_tree():
    """The gate is zero-exemption: every production module is in scope."""
    swept = {relative_posix(path) for path, _tree in app_trees(exclude=frozenset())}
    assert len(swept) > 200, f"the production tree sweep covered only {len(swept)} modules"
    for sanctioned in (*_SANCTIONED_RAW_STR_MODULES, _REDACTION_CHOKEPOINT):
        assert sanctioned in swept, f"sanctioned site {sanctioned} is not part of the swept tree"
