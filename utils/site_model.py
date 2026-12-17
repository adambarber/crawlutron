"""The documentation site's model: quadrants, bindings, pages, and the refusal vocabulary.

These records are frozen dataclasses in the library layer because ``scripts/`` is sealed
against classes; ``scripts.site.model`` validates front matter and returns them.
"""

from __future__ import annotations

import pathlib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

UNOPENED = "front matter is not fenced by +++"
MALFORMED = "front matter is not valid TOML"
UNKNOWN_KEY = "front matter declares an unknown key"
MISSING_FIELD = "front matter omits a required key"
BAD_FIELD = "front matter field has the wrong shape"
UNKNOWN_QUADRANT = "front matter names an unknown quadrant"
DUPLICATE_SLUG = "two pages declare the same slug"
DUPLICATE_ORDER = "two pages declare the same (quadrant, order)"
HISTORY_WITHOUT_DATE = "history is declared without a date"
DATE_WITHOUT_HISTORY = "a date is declared on a page that is not history"
GENERATOR_WITHOUT_RENDER = "binding.generator does not import or has no render"
SOURCE_UNIMPORTABLE = "binding.source does not resolve to a symbol"
EXECUTION_CONTRADICTION = "requires_execution is false beside an sh fence"
INDEX_NOT_EXPLANATION = "the index page is not in the explanation quadrant"
REFERENCE_WITHOUT_BINDING = "a reference page declares neither a generator nor a source"
NO_PAGES = "the site root publishes no pages"
EMPTY_QUADRANT = "a page points at a quadrant that publishes nothing"

#: The keys a page's ``binding`` table may declare, in the order the schema reads them.
BINDING_KEYS = ("generator", "source", "allow_source_fallback")


class SiteRefusal(ValueError):
    """A documentation-site tool refusing its input; ``verdict`` is the pinned match string."""

    def __init__(self, verdict: str, detail: str) -> None:
        self.verdict = verdict
        self.detail = detail
        super().__init__(f"{verdict}: {detail}")


class RegistryRefusal(SiteRefusal):
    """A page the registry refuses rather than repairs."""


class LedgerRefusal(SiteRefusal):
    """A retirement ledger the placement gate refuses to read."""


class InventoryRefusal(SiteRefusal):
    """A property inventory the renderer refuses to publish."""


class HarnessMapRefusal(SiteRefusal):
    """A harness map the renderer cannot derive from the tree."""


class RenderRefusal(SiteRefusal):
    """A site page or asset the renderer refuses to emit."""


@dataclass(frozen=True)
class Prose:
    """One authored block, published verbatim, in the model's order."""

    text: str


@dataclass(frozen=True)
class Table:
    """One property table, rendered from its validated rows."""

    rows: tuple[dict[str, str], ...]


Refuse = Callable[[str, str], SiteRefusal]


def require_text(raw: Mapping[str, object], key: str, where: str, refuse: Refuse) -> str:
    """A field that must be a non-empty string, refused through the caller's own vocabulary."""
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise refuse(BAD_FIELD, f"{where}: {key} must be a non-empty string")
    return value


def require_flag(raw: Mapping[str, object], key: str, where: str, refuse: Refuse) -> bool:
    """A field that must be ``true`` or ``false``, refused through the caller's own vocabulary."""
    value = raw.get(key)
    if not isinstance(value, bool):
        raise refuse(BAD_FIELD, f"{where}: {key} must be true or false")
    return value


def optional_text(raw: Mapping[str, object], key: str, where: str, refuse: Refuse) -> str | None:
    """A key that may be absent, but must be text when it is written."""
    return require_text(raw, key, where, refuse) if key in raw else None


def unknown_keys(raw: Mapping[str, object], allowed: Iterable[str]) -> list[str]:
    """The keys ``raw`` declares that ``allowed`` does not, sorted so a message is stable."""
    return sorted(set(raw) - set(allowed))


def escape_cell(text: str) -> str:
    """One markdown table cell, with the pipe that would end the column escaped."""
    return text.replace("|", "\\|")


def missing_keys(raw: Mapping[str, object], required: Iterable[str]) -> list[str]:
    """The required keys ``raw`` omits, in declaration order so a message stays readable."""
    return [key for key in required if key not in raw]


@dataclass(frozen=True)
class Quadrant:
    """One of the four documentation quadrants, in navigation order."""

    key: str
    title: str
    order: int


@dataclass(frozen=True)
class Binding:
    """Who owns a page's facts: a rendering module, or a source symbol it mirrors."""

    generator: str | None = None
    source: str | None = None
    allow_source_fallback: bool = False


@dataclass(frozen=True)
class Page:
    """One published page: its front matter, its body, and how it was resolved."""

    path: str
    slug: str
    quadrant: str
    order: int | str
    title: str
    summary: str
    body: str
    generated: bool
    history: bool = False
    date: str | None = None
    entry: str | None = None
    entry_origin: str | None = None
    requires_execution: bool = False
    binding: Binding | None = None
    promises: tuple[str, ...] = ()


@dataclass(frozen=True)
class Registry:
    """Every published page, keyed by slug and by front-matter reference."""

    root: pathlib.Path
    quadrants: tuple[Quadrant, ...]
    pages: tuple[Page, ...]
    by_slug: Mapping[str, Page]
    by_ref: Mapping[str, Page]

    def for_quadrant(self, key: str) -> tuple[Page, ...]:
        """Every page in one quadrant, in navigation order."""
        return tuple(page for page in self.pages if page.quadrant == key)


QUADRANTS = (
    Quadrant("tutorials", "Tutorials", 1),
    Quadrant("how-to", "How-to guides", 2),
    Quadrant("reference", "Reference", 3),
    Quadrant("explanation", "Explanation", 4),
)
QUADRANT_KEYS = frozenset(item.key for item in QUADRANTS)
QUADRANT_ORDER = {item.key: item.order for item in QUADRANTS}
