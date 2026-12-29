"""Focus scoring and priority selection, pinned against hand-derived literals.

Each expected score in the table is written-out arithmetic, never the scorer's
own output: a scorer that agreed with itself would pass a test calling it twice.
"""

from __future__ import annotations

import pytest

from crawlutron.focus import FocusCandidate, FocusQuery, LexicalPriority, select_priority_batch
from tests._policy_factories import canonical

_SCORER = LexicalPriority()


def _candidate(url: str, *, anchor: str = "") -> FocusCandidate:
    return FocusCandidate(url=canonical(url), depth=0, anchor_text=anchor)


#: (description, candidate, hand-derived score). k1 = 1.2; weights anchor 1.0,
#: path 0.5, query-string 0.25; score = sum(w / (w + 1.2)) / terms.
_SCORE_TABLE = (
    ("python", _candidate("http://a/", anchor="Python"), 0.45454545454545453),
    ("python", _candidate("http://a/python/"), 0.29411764705882354),
    ("python", _candidate("http://a/?q=python"), 0.1724137931034483),
    ("python", _candidate("http://a/python", anchor="python"), 0.5555555555555555),
    ("python", _candidate("http://a/", anchor="python python"), 0.625),
    ("python asyncio", _candidate("http://a/", anchor="python"), 0.22727272727272727),
    ("python", _candidate("http://a/python?q=python", anchor="python"), 0.5932203389830508),
)


@pytest.mark.parametrize(("description", "candidate", "expected"), _SCORE_TABLE)
def test_a_score_is_the_hand_derived_weighted_saturation(
    description: str, candidate: FocusCandidate, expected: float
) -> None:
    assert _SCORER.score(FocusQuery.from_description(description), candidate) == pytest.approx(expected)


def test_a_path_only_match_scores_above_zero() -> None:
    """The path is a real field, not decoration: a match there must move the score."""
    score = _SCORER.score(FocusQuery.from_description("python"), _candidate("http://a/python/"))
    assert score > 0.0
    assert score == pytest.approx(0.29411764705882354)


def test_a_no_match_scores_zero() -> None:
    assert _SCORER.score(FocusQuery.from_description("python"), _candidate("http://a/rust/")) == 0.0


def test_empty_anchor_path_and_query_score_zero_without_raising() -> None:
    """An empty candidate is a legal cold start, not an error."""
    bare = FocusCandidate(url=canonical("http://a/"), depth=0)
    assert bare.anchor_text == ""
    assert bare.url.path == "/"
    assert bare.url.query == ""
    assert _SCORER.score(FocusQuery.from_description("python"), bare) == 0.0


def test_an_empty_term_tuple_scores_zero() -> None:
    """No terms is the absent-focus shape at the scorer, and it cannot divide by zero."""
    assert _SCORER.score(FocusQuery(terms=()), _candidate("http://a/", anchor="python")) == 0.0


def test_repeated_matches_saturate_below_the_ceiling() -> None:
    """BM25 saturation: more hits always help, less each time, and never reach 1.0."""
    query = FocusQuery.from_description("python")
    one = _SCORER.score(query, _candidate("http://a/", anchor="python"))
    two = _SCORER.score(query, _candidate("http://a/", anchor="python python"))
    many = _SCORER.score(query, _candidate("http://a/", anchor="python " * 100))
    assert one < two < many < 1.0
    assert two - one < one
    assert many == pytest.approx(0.9881422924901185)


def test_every_score_is_bounded_to_the_unit_interval() -> None:
    query = FocusQuery.from_description("python asyncio café")
    heavy = _candidate("http://a/python/asyncio?q=caf%C3%A9", anchor="python asyncio café " * 50)
    assert 0.0 <= _SCORER.score(query, heavy) <= 1.0


def test_casefold_is_the_only_declared_normalisation() -> None:
    """'Café' and 'cafe' are different terms: casefold lowercases, it does not strip accents."""
    accented = _candidate("http://a/", anchor="CAFÉ")
    assert _SCORER.score(FocusQuery.from_description("café"), accented) > 0.0
    assert _SCORER.score(FocusQuery.from_description("cafe"), accented) == 0.0


def test_a_term_matches_whole_tokens_only() -> None:
    """A term is a word, not a fragment: 'art' does not match 'article'."""
    article = _candidate("http://a/", anchor="article")
    assert _SCORER.score(FocusQuery.from_description("art"), article) == 0.0
    assert _SCORER.score(FocusQuery.from_description("article"), article) > 0.0


def test_from_description_casefolds_dedupes_and_keeps_first_seen_order() -> None:
    assert FocusQuery.from_description("Beta alpha BETA Alpha gamma").terms == ("beta", "alpha", "gamma")


@pytest.mark.parametrize("description", ["", "   ", "\t\n", "!!!", " -- "])
def test_an_empty_description_is_refused_not_read_as_absent_focus(description: str) -> None:
    """No focus is a legitimate state; an explicitly empty description is a caller bug."""
    with pytest.raises(ValueError, match="focus description is empty"):
        FocusQuery.from_description(description)


def test_a_punctuated_term_matches_like_its_token() -> None:
    """The query and the fields share ONE tokenizer, so 'python!' is not a dead term."""
    candidate = _candidate("http://a/", anchor="python")
    plain = _SCORER.score(FocusQuery.from_description("python"), candidate)
    assert FocusQuery.from_description("Python, python!").terms == ("python",)
    assert _SCORER.score(FocusQuery.from_description("python!"), candidate) == plain


def test_the_focus_models_declare_only_consumed_fields() -> None:
    """A declared field no slice reads is a silent no-op; re-add each with its reader."""
    assert not hasattr(FocusQuery.from_description("python"), "min_score")
    assert not hasattr(FocusCandidate(url=canonical("http://a/"), depth=0), "parent_score")


def test_a_later_inserted_higher_relevance_candidate_is_selected_first() -> None:
    query = FocusQuery.from_description("python")
    weak = _candidate("http://a/rust/", anchor="rust")
    strong = _candidate("http://a/", anchor="python")
    selected, remaining = select_priority_batch(
        [weak, strong], 1, priority=lambda candidate: _SCORER.score(query, candidate)
    )
    assert selected == [strong]
    assert remaining == [weak]


def test_equal_scores_keep_the_earlier_entry_in_either_list_order() -> None:
    """The tie-break is sequence position, not object identity: flip the input order."""
    first = _candidate("http://a/first")
    second = _candidate("http://a/second")

    def constant(_entry: FocusCandidate) -> float:
        return 0.5

    assert select_priority_batch([first, second], 1, priority=constant)[0] == [first]
    assert select_priority_batch([second, first], 1, priority=constant)[0] == [second]


def test_the_remaining_queue_keeps_its_original_order() -> None:
    entries = ["a", "b", "c", "d"]
    scores = {"a": 3.0, "b": 1.0, "c": 2.0, "d": 0.0}
    selected, remaining = select_priority_batch(entries, 2, priority=scores.__getitem__)
    assert selected == ["a", "c"]
    assert remaining == ["b", "d"]


def test_a_limit_of_zero_selects_nothing_and_leaves_the_queue() -> None:
    entries = ["a", "b"]
    assert select_priority_batch(entries, 0, priority=len) == ([], entries)


def test_a_negative_limit_selects_nothing() -> None:
    assert select_priority_batch(["a", "b"], -1, priority=len) == ([], ["a", "b"])


def test_a_limit_past_the_queue_selects_everything_in_priority_order() -> None:
    scores = {"a": 1.0, "b": 3.0, "c": 2.0}
    selected, remaining = select_priority_batch(["a", "b", "c"], 10, priority=scores.__getitem__)
    assert selected == ["b", "c", "a"]
    assert remaining == []


def test_selection_does_not_mutate_the_input() -> None:
    entries = ["a", "b", "c"]
    select_priority_batch(entries, 1, priority=len)
    assert entries == ["a", "b", "c"]


def test_focus_tokenization_does_not_use_bounded_regex_scanners(monkeypatch) -> None:
    """#2408: static-literal scan must not route through bounded regex."""
    import crawlutron.focus as focus_mod
    import safe_url.safe_regex as safe_regex

    assert not hasattr(focus_mod, "compile_bounded")
    assert not hasattr(focus_mod, "match_bounded")
    assert not hasattr(focus_mod, "_WORD")

    def boom(*_a, **_k):
        raise AssertionError("bounded regex scanner called")

    monkeypatch.setattr(safe_regex, "match_bounded", boom)
    monkeypatch.setattr(safe_regex, "compile_bounded", boom)
    assert focus_mod.FocusQuery.from_description("Python, python! asyncio_3").terms == (
        "python",
        "asyncio",
        "3",
    )
    assert focus_mod.FocusQuery.from_description("CAFÉ über_cool a1b2").terms == (
        "café",
        "über",
        "cool",
        "a1b2",
    )


_TOKEN_CASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("hello world", ("hello", "world")),
    ("café", ("café",)),
    ("CAFÉ", ("café",)),
    ("python!", ("python",)),
    ("python_asyncio", ("python", "asyncio")),
    ("a1b2", ("a1b2",)),
    ("über_cool", ("über", "cool")),
    ("hello--world", ("hello", "world")),
    ("  spaced  ", ("spaced",)),
    ("βeta", ("βeta",)),
    ("日本語", ("日本語",)),
    ("a_b_c", ("a", "b", "c")),
    ("e\u0301", ("e\u0301",)),
    ("٠١", ("٠١",)),
    ("A\u00aa", ("aª",)),
)


@pytest.mark.parametrize(("text", "expected"), _TOKEN_CASES)
def test_tokenization_parity_cases(text: str, expected: tuple[str, ...]) -> None:
    """#2408 parity: linear scanner preserves former regex tokenization."""
    from crawlutron.focus import FocusQuery

    assert FocusQuery.from_description(text).terms == expected


@pytest.mark.parametrize("text", ["", "!!!", " -- "])
def test_tokenization_empty_cases_refuse(text: str) -> None:
    """No-token input is refused by the public focus door."""
    from crawlutron.focus import FocusQuery

    with pytest.raises(ValueError):
        FocusQuery.from_description(text)
