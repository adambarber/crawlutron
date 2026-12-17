"""One example policy template: strategies, optional extraction, and limits."""

from typing import TypedDict

from crawlutron.models.json_value import JsonValue


class ExamplePolicy(TypedDict, total=False):
    """One example policy template the hints endpoint hands agents."""

    strategies: list[str]
    extraction: str
    limits: dict[str, int]
    browser_profile: dict[str, JsonValue]
    chunking: dict[str, JsonValue]
