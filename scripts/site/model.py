"""The registry door: validate every page under ``site/``, or refuse with a pinned verdict.

The records and the verdict vocabulary live in :mod:`utils.site_model`, re-exported here so
a reader imports one module; the schema and its refusals are this file's whole job.
"""

from __future__ import annotations

import importlib
import pathlib
import re
import tomllib
from collections.abc import Callable, Mapping
from typing import cast

from scripts.walk_primitives import files_on_disk, read_file_text
from utils.site_model import (
    BAD_FIELD,
    BINDING_KEYS,
    DATE_WITHOUT_HISTORY,
    DUPLICATE_ORDER,
    DUPLICATE_SLUG,
    EMPTY_QUADRANT,
    EXECUTION_CONTRADICTION,
    GENERATOR_WITHOUT_RENDER,
    HISTORY_WITHOUT_DATE,
    INDEX_NOT_EXPLANATION,
    MALFORMED,
    MISSING_FIELD,
    NO_PAGES,
    QUADRANT_KEYS,
    QUADRANT_ORDER,
    QUADRANTS,
    REFERENCE_WITHOUT_BINDING,
    SOURCE_UNIMPORTABLE,
    UNKNOWN_KEY,
    UNKNOWN_QUADRANT,
    UNOPENED,
    Binding,
    Page,
    Quadrant,
    Registry,
    RegistryRefusal,
    missing_keys,
    optional_text,
    require_flag,
    require_text,
    unknown_keys,
)

__all__ = [
    "BAD_FIELD",
    "Binding",
    "DATE_WITHOUT_HISTORY",
    "DUPLICATE_ORDER",
    "DUPLICATE_SLUG",
    "EMPTY_QUADRANT",
    "EXECUTION_CONTRADICTION",
    "FENCE",
    "GENERATOR_WITHOUT_RENDER",
    "HISTORY_WITHOUT_DATE",
    "INDEX_NOT_EXPLANATION",
    "INDEX_PAGE",
    "INDEX_QUADRANT",
    "MALFORMED",
    "MISSING_FIELD",
    "NO_PAGES",
    "Page",
    "QUADRANTS",
    "Quadrant",
    "REFERENCE",
    "REFERENCE_WITHOUT_BINDING",
    "Registry",
    "RegistryRefusal",
    "SOURCE_UNIMPORTABLE",
    "UNKNOWN_KEY",
    "UNKNOWN_QUADRANT",
    "UNOPENED",
    "load_registry",
    "split_front_matter",
]

FENCE = "+++"
SITE_ROOT = "site"
INDEX_PAGE = "site/index.md"
INDEX_QUADRANT = "explanation"
REFERENCE = "reference"

_REQUIRED = ("slug", "quadrant", "order", "title", "summary")
_ALLOWED = frozenset(
    {
        *_REQUIRED,
        "date",
        "history",
        "binding",
        "requires_execution",
        "ungenerated",
        "promises",
        "entry",
        "entry_origin",
    }
)
_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHELL_FENCE = re.compile(r"^```(?:sh|bash|shell)\b", re.MULTILINE)


def split_front_matter(text: str, where: str) -> tuple[dict[str, object], str]:
    """The TOML front matter and the body of one page, refusing an unfenced page."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != FENCE:
        raise RegistryRefusal(UNOPENED, f"{where}: start the file with a {FENCE} fence")
    closing = next((index for index in range(1, len(lines)) if lines[index].strip() == FENCE), None)
    if closing is None:
        raise RegistryRefusal(UNOPENED, f"{where}: close the front matter with a second {FENCE} fence")
    block = "\n".join(lines[1:closing])
    try:
        parsed = tomllib.loads(block)
    except tomllib.TOMLDecodeError as error:
        raise RegistryRefusal(MALFORMED, f"{where}: {error}") from error
    return parsed, "\n".join(lines[closing + 1 :]).lstrip("\n")


def _as_text(raw: Mapping[str, object], key: str, where: str) -> str:
    return require_text(raw, key, where, RegistryRefusal)


def _as_flag(raw: Mapping[str, object], key: str, where: str) -> bool:
    return require_flag(raw, key, where, RegistryRefusal)


def _optional_text(raw: Mapping[str, object], key: str, where: str) -> str | None:
    """A key that may be absent, but must be text when it is written."""
    return optional_text(raw, key, where, RegistryRefusal)


def _rendering_module(dotted: str, where: str) -> Callable[[pathlib.Path], object]:
    """Import a generator and return its ``render`` door, refusing a module that has none."""
    try:
        module = importlib.import_module(dotted)
    except ImportError as error:
        raise RegistryRefusal(
            GENERATOR_WITHOUT_RENDER, f"{where}: {dotted} does not import ({error})"
        ) from error
    render = getattr(module, "render", None)
    if not callable(render):
        raise RegistryRefusal(GENERATOR_WITHOUT_RENDER, f"{where}: {dotted} defines no render(root) function")
    return cast(Callable[[pathlib.Path], object], render)


def _source_symbol(reference: str, where: str) -> None:
    """Prove ``module:symbol`` resolves, refusing a citation of a fact that is not there."""
    dotted, _sep, symbol = reference.partition(":")
    try:
        module = importlib.import_module(dotted)
    except ImportError as error:
        raise RegistryRefusal(SOURCE_UNIMPORTABLE, f"{where}: {dotted} does not import ({error})") from error
    if not hasattr(module, symbol):
        raise RegistryRefusal(SOURCE_UNIMPORTABLE, f"{where}: {dotted} declares no {symbol}")


def _binding(raw: Mapping[str, object], where: str) -> Binding | None:
    """The page's binding, refusing a generator without ``render`` or a dead source."""
    value = raw.get("binding")
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise RegistryRefusal(BAD_FIELD, f"{where}: binding must be a table")
    unknown = unknown_keys(value, BINDING_KEYS)
    if unknown:
        raise RegistryRefusal(UNKNOWN_KEY, f"{where}: binding declares unknown key(s) {unknown}")
    generator = value.get("generator")
    source = value.get("source")
    fallback = value.get("allow_source_fallback", False)
    if generator is not None and not isinstance(generator, str):
        raise RegistryRefusal(BAD_FIELD, f"{where}: binding.generator must be a dotted module path")
    if source is not None and (not isinstance(source, str) or ":" not in source):
        raise RegistryRefusal(BAD_FIELD, f"{where}: binding.source must read 'module:symbol'")
    if not isinstance(fallback, bool):
        raise RegistryRefusal(BAD_FIELD, f"{where}: binding.allow_source_fallback must be true or false")
    if generator is not None:
        _rendering_module(generator, where)
    elif source is not None:
        _source_symbol(source, where)
    return Binding(generator=generator, source=source, allow_source_fallback=fallback)


def _promises(raw: Mapping[str, object], where: str) -> tuple[str, ...]:
    """The quadrants a page sends its reader to; each must hold a page once the site is built."""
    value = raw.get("promises")
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise RegistryRefusal(BAD_FIELD, f"{where}: promises must be a list of quadrant names")
    unknown = sorted(set(value) - QUADRANT_KEYS)
    if unknown:
        raise RegistryRefusal(
            UNKNOWN_QUADRANT, f"{where}: promises names {unknown}; use one of {sorted(QUADRANT_KEYS)}"
        )
    return tuple(value)


def _page_fields(raw: Mapping[str, object], where: str) -> tuple[str, int | str, str, str]:
    """The four fields every page must carry, with their shapes checked."""
    unknown = unknown_keys(raw, _ALLOWED)
    if unknown:
        raise RegistryRefusal(UNKNOWN_KEY, f"{where}: remove unknown key(s) {unknown}")
    missing = missing_keys(raw, _REQUIRED)
    if missing:
        raise RegistryRefusal(MISSING_FIELD, f"{where}: add the missing key(s) {missing}")
    slug = _as_text(raw, "slug", where)
    if not _SLUG.match(slug):
        raise RegistryRefusal(BAD_FIELD, f"{where}: slug {slug!r} must be lower-case hyphenated words")
    order = raw["order"]
    if not isinstance(order, int) or isinstance(order, bool):
        raise RegistryRefusal(BAD_FIELD, f"{where}: order must be an integer")
    quadrant = _as_text(raw, "quadrant", where)
    if quadrant not in QUADRANT_KEYS:
        raise RegistryRefusal(
            UNKNOWN_QUADRANT, f"{where}: use one of {sorted(QUADRANT_KEYS)}, not {quadrant!r}"
        )
    return slug, order, quadrant, _as_text(raw, "title", where)


def _build_page(
    path: str, raw: Mapping[str, object], body: str, generated: bool, owner: Binding | None = None
) -> Page:
    """Validate one page's front matter and build it, refusing every contradiction."""
    where = f"{path} (rendered by its generator)" if generated else path
    slug, order, quadrant, title = _page_fields(raw, where)
    history = _as_flag(raw, "history", where) if "history" in raw else False
    date = _as_text(raw, "date", where) if "date" in raw else None
    if date is not None and not _DATE.match(date):
        raise RegistryRefusal(BAD_FIELD, f"{where}: date must read YYYY-MM-DD, not {date!r}")
    if "ungenerated" in raw:
        _as_text(raw, "ungenerated", where)
    if history and date is None:
        raise RegistryRefusal(HISTORY_WITHOUT_DATE, f"{where}: add date = 'YYYY-MM-DD' beside history = true")
    if date is not None and not history:
        raise RegistryRefusal(DATE_WITHOUT_HISTORY, f"{where}: drop date, or declare history = true")
    requires_execution = _as_flag(raw, "requires_execution", where) if "requires_execution" in raw else False
    if not requires_execution and _SHELL_FENCE.search(body):
        raise RegistryRefusal(
            EXECUTION_CONTRADICTION,
            f"{where}: a shell listing is runnable, so set requires_execution = true",
        )
    binding = owner if owner is not None else _binding(raw, where)
    if path == INDEX_PAGE and quadrant != INDEX_QUADRANT:
        raise RegistryRefusal(
            INDEX_NOT_EXPLANATION, f"{where}: the landing page introduces, so use {INDEX_QUADRANT}"
        )
    if quadrant == REFERENCE and binding is None and "ungenerated" not in raw:
        raise RegistryRefusal(
            REFERENCE_WITHOUT_BINDING,
            f"{where}: bind generator or source, or name the generator that should own it in ungenerated",
        )
    return Page(
        path=path,
        slug=slug,
        quadrant=quadrant,
        order=order,
        title=title,
        summary=_as_text(raw, "summary", where),
        body=body,
        generated=generated,
        history=history,
        date=date,
        entry=_optional_text(raw, "entry", where),
        entry_origin=_optional_text(raw, "entry_origin", where),
        requires_execution=requires_execution,
        binding=binding,
        promises=_promises(raw, where),
    )


def _generated_page(generator: str, root: pathlib.Path) -> tuple[dict[str, object], str]:
    """Render a generator-owned page and return its front matter and body."""
    render = _rendering_module(generator, generator)
    produced = render(root)
    if not isinstance(produced, str):
        raise RegistryRefusal(
            GENERATOR_WITHOUT_RENDER, f"{generator}: render(root) must return the page text"
        )
    return split_front_matter(produced, f"{generator} (rendered)")


def _resolve(root: pathlib.Path, path: str, text: str) -> Page:
    """Build one page, letting its generator own the whole file when it declares one."""
    raw, body = split_front_matter(text, path)
    binding = _binding(raw, path)
    if binding is not None and binding.generator is not None:
        raw, body = _generated_page(binding.generator, root)
        return _build_page(path, raw, body, generated=True, owner=binding)
    return _build_page(path, raw, body, generated=False)


def _ref(path: str, slug: str) -> str:
    """The front-matter reference a sibling page writes for ``path``: the file plus its slug."""
    return f"{path}#{slug}"


def load_registry(root: pathlib.Path) -> Registry:
    """Every page under ``root/site``, refused rather than repaired when one contradicts the schema."""
    site = root / SITE_ROOT
    paths = [path for path in files_on_disk(site, "*.md")] if site.is_dir() else []
    pages: list[Page] = []
    slugs: dict[str, str] = {}
    orders: dict[tuple[str, int | str], str] = {}
    for path in paths:
        relative = path.relative_to(root).as_posix()
        page = _resolve(root, relative, read_file_text(path))
        if page.slug in slugs:
            raise RegistryRefusal(
                DUPLICATE_SLUG, f"{relative}: slug {page.slug!r} is already declared by {slugs[page.slug]}"
            )
        slot = (page.quadrant, page.order)
        if slot in orders:
            raise RegistryRefusal(
                DUPLICATE_ORDER, f"{relative}: {slot} is already declared by {orders[slot]}"
            )
        slugs[page.slug] = relative
        orders[slot] = relative
        pages.append(page)
    if not pages:
        raise RegistryRefusal(NO_PAGES, f"{site}: publish at least one page under the site root")
    filled = {page.quadrant for page in pages}
    for page in pages:
        for promised in page.promises:
            if promised not in filled:
                raise RegistryRefusal(
                    EMPTY_QUADRANT,
                    f"{page.path}: promises {promised!r} but no page publishes there; "
                    f"filled quadrants are {sorted(filled)}",
                )
    ordered = tuple(sorted(pages, key=lambda page: (QUADRANT_ORDER[page.quadrant], page.order, page.slug)))
    return Registry(
        root=root,
        quadrants=QUADRANTS,
        pages=ordered,
        by_slug={page.slug: page for page in ordered},
        by_ref={page.slug: page for page in ordered} | {_ref(page.path, page.slug): page for page in ordered},
    )
