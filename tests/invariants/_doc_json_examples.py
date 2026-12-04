"""The fenced request-example gate: a live doc's JSON payload must validate."""

from __future__ import annotations

import json
import pathlib
import re

from pydantic import BaseModel

from crawlutron.models.crawl_policy import CrawlPolicy
from crawlutron.models.crawl_request import CrawlRequest
from crawlutron.models.json_value import JsonValue
from crawlutron.models.render_request import RenderRequest
from tests._workflow_documents import _live_documents
from tests.chokepoint_paths import REPO_ROOT
from tests.chokepoint_walks import discovered_files

_FENCED_JSON = re.compile(r"```json\n(.*?)```", re.DOTALL)


def _classify_request_shape(payload: dict[str, JsonValue]) -> type[BaseModel] | None:
    """The live model a JSON object claims to be, or None when it is not a request."""
    if "strategies" in payload:
        return CrawlPolicy
    if "options" in payload and ("url" in payload or "urls" in payload):
        return RenderRequest
    if "url" in payload or "urls" in payload:
        return CrawlRequest
    return None


def _doc_example_offenders(root: pathlib.Path = REPO_ROOT, documents: list[str] | None = None) -> list[str]:
    """Every fenced request-payload example in a live doc must validate against its model.

    Blocks that do not parse or do not name a request shape are skipped.
    """
    offenders: list[str] = []
    contents = discovered_files(root, "*.md", include_content=True)
    for name in _live_documents() if documents is None else documents:
        document = root / name
        for index, block in enumerate(_FENCED_JSON.findall(contents[document]), start=1):
            try:
                payload = json.loads(block)
            except json.JSONDecodeError:
                continue
            model = _classify_request_shape(payload)
            if model is None:
                continue
            try:
                model.model_validate(payload)
            except Exception as error:
                first = str(error).split("\n")[0]
                offenders.append(f"{name} json example #{index} is rejected by {model.__name__}: {first}")
    return offenders
