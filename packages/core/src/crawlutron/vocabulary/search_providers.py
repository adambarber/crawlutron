"""The search provider names an operator's ``CRAWLUTRON_SEARCH_PROVIDER`` may select.

The settings refusal, the registry that dispatches and the keyless provider all read
this one declaration, so a selectable name and a constructible provider cannot drift.
"""

from __future__ import annotations

from typing import Final

#: The selection that resolves to the first configured keyed provider.
AUTO_PROVIDER: Final[str] = "auto"
#: The keyless provider: always constructible, and what ``auto`` lands on with no key.
KEYLESS_PROVIDER: Final[str] = "duckduckgo"
#: The keyed providers in priority order: the order ``auto`` walks them.
KEYED_PROVIDERS: Final[tuple[str, ...]] = ("tavily", "brave", "serper")
#: Every name ``CRAWLUTRON_SEARCH_PROVIDER`` accepts: the parse refusal names these.
SELECTABLE_PROVIDERS: Final[tuple[str, ...]] = (AUTO_PROVIDER, KEYLESS_PROVIDER, *KEYED_PROVIDERS)
