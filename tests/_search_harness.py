"""Shared builders for the search endpoint quota suite."""

from __future__ import annotations


def search_caller(caller_id: str, max_concurrency: int):
    """One authenticated search caller with the given concurrency budget."""
    from crawlutron.models.caller_identity import CallerIdentity

    return CallerIdentity(caller_id=caller_id, authenticated=True, max_concurrency=max_concurrency)


def search_request(query: str):
    """One search request model for the endpoint-direct tests."""
    from crawlutron.models.search_request import SearchRequest

    return SearchRequest(query=query)


def search_result_item(url: str, title: str, description: str):
    """One provider result item for the endpoint-direct tests."""
    from crawlutron.models.search_result_item import SearchResultItem

    return SearchResultItem(url=url, title=title, description=description)


__all__ = ["search_caller", "search_request", "search_result_item"]
