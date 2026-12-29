"""#2408: deployment ref validation uses deterministic linear scanners (no regex)."""

from __future__ import annotations

import crawlutron._deployment_refs as mod
from crawlutron._deployment_refs import (
    _invalid_image_reason,
    _invalid_tag_reason,
    _valid_registry,
    docker_ref_refusal,
)


def test_validation_paths_do_not_use_bounded_regex_scanners():
    # Mutant: reintroduce compile_bounded/match_bounded regex scans.
    assert not hasattr(mod, "compile_bounded")
    assert not hasattr(mod, "match_bounded")
    assert not hasattr(mod, "_IMAGE_COMPONENT_RE")
    assert not hasattr(mod, "_REGISTRY_LABEL_RE")
    assert not hasattr(mod, "_PORT_RE")
    assert not hasattr(mod, "_TAG_RE")


def test_validation_paths_do_not_call_bounded_regex(monkeypatch):
    # Even if names were reintroduced, the validation paths must not call them.
    import crawlutron.safety.safe_regex as safe_regex

    def boom(*_a, **_k):
        raise AssertionError("bounded regex scanner called")

    monkeypatch.setattr(safe_regex, "match_bounded", boom)
    monkeypatch.setattr(safe_regex, "compile_bounded", boom)
    if hasattr(mod, "match_bounded"):
        monkeypatch.setattr(mod, "match_bounded", boom)
    if hasattr(mod, "compile_bounded"):
        monkeypatch.setattr(mod, "compile_bounded", boom)
    # exercise all four validation surfaces
    cases = [
        ("img", "1.2.3"),
        ("ghcr.io/adambarber/crawlutron", "1.2.3"),
        ("localhost:8080/name", "1.2.3"),
        ("registry.example.com:5000/repo/name", "1.2.3"),
        ("exam_ple/name", "1.2.3"),
        ("IMG", "1.2.3"),
        ("a_b.com/name", "1.2.3"),
        ("host:00001/name", "1.2.3"),
        ("host:65536/name", "1.2.3"),
        ("img", "good_tag-1.2"),
        ("img", "a" * 128),
        ("img", "a" * 129),
        ("img", ".bad"),
        ("", "1.2.3"),
        ("img", ""),
        ("img", "latest"),
    ]
    for image, tag in cases:
        docker_ref_refusal(image, tag)
    _invalid_image_reason("ghcr.io/adambarber/crawlutron")
    _invalid_tag_reason("1.2.3")
    _valid_registry("ab.com")


def test_docker_ref_refusal_parity():
    # valid
    assert docker_ref_refusal("img", "1.2.3") is None
    assert docker_ref_refusal("ghcr.io/adambarber/crawlutron", "1.2.3") is None
    assert docker_ref_refusal("localhost/name", "1.2.3") is None
    assert docker_ref_refusal("registry.example.com:5000/repo/name", "1.2.3") is None
    assert docker_ref_refusal("localhost:8080/name", "1.2.3") is None
    assert docker_ref_refusal("host:00001/name", "1.2.3") is None
    assert docker_ref_refusal("host:1/name", "1.2.3") is None
    assert docker_ref_refusal("exam_ple/name", "1.2.3") is None
    assert docker_ref_refusal("img", "good_tag-1.2") is None
    assert docker_ref_refusal("img", "a" * 128) is None

    # tag special / structural
    assert docker_ref_refusal("img", None) == "crawlutron up: --tag is required in docker mode\n"
    assert docker_ref_refusal("img", "latest") == "refusing to auto-deploy 'latest'; pass an explicit --tag\n"
    assert "tag is empty" in (docker_ref_refusal("img", "") or "")
    assert "does not match Docker tag grammar" in (docker_ref_refusal("img", "a" * 129) or "")
    assert "does not match Docker tag grammar" in (docker_ref_refusal("img", ".bad") or "")
    assert "option-shaped" in (docker_ref_refusal("img", "-bad") or "")

    # image structural
    assert "image is empty" in (docker_ref_refusal("", "1.2.3") or "")
    assert "option-shaped" in (docker_ref_refusal("-a/name", "1.2.3") or "")
    assert "empty path component" in (docker_ref_refusal("a//b", "1.2.3") or "")
    assert "outside lowercase Docker-safe names" in (docker_ref_refusal("IMG", "1.2.3") or "")
    assert "outside lowercase Docker-safe names" in (docker_ref_refusal("img/Bad", "1.2.3") or "")

    # registry/port validation
    assert "registry must be host[:port]/name" in (docker_ref_refusal("a_b.com/name", "1.2.3") or "")
    assert "registry must be host[:port]/name" in (docker_ref_refusal("a..b/name", "1.2.3") or "")
    assert "registry must be host[:port]/name" in (docker_ref_refusal("a-.com/name", "1.2.3") or "")
    assert "registry must be host[:port]/name" in (docker_ref_refusal("a.com-/name", "1.2.3") or "")
    assert "registry must be host[:port]/name" in (docker_ref_refusal("host:0/name", "1.2.3") or "")
    assert "registry must be host[:port]/name" in (docker_ref_refusal("host:65536/name", "1.2.3") or "")
    assert "registry must be host[:port]/name" in (docker_ref_refusal("host:/name", "1.2.3") or "")
    assert "registry must be host[:port]/name" in (docker_ref_refusal("host:12a/name", "1.2.3") or "")


def test_component_and_tag_edge_cases():
    # image component boundaries
    assert _invalid_image_reason("a") is None
    assert _invalid_image_reason("a-b") is None
    assert _invalid_image_reason("a_b") is None
    assert _invalid_image_reason("ab-") is not None
    assert _invalid_image_reason("-ab") is not None
    assert _invalid_image_reason("a.") is not None
    assert _invalid_image_reason("a--b") is not None
    assert _invalid_image_reason("a-.b") is not None

    # tag boundaries
    assert _invalid_tag_reason("A") is None
    assert _invalid_tag_reason("_") is None
    assert _invalid_tag_reason("0") is None
    assert _invalid_tag_reason("A" * 128) is None
    assert _invalid_tag_reason("A" * 129) is not None
    assert _invalid_tag_reason(".x") is not None
    assert _invalid_tag_reason("-x") is not None
    assert _invalid_tag_reason("latest") is None  # grammar allows; docker_ref_refusal refuses separately

    # registry labels/host
    assert _valid_registry("localhost") is True
    assert _valid_registry("ab.com") is True
    assert _valid_registry("A1-b2.C3") is True
    assert _valid_registry("localhost:5000") is True
    assert _valid_registry("") is False
    assert _valid_registry("a_b.com") is False
    assert _valid_registry("-a.com") is False
    assert _valid_registry("a-.com") is False
    assert _valid_registry("a.com-") is False
    assert _valid_registry("a..b") is False
    assert _valid_registry("a") is False  # single label, no dot, not localhost
