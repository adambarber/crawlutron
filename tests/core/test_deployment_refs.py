"""#2408: deployment ref validation uses deterministic linear scanners (no regex)."""

from __future__ import annotations

from crawlutron._deployment_refs import docker_ref_refusal


def _refuses(image: str, tag: str | None) -> str:
    refusal = docker_ref_refusal(image, tag)
    assert refusal is not None
    return refusal


def test_validation_paths_do_not_call_bounded_regex(monkeypatch):
    """Validation paths must not call bounded regex scanners."""
    import crawlutron.safety.safe_regex as safe_regex

    def _boom(*_a: object, **_k: object) -> None:
        raise AssertionError("bounded regex scanner called")

    for attr in ("match_bounded", "compile_bounded"):
        monkeypatch.setattr(safe_regex, attr, _boom)
    for image, tag in (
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
    ):
        docker_ref_refusal(image, tag)


def test_docker_ref_accepts_valid_refs():
    for image, tag in (
        ("img", "1.2.3"),
        ("ghcr.io/adambarber/crawlutron", "1.2.3"),
        ("localhost/name", "1.2.3"),
        ("registry.example.com:5000/repo/name", "1.2.3"),
        ("localhost:8080/name", "1.2.3"),
        ("host:00001/name", "1.2.3"),
        ("host:1/name", "1.2.3"),
        ("exam_ple/name", "1.2.3"),
        ("img", "good_tag-1.2"),
        ("img", "a" * 128),
    ):
        assert docker_ref_refusal(image, tag) is None


def test_docker_ref_refuses_bad_tags():
    assert docker_ref_refusal("img", None) == "crawlutron up: --tag is required in docker mode\n"
    assert docker_ref_refusal("img", "latest") == "refusing to auto-deploy 'latest'; pass an explicit --tag\n"
    assert "tag is empty" in _refuses("img", "")
    assert "does not match Docker tag grammar" in _refuses("img", "a" * 129)
    assert "does not match Docker tag grammar" in _refuses("img", ".bad")
    assert "option-shaped" in _refuses("img", "-bad")


def test_docker_ref_refuses_bad_images():
    assert "image is empty" in _refuses("", "1.2.3")
    assert "option-shaped" in _refuses("-a/name", "1.2.3")
    assert "empty path component" in _refuses("a//b", "1.2.3")
    assert "outside lowercase Docker-safe names" in _refuses("IMG", "1.2.3")
    assert "outside lowercase Docker-safe names" in _refuses("img/Bad", "1.2.3")


def test_docker_ref_refuses_bad_registry_or_port():
    for image in (
        "a_b.com/name",
        "a..b/name",
        "a-.com/name",
        "a.com-/name",
        "host:0/name",
        "host:65536/name",
        "host:/name",
        "host:12a/name",
    ):
        assert "registry must be host[:port]/name" in _refuses(image, "1.2.3")


def test_docker_ref_component_edge_cases():
    for image in ("a", "a-b", "a_b"):
        assert docker_ref_refusal(image, "1.2.3") is None
    for image in ("ab-", "-ab", "a.", "a--b", "a-.b"):
        _refuses(image, "1.2.3")


def test_docker_ref_tag_edge_cases():
    for tag in ("A", "_", "0", "A" * 128):
        assert docker_ref_refusal("img", tag) is None
    for tag in ("A" * 129, ".x", "-x"):
        assert "tag" in _refuses("img", tag).lower()


def test_docker_ref_registry_edge_cases():
    for image in ("localhost", "ab.com", "A1-b2.C3", "localhost:5000"):
        assert docker_ref_refusal(f"{image}/name", "1.2.3") is None
    for host in ("a_b.com", "-a.com", "a-.com", "a.com-", "a..b"):
        _refuses(f"{host}/name", "1.2.3")
