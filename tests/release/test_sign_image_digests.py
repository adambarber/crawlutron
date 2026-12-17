"""Behavioral tests for scripts/release/sign_image_digests.py."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests._host_assert import host_in_text
from tests.release._fake_run import FakeRun
from tests.release._script_loader import load_script

_INDEX = "sha256:" + "a" * 64
_AMD64 = "sha256:" + "b" * 64
_ARM64 = "sha256:" + "c" * 64


def _index_document() -> str:
    return json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.docker.distribution.manifest.list.v2+json",
            "manifests": [
                {"digest": _AMD64, "platform": {"os": "linux", "architecture": "amd64"}},
                {"digest": _ARM64, "platform": {"os": "linux", "architecture": "arm64"}},
            ],
        }
    )


def _module_with_registry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    module = load_script("sign_image_digests")
    fake = FakeRun()
    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: _index_document())
    monkeypatch.setattr(module, "_run", fake)
    _logged_in(monkeypatch, tmp_path)
    return module, fake


def _logged_in(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, host: str = "ghcr.io") -> None:
    """The config the workflow's login step writes; rows never read the real one."""
    config = tmp_path / "docker"
    config.mkdir(exist_ok=True)
    (config / "config.json").write_text(json.dumps({"auths": {host: {"auth": "stub"}}}))
    monkeypatch.setenv("DOCKER_CONFIG", str(config))


def _config_document(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, document: dict[str, object]) -> None:
    """Stage exactly the docker config document a row is about."""
    config = tmp_path / "docker"
    config.mkdir(exist_ok=True)
    (config / "config.json").write_text(json.dumps(document))
    monkeypatch.setenv("DOCKER_CONFIG", str(config))


def test_the_root_tag_names_the_image_the_release_published(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A root release publishes one image per version; the tag is the version."""
    from scripts.release._common import image_version, published_refs

    monkeypatch.delenv("DOCKERHUB_USERNAME", raising=False)
    assert image_version("crawlutron-v0.6.2") == "0.6.2"
    assert published_refs("0.6.2", "adambarber") == (
        "ghcr.io/adambarber/crawlutron:0.6.2",
        "ghcr.io/adambarber/crawlutron:latest",
    )


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        ("crawlutron-sdk-v0.6.2", None),
        ("v0.6.2", None),
        ("crawlutron-v0.7.0+local", "0.7.0+local"),
    ],
)
def test_only_a_root_release_publishes_an_image(tag: str, version: str | None) -> None:
    """A component tag shares the commit but publishes no image; a local segment is retagged."""
    from scripts.release._common import image_version

    assert image_version(tag) == version


def test_every_platform_digest_is_read_from_the_index() -> None:
    """Signing only the index leaves the manifests a runtime pulls unsigned."""
    module = load_script("sign_image_digests")
    assert module._platform_digests(_index_document()) == (_AMD64, _ARM64)


def test_a_single_arch_manifest_lists_no_platforms() -> None:
    """A manifest, not an index: nothing to enumerate, and the index digest still signs."""
    module = load_script("sign_image_digests")
    assert module._platform_digests(json.dumps({"schemaVersion": 2, "config": {}})) == ()


@pytest.mark.parametrize("document", ["[]", '{"manifests": 3}'])
def test_a_malformed_index_refuses_rather_than_guessing(document: str) -> None:
    """A shape this cannot read must raise, never silently sign an empty list."""
    module = load_script("sign_image_digests")
    with pytest.raises((ValueError, TypeError)):
        module._platform_digests(document)


def test_the_index_digest_is_taken_from_the_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The value signed is the registry's answer, never a locally assumed digest."""
    module = load_script("sign_image_digests")
    commands: list[list[str]] = []

    def resolve(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, f"{_INDEX}\n", "")

    monkeypatch.setattr(module, "_run", resolve)

    assert module._index_digest("ghcr.io/adambarber/crawlutron:0.6.2") == _INDEX
    assert commands[0][:3] == ["docker", "buildx", "imagetools"]
    assert commands[0][-1] == "ghcr.io/adambarber/crawlutron:0.6.2"


def test_a_failed_resolution_exits_3(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unreachable registry is a named failure, not an empty signature list."""
    module = load_script("sign_image_digests")
    fake = FakeRun(returncode=1, stderr="denied")
    monkeypatch.setattr(module, "_run", fake)
    with pytest.raises(SystemExit) as exc:
        module._index_digest("ghcr.io/adambarber/crawlutron:0.6.2")
    assert exc.value.code == 3


def test_the_raw_index_is_read_from_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform list comes from the published index, never a composed guess."""
    module = load_script("sign_image_digests")
    commands: list[list[str]] = []

    def read(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        commands.append(list(command))
        return subprocess.CompletedProcess(command, 0, _index_document(), "")

    monkeypatch.setattr(module, "_run", read)

    assert module._raw_index("ghcr.io/adambarber/crawlutron:0.6.2") == _index_document()
    assert commands[0][:4] == ["docker", "buildx", "imagetools", "inspect"]
    assert commands[0][-2:] == ["--raw", "ghcr.io/adambarber/crawlutron:0.6.2"]


def test_a_failed_raw_index_read_exits_3(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unreadable index stops the run: an unsigned platform must not pass silently."""
    module = load_script("sign_image_digests")
    monkeypatch.setattr(module, "_run", FakeRun(returncode=1, stderr="denied"))

    with pytest.raises(SystemExit) as exc:
        module._raw_index("ghcr.io/adambarber/crawlutron:0.6.2")
    assert exc.value.code == 3
    assert "cannot read the index" in capsys.readouterr().err


def test_main_signs_the_index_and_each_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Three signatures per tag: the index and both platform manifests."""
    module, fake = _module_with_registry(monkeypatch, tmp_path)
    monkeypatch.setenv("IMAGE", "ghcr.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 0

    signed = [command[-1] for command in fake.commands if command[0] == "cosign"]
    assert signed == [
        f"ghcr.io/adambarber/crawlutron:0.6.2@{_INDEX}",
        f"ghcr.io/adambarber/crawlutron:0.6.2@{_AMD64}",
        f"ghcr.io/adambarber/crawlutron:0.6.2@{_ARM64}",
    ]


def test_a_missing_registry_config_names_the_login_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the token-hungry-login mutant: signing needs a config, never a secret."""
    module = load_script("sign_image_digests")
    fake = FakeRun()
    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: _index_document())
    monkeypatch.setattr(module, "_run", fake)
    monkeypatch.setenv("DOCKER_CONFIG", str(tmp_path / "absent"))
    monkeypatch.setenv("IMAGE", "ghcr.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 3
    assert "run the login step first" in capsys.readouterr().err
    assert fake.commands == []


def test_a_config_for_another_registry_is_not_a_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the any-config-passes mutant: cosign needs this host, not some host."""
    module = load_script("sign_image_digests")
    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: _index_document())
    monkeypatch.setattr(module, "_run", FakeRun())
    _logged_in(monkeypatch, tmp_path, host="docker.io")
    monkeypatch.setenv("IMAGE", "ghcr.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 3
    assert "no docker config for ghcr.io" in capsys.readouterr().err


@pytest.mark.parametrize(
    "document",
    ['{"manifests": [{"platform": {}}]}', '{"manifests": ["sha256:x"]}'],
)
def test_an_unreadable_index_entry_refuses_rather_than_skipping_it(document: str) -> None:
    """Kills the filter mutant: a reduced signature set is not a successful one."""
    module = load_script("sign_image_digests")
    with pytest.raises(ValueError, match="must name a digest"):
        module._platform_digests(document)


def test_docker_hub_logins_are_stored_under_their_legacy_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills the literal-host mutant: Docker Hub never keys auths as "docker.io"."""
    module = load_script("sign_image_digests")
    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: _index_document())
    monkeypatch.setattr(module, "_run", FakeRun())
    _config_document(
        monkeypatch,
        tmp_path,
        {"auths": {"https://index.docker.io/v1/": {"auth": "stub"}}},
    )
    monkeypatch.setenv("IMAGE", "docker.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 0


def test_a_credential_store_is_a_credential(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Kills the auths-only mutant: a credsStore runner has no auths row at all."""
    module = load_script("sign_image_digests")
    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: _index_document())
    monkeypatch.setattr(module, "_run", FakeRun())
    _config_document(monkeypatch, tmp_path, {"credsStore": "osxkeychain", "auths": {}})
    monkeypatch.setenv("IMAGE", "ghcr.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 0


def test_a_malformed_index_reaches_the_typed_exit_not_a_traceback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Kills the unguarded-boundary mutant: a bad index exits 3, never escapes."""
    module = load_script("sign_image_digests")
    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: "not json")
    monkeypatch.setattr(module, "_run", FakeRun())
    _logged_in(monkeypatch, tmp_path)
    monkeypatch.setenv("IMAGE", "ghcr.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 3
    assert "cannot read the digest list" in capsys.readouterr().err


def test_one_platform_repeated_in_the_index_is_signed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A digest that appears twice is one signature, never a duplicate push."""
    module = load_script("sign_image_digests")
    repeated = json.dumps({"manifests": [{"digest": _INDEX}, {"digest": _AMD64}]})
    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: repeated)
    assert module.digests("ghcr.io/adambarber/crawlutron:0.6.2") == (_INDEX, _AMD64)


def test_a_non_digest_reference_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Signing a tag name would sign a mutable pointer; only a digest is acceptable."""
    module = load_script("sign_image_digests")
    monkeypatch.setattr(module, "_index_digest", lambda reference: "latest")
    monkeypatch.setattr(module, "_raw_index", lambda reference: "{}")
    monkeypatch.setattr(module, "_run", FakeRun())
    _logged_in(monkeypatch, tmp_path)
    monkeypatch.setenv("IMAGE", "ghcr.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 3
    assert "not a sha256: digest" in capsys.readouterr().err


def test_a_failed_signature_exits_4(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A refused push is reported, and the run stops rather than reporting success."""
    module = load_script("sign_image_digests")
    refused = FakeRun(returncode=1, stderr="unauthorized")

    def run(
        command: list[str], *, capture: bool = True, input: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        if command[0] == "cosign":
            return refused(command, capture=capture, input=input)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(module, "_index_digest", lambda reference: _INDEX)
    monkeypatch.setattr(module, "_raw_index", lambda reference: _index_document())
    monkeypatch.setattr(module, "_run", run)
    _logged_in(monkeypatch, tmp_path)
    monkeypatch.setenv("IMAGE", "ghcr.io/adambarber/crawlutron:0.6.2")

    assert module.main() == 4
    assert "cosign sign failed" in capsys.readouterr().err


def test_a_component_release_signs_nothing_and_succeeds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A component tag publishes no image, which is not a failure of the backfill."""
    module = load_script("sign_image_digests")
    fake = FakeRun()
    monkeypatch.setattr(module, "_run", fake)
    monkeypatch.delenv("IMAGE", raising=False)
    monkeypatch.setenv("TAG", "crawlutron-sdk-v0.6.2")

    assert module.main() == 0
    assert "publishes no image" in capsys.readouterr().out
    assert fake.commands == []


def _two_registry_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Stage the docker config the image step writes after logging in to both registries."""
    _config_document(
        monkeypatch,
        tmp_path,
        {
            "auths": {
                "ghcr.io": {"auth": "stub"},
                "https://index.docker.io/v1/": {"auth": "stub"},
            }
        },
    )


def _two_registry_env(monkeypatch: pytest.MonkeyPatch, version: str = "0.6.2-rc1") -> list[str]:
    """The release-signer env for both registries, with the canonical published refs."""
    published = [
        f"ghcr.io/adambarber/crawlutron:{version}",
        f"docker.io/hub-user/crawlutron:{version}",
    ]
    monkeypatch.delenv("IMAGE", raising=False)
    monkeypatch.delenv("TAG", raising=False)
    monkeypatch.setenv("DOCKERHUB_USERNAME", "hub-user")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "adambarber")
    monkeypatch.setenv("VERSION", version)
    monkeypatch.setenv("PUBLISHED_REFS", json.dumps(published))
    return published


def _signed_targets(fake: FakeRun) -> list[str]:
    """Every reference@digest argument a cosign sign call received, in order."""
    return [command[-1] for command in fake.commands if command[0] == "cosign"]


def _unsigned_refs(published: list[str], signed: list[str]) -> list[str]:
    """Published references absent from the signed set; the gate row sits on this."""
    covered = {entry.rsplit("@", 1)[0] for entry in signed}
    return [ref for ref in published if ref not in covered]


def test_a_two_registry_roster_signs_each_digest_once_per_registry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A two-registry roster produces one signature per digest in each registry."""
    module, fake = _module_with_registry(monkeypatch, tmp_path)
    _two_registry_config(monkeypatch, tmp_path)
    published = _two_registry_env(monkeypatch)

    assert module.main() == 0

    signed = _signed_targets(fake)
    assert _unsigned_refs(published, signed) == []
    for digest in (_INDEX, _AMD64, _ARM64):
        assert [entry for entry in signed if entry.endswith("@" + digest)] == [
            f"{published[0]}@{digest}",
            f"{published[1]}@{digest}",
        ]


def test_the_signer_summary_reports_signed_and_published_counts_separately(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The success line names both counts so a partial set cannot read as complete."""
    module, _ = _module_with_registry(monkeypatch, tmp_path)
    _two_registry_config(monkeypatch, tmp_path)
    _two_registry_env(monkeypatch)

    assert module.main() == 0
    out = capsys.readouterr().out
    assert "signed 2 of 2 published reference(s)" in out
    assert "6 digest(s)" in out


def test_a_one_registry_roster_stays_quiet_about_the_second(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """With only ghcr configured, one reference is signed and docker.io is never mentioned."""
    module, fake = _module_with_registry(monkeypatch, tmp_path)
    published = ["ghcr.io/adambarber/crawlutron:0.6.2-rc1"]
    monkeypatch.delenv("IMAGE", raising=False)
    monkeypatch.delenv("TAG", raising=False)
    monkeypatch.delenv("DOCKERHUB_USERNAME", raising=False)
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "adambarber")
    monkeypatch.setenv("VERSION", "0.6.2-rc1")
    monkeypatch.setenv("PUBLISHED_REFS", json.dumps(published))

    assert module.main() == 0
    captured = capsys.readouterr()
    assert _unsigned_refs(published, _signed_targets(fake)) == []
    assert not host_in_text(captured.out + captured.err, "docker.io")


def test_a_dropped_registry_target_refuses_naming_the_unsigned_ref(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """If the signer cannot reach a published target it refuses; it never signs ghcr only."""
    module, fake = _module_with_registry(monkeypatch, tmp_path)
    _two_registry_config(monkeypatch, tmp_path)
    published = _two_registry_env(monkeypatch)
    monkeypatch.setattr(
        module,
        "registry_targets",
        lambda owner: (("ghcr.io", owner, "GITHUB_ACTOR", "GITHUB_TOKEN"),),
    )

    assert module.main() == 3
    err = capsys.readouterr().err
    assert published[1] in err
    assert fake.commands == []


def test_a_planted_third_registry_target_refuses_naming_the_unpublished_ref(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A published ref with no signer target reds by name before any signature."""
    module, fake = _module_with_registry(monkeypatch, tmp_path)
    _two_registry_config(monkeypatch, tmp_path)
    published = _two_registry_env(monkeypatch)
    planted = "registry.example/team/crawlutron:0.6.2-rc1"
    monkeypatch.setenv("PUBLISHED_REFS", json.dumps([*published, planted]))

    assert module.main() == 3
    assert planted in capsys.readouterr().err
    assert fake.commands == []


def test_the_signed_coverage_gate_names_a_dropped_registry_target() -> None:
    """Mutant: drop the Docker Hub signature and the coverage gate names the unsigned ref."""
    published = [
        "ghcr.io/adambarber/crawlutron:0.6.2-rc1",
        "docker.io/hub-user/crawlutron:0.6.2-rc1",
    ]
    signed = [f"{published[0]}@{_INDEX}"]
    assert _unsigned_refs(published, signed) == [published[1]]
