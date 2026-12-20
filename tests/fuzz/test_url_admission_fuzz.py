"""URL admission under a generative corpus: every refusal is a declared literal (#2225).

The DNS-pin half of the ladder needs a resolver; it is covered by the resolver
double in the SSRF suite, so this harness fuzzes the pure admission half.
"""

from __future__ import annotations

import random

import pytest

from safe_url import normalized_url
from safe_url.host_policy import HostPolicy
from safe_url.normalized_url import NormalizedUrl, refusal_literals
from tests._fuzz_corpus import TEXT_ALPHABET, corpus, mutations, text_samples, walk
from tests.fuzz import _edge_table

pytestmark = pytest.mark.fuzz

SEED = 20260501
UNRESTRICTED = HostPolicy.unrestricted()
LITERALS = refusal_literals()
_VALID = "https://example.com/a/b?c=d&e=f"


def _sample(rng: random.Random) -> str:
    """Raw junk, a scheme-shaped input, or a corrupted copy of a valid URL."""
    kind = rng.randrange(4)
    if kind == 0:
        return text_samples(rng, max_len=40)
    if kind == 1:
        scheme = rng.choice(["http", "https", "ftp", "file", "javascript", "", "HTTPS"])
        return f"{scheme}://{text_samples(rng, max_len=16)}/{text_samples(rng, max_len=12)}"
    if kind == 2:
        tail = "".join(rng.choice(TEXT_ALPHABET) for _ in range(rng.randrange(0, 12)))
        return "https://example.com/" + tail
    return mutations(rng, _VALID, TEXT_ALPHABET, count=1)[0]


def _check_admission(raw: str) -> str | None:
    """The contract: a declared refusal literal, or an admitted and idempotent URL."""
    try:
        admitted = NormalizedUrl(raw, policy=UNRESTRICTED)
    except ValueError as error:
        reason = str(error)
        if reason not in LITERALS:
            return f"refusal is not a declared literal: {reason!r}"
        return None
    except Exception as error:
        return f"{type(error).__name__} escaped the admission door: {error!r}"
    try:
        again = NormalizedUrl(admitted.raw, policy=UNRESTRICTED)
    except Exception as error:
        return f"an admitted URL was refused on its own canonical form: {error!r}"
    if again.raw != admitted.raw:
        return f"canonicalization is not idempotent: {admitted.raw!r} -> {again.raw!r}"
    return None


def _admitted(raw: str) -> bool:
    """Whether the door admitted this input (the control half of every corpus row)."""
    try:
        NormalizedUrl(raw, policy=UNRESTRICTED)
    except ValueError:
        return False
    return True


def test_the_edge_table_meets_the_admission_contract() -> None:
    """Every checked-in hostile shape is a declared refusal or a stable admission."""
    walk("url/edges", _edge_table.edges("url"), _check_admission)


def test_the_seeded_corpus_meets_the_admission_contract() -> None:
    """Forty seeded draws, same corpus on every machine, all inside the contract."""
    walk("url/seeded", corpus(SEED, 40, _sample), _check_admission)


def test_corrupted_valid_urls_stay_inside_the_contract_and_some_are_admitted() -> None:
    """Mutation of a valid URL must not leak an exception, and must not all refuse."""
    rng = random.Random(SEED + 1)
    corrupted = mutations(rng, _VALID, TEXT_ALPHABET, count=40)
    walk("url/mutations", corrupted, _check_admission)
    assert any(_admitted(sample) for sample in corrupted), (
        "every mutation was refused: the corpus proves nothing"
    )


def test_a_foreign_exception_type_escaping_the_door_is_reported(monkeypatch) -> None:
    """The oracle bites when the ladder leaks something that is not a ValueError."""
    monkeypatch.setattr(normalized_url, "_canonical_parts", _raise_type_error)
    assert _check_admission("https://example.com/") is not None


def test_a_refusal_outside_the_declared_literals_is_reported(monkeypatch) -> None:
    """With the folding arm disabled, a foreign message is the violation it hides."""
    monkeypatch.setattr(normalized_url, "_canonical_parts", _raise_foreign_value_error)
    monkeypatch.setattr(normalized_url, "_refusal_literal", str)
    assert _check_admission("https://example.com/") is not None


def test_legitimate_refusals_and_admissions_stay_quiet() -> None:
    """The two-sided control: real refusals and a real admission raise no verdict."""
    for raw in (
        "http://169.254.169.254/latest/meta-data/",
        "https://user:pass@example.com/",
        "javascript:alert(1)",
    ):
        assert _check_admission(raw) is None, raw
    assert _check_admission(_VALID) is None


def _raise_type_error(raw: str, *, policy: HostPolicy) -> None:
    raise TypeError("a door that leaks its own bug")


def _raise_foreign_value_error(raw: str, *, policy: HostPolicy) -> None:
    raise ValueError("a message no literal names")
