"""Script-structure rules over the AST-derived typed facts."""

from __future__ import annotations

from collections.abc import Iterator

from tests.config._bundle import Bundle, _finding
from tests.config._policy import Finding, RuleId


def conftest_bytecode_enabled(bundle: Bundle) -> Iterator[Finding]:
    """conftest must never disable bytecode writes for the xdist fleet."""
    for fact in bundle.conftest.facts:
        if fact.kind == "env-key" and fact.name == "PYTHONDONTWRITEBYTECODE":
            yield _finding(
                RuleId.CONFTEST_BYTECODE_ENABLED,
                bundle.conftest.path.name,
                fact.line,
                "conftest disables bytecode writes via PYTHONDONTWRITEBYTECODE",
            )


def image_release_script(bundle: Bundle) -> Iterator[Finding]:
    """The publish script keeps its registry contract, the smoke its runtime contract."""
    image = bundle.image
    # The registry roster lives in the one shared door; the build script names the
    # push surface, and a bite on either side reds the same rule.
    if not bundle.common.has_string("ghcr.io"):
        yield _finding(
            RuleId.IMAGE_RELEASE_SCRIPT,
            bundle.common.path.name,
            1,
            "the shared door lost the 'ghcr.io' registry",
        )
    for value in ("docker", "push"):
        if not image.has_string(value):
            yield _finding(
                RuleId.IMAGE_RELEASE_SCRIPT, image.path.name, 1, f"image script lost the {value!r} contract"
            )
    if not any(fact.name == "lower" for fact in (*image.of_kind("call"), *bundle.common.of_kind("call"))):
        yield _finding(RuleId.IMAGE_RELEASE_SCRIPT, image.path.name, 1, "a tag must be lowercased before use")
    smoke = bundle.smoke
    for value in ("CRAWLUTRON_HOST=0.0.0.0", "CRAWLUTRON_EGRESS_PROXY_URL="):
        if not smoke.has_string(value):
            yield _finding(
                RuleId.IMAGE_RELEASE_SCRIPT, smoke.path.name, 1, f"smoke script lost the {value!r} contract"
            )
    functions = {fact.name for fact in smoke.of_kind("function")}
    if "_check_baked_version" not in functions:
        yield _finding(
            RuleId.IMAGE_RELEASE_SCRIPT, smoke.path.name, 1, "smoke script must check the baked version"
        )
    if "_check_baked_proxy" not in functions:
        yield _finding(
            RuleId.IMAGE_RELEASE_SCRIPT, smoke.path.name, 1, "smoke script must check the baked proxy"
        )
    if not smoke.has_compare("baked_version", "!=", "native_version"):
        yield _finding(
            RuleId.IMAGE_RELEASE_SCRIPT,
            smoke.path.name,
            1,
            "baked version must be compared with the tag version",
        )
    # Verify _smoke_image calls _check_baked_proxy
    calls = {fact.name for fact in smoke.of_kind("call")}
    if "_check_baked_proxy" not in calls:
        yield _finding(
            RuleId.IMAGE_RELEASE_SCRIPT,
            smoke.path.name,
            1,
            "_smoke_image must call _check_baked_proxy",
        )
