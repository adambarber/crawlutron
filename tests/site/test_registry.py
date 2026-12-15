"""One row per refusal the registry can pronounce, each provoking that refusal alone.

The registry REFUSES rather than warns, so every row pins its verdict string: a refusal that
cannot be told apart from a page that published is not a refusal.
"""

from __future__ import annotations

import pathlib

import pytest

from scripts.site import model
from tests.chokepoint_paths import REPO_ROOT

GOOD = """slug = "example"
quadrant = "explanation"
order = 1
title = "Example"
summary = "An example page."
"""


def page(root: pathlib.Path, relative: str, front: str = GOOD, body: str = "Body.\n") -> pathlib.Path:
    """Write one page, its front matter fenced by ``+++`` exactly as a reader would find it."""
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"+++\n{front}\n+++\n\n{body}", encoding="utf-8")
    return path


def refusal(root: pathlib.Path) -> model.RegistryRefusal:
    """Load the site under ``root`` and return the refusal it raised."""
    with pytest.raises(model.RegistryRefusal) as raised:
        model.load_registry(root)
    return raised.value


def landing(front: str = "") -> str:
    """The front matter of a valid index page, plus whatever the row under test appends."""
    return GOOD.replace('"example"', '"index"').replace("order = 1", "order = 0") + front


def reference(front: str = "") -> str:
    """The front matter of a reference page named ``facts``, plus what the row appends."""
    return GOOD.replace('"example"', '"facts"').replace("explanation", "reference") + front


def test_every_page_under_the_site_root_is_published(tmp_path: pathlib.Path) -> None:
    """A well-formed site loads, in quadrant order, and the index is the landing page."""
    page(tmp_path, "site/index.md", landing(), "# Home\n")
    page(
        tmp_path,
        "site/deeper/second.md",
        GOOD.replace('"example"', '"second"').replace("order = 1", "order = 2"),
    )
    registry = model.load_registry(tmp_path)
    assert [published.slug for published in registry.pages] == ["index", "second"]
    assert registry.by_slug["index"].title == "Example"
    assert registry.for_quadrant("explanation") == registry.pages


def test_a_document_outside_the_site_root_is_never_read(tmp_path: pathlib.Path) -> None:
    """``docs/`` cannot publish: the one discovery expression reads ``site/`` and nothing else."""
    page(tmp_path, "site/index.md", landing())
    page(tmp_path, "docs/leaked.md", GOOD.replace('"example"', '"leaked"') + 'sumary = "typo"\n')
    assert [published.slug for published in model.load_registry(tmp_path).pages] == ["index"]


def test_the_index_page_must_be_explanation(tmp_path: pathlib.Path) -> None:
    """The landing page introduces the site, so a how-to index is a red."""
    page(tmp_path, "site/index.md", landing().replace("explanation", "how-to"))
    assert refusal(tmp_path).verdict == model.INDEX_NOT_EXPLANATION


def test_a_required_field_cannot_be_omitted(tmp_path: pathlib.Path) -> None:
    """Dropping the summary is a red naming the missing key, not a page with an empty blurb."""
    page(tmp_path, "site/index.md", landing().replace('summary = "An example page."\n', ""))
    refused = refusal(tmp_path)
    assert refused.verdict == model.MISSING_FIELD
    assert "summary" in refused.detail


def test_an_unknown_front_matter_key_is_refused(tmp_path: pathlib.Path) -> None:
    """A typo in a key is a red: a misspelled field would otherwise be silently ignored."""
    page(tmp_path, "site/index.md", landing('sumary = "typo"\n'))
    assert refusal(tmp_path).verdict == model.UNKNOWN_KEY


def test_two_pages_cannot_share_a_slug(tmp_path: pathlib.Path) -> None:
    """A repeated slug makes every reference to it ambiguous."""
    page(tmp_path, "site/index.md", landing())
    page(tmp_path, "site/copy.md", GOOD.replace('"example"', '"index"').replace("order = 1", "order = 5"))
    assert refusal(tmp_path).verdict == model.DUPLICATE_SLUG


def test_two_pages_cannot_share_a_quadrant_order(tmp_path: pathlib.Path) -> None:
    """Navigation order is a position, so two pages cannot hold the same one."""
    page(tmp_path, "site/index.md", landing())
    page(tmp_path, "site/one.md", GOOD)
    page(tmp_path, "site/two.md", GOOD.replace('"example"', '"two"'))
    assert refusal(tmp_path).verdict == model.DUPLICATE_ORDER


def test_history_without_a_date_is_refused(tmp_path: pathlib.Path) -> None:
    """A historical page with no date cannot be filed, so it is refused."""
    page(tmp_path, "site/index.md", landing("history = true\n"))
    assert refusal(tmp_path).verdict == model.HISTORY_WITHOUT_DATE


def test_a_date_on_a_live_page_is_refused(tmp_path: pathlib.Path) -> None:
    """A date that is not a history date implies an authoring time the page does not have."""
    page(tmp_path, "site/index.md", landing('date = "2026-12-15"\n'))
    assert refusal(tmp_path).verdict == model.DATE_WITHOUT_HISTORY


def test_a_generator_that_does_not_import_is_refused(tmp_path: pathlib.Path) -> None:
    """A binding naming a module that does not exist can never own a page's facts."""
    page(tmp_path, "site/index.md", landing('binding = { generator = "no.such.module" }\n'))
    assert refusal(tmp_path).verdict == model.GENERATOR_WITHOUT_RENDER


def test_a_generator_without_render_is_refused(tmp_path: pathlib.Path) -> None:
    """A module that imports but declares no ``render(root)`` cannot produce a page."""
    page(tmp_path, "site/index.md", landing('binding = { generator = "json" }\n'))
    assert refusal(tmp_path).verdict == model.GENERATOR_WITHOUT_RENDER


def test_a_source_symbol_that_does_not_import_is_refused(tmp_path: pathlib.Path) -> None:
    """A binding to a symbol nobody can resolve is a citation of a fact that is not there."""
    page(tmp_path, "site/index.md", landing('binding = { source = "scripts.site.model:absent" }\n'))
    assert refusal(tmp_path).verdict == model.SOURCE_UNIMPORTABLE


def test_a_shell_listing_must_declare_execution(tmp_path: pathlib.Path) -> None:
    """A runnable listing beside ``requires_execution = false`` is a claim nobody ran."""
    page(tmp_path, "site/index.md", landing(), "```sh\nmake test\n```\n")
    assert refusal(tmp_path).verdict == model.EXECUTION_CONTRADICTION


def test_a_reference_page_needs_a_source_of_truth(tmp_path: pathlib.Path) -> None:
    """A reference page with neither binding nor a named future generator is a future lie."""
    page(tmp_path, "site/index.md", landing())
    page(tmp_path, "site/facts.md", reference())
    refused = refusal(tmp_path)
    assert refused.verdict == model.REFERENCE_WITHOUT_BINDING
    assert "ungenerated" in refused.detail


def test_a_reference_page_may_name_the_generator_it_awaits(tmp_path: pathlib.Path) -> None:
    """``ungenerated`` is allowed while it names the generator that should own the page."""
    page(tmp_path, "site/index.md", landing())
    page(
        tmp_path,
        "site/facts.md",
        reference('ungenerated = "scripts.site.property_inventory"\n'),
    )
    assert [published.slug for published in model.load_registry(tmp_path).pages] == ["facts", "index"]
    assert model.load_registry(tmp_path).by_slug["facts"].generated is False


def test_an_unfenced_page_is_refused(tmp_path: pathlib.Path) -> None:
    """A page with no front matter cannot be classified, so the build stops and says how to start."""
    (tmp_path / "site").mkdir()
    (tmp_path / "site/index.md").write_text("# No front matter\n", encoding="utf-8")
    refused = refusal(tmp_path)
    assert refused.verdict == model.UNOPENED
    assert model.FENCE in refused.detail


def test_the_generator_owns_the_whole_page_including_its_front_matter(tmp_path: pathlib.Path) -> None:
    """A hand-written title on a generated page is ignored: the generator's page is the page."""
    page(tmp_path, "site/index.md", landing('binding = { generator = "tests.site._stub_generator" }\n'))
    (tmp_path / "stub-page.md").write_text(
        "+++\n" + landing().replace('"index"', '"rendered"') + "+++\n\nRendered.\n", encoding="utf-8"
    )
    published = model.load_registry(tmp_path).pages[0]
    assert published.generated
    assert published.title == "Example"
    assert published.slug == "rendered"
    assert published.body.strip() == "Rendered."


def test_a_generated_page_is_re_parsed_by_the_same_validator(tmp_path: pathlib.Path) -> None:
    """A generator that emits front matter the schema refuses is a red naming the generator."""
    page(tmp_path, "site/index.md", landing('binding = { generator = "tests.site._stub_generator" }\n'))
    (tmp_path / "stub-page.md").write_text(
        "+++\n"
        + landing().replace('summary = "An example page."\n', "").replace('"index"', '"rendered"')
        + "+++\n\nRendered.\n",
        encoding="utf-8",
    )
    refused = refusal(tmp_path)
    assert refused.verdict == model.MISSING_FIELD
    assert "rendered by its generator" in refused.detail


def test_the_published_site_still_parses() -> None:
    """The real tree is the control row: the refusals above never quiet the live site."""
    registry = model.load_registry(REPO_ROOT)
    assert registry.by_slug["index"].quadrant == model.INDEX_QUADRANT


def test_unparsable_front_matter_is_refused(tmp_path: pathlib.Path) -> None:
    """Front matter that is not TOML is refused, never guessed at."""
    page(tmp_path, "site/index.md", landing('unterminated = "\n'))
    assert refusal(tmp_path).verdict == model.MALFORMED


def test_a_field_of_the_wrong_shape_is_refused(tmp_path: pathlib.Path) -> None:
    """A scalar where the schema wants a different type is refused by name, not coerced."""
    page(tmp_path, "site/index.md", landing().replace("order = 0", 'order = "zero"'))
    assert refusal(tmp_path).verdict == model.BAD_FIELD


def test_an_unknown_quadrant_is_refused(tmp_path: pathlib.Path) -> None:
    """A quadrant outside the four is refused, and the message lists the four."""
    page(tmp_path, "site/index.md", landing().replace('"explanation"', '"howto"'))
    refused = refusal(tmp_path)
    assert refused.verdict == model.UNKNOWN_QUADRANT
    assert "explanation" in refused.detail


def test_a_site_with_no_pages_is_refused(tmp_path: pathlib.Path) -> None:
    """An empty site root publishes nothing, which is a refusal rather than a green."""
    (tmp_path / "site").mkdir()
    assert refusal(tmp_path).verdict == model.NO_PAGES


def test_a_page_cannot_promise_a_quadrant_that_publishes_nothing(tmp_path: pathlib.Path) -> None:
    """The index may only send a reader where a page already is."""
    page(tmp_path, "site/index.md", landing('promises = ["explanation", "reference"]\n'))
    refused = refusal(tmp_path)
    assert refused.verdict == model.EMPTY_QUADRANT
    assert "reference" in refused.detail


def test_a_promise_of_a_quadrant_with_a_page_is_accepted(tmp_path: pathlib.Path) -> None:
    """The control row for the refusal above: a promise the site can keep loads clean."""
    page(tmp_path, "site/index.md", landing('promises = ["explanation"]\n'))
    assert model.load_registry(tmp_path).pages[0].promises == ("explanation",)
