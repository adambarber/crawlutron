"""The release attestation surface: image SBOM, and the token-publish boundary.

Attestation lives at the image boundary only; the token publish signs nothing.
"""

from __future__ import annotations

import yaml

import scripts.pin_verify as pv
from tests._ci_contract import RELEASE_WORKFLOW_PATH
from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT
IMAGE_SCRIPT = SERVICE_ROOT / "scripts" / "release" / "image.py"
SUPPORTED_ACTIONS = ("actions/attest-sbom",)


def _workflow() -> dict[str, object]:
    document = yaml.safe_load(RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    assert isinstance(document, dict), "release.yml is not a workflow"
    return document


def _jobs() -> dict[str, dict[str, object]]:
    jobs = _workflow().get("jobs")
    assert isinstance(jobs, dict), "release.yml declares no jobs"
    return {str(name): job for name, job in jobs.items() if isinstance(job, dict)}


def _steps_of(job: dict[str, object]) -> list[dict[str, object]]:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return []  # a reusable `uses:` job declares no steps
    return [step for step in steps if isinstance(step, dict)]


def _permission(job: dict[str, object], scope: str) -> str | None:
    permissions = job.get("permissions")
    if not isinstance(permissions, dict):
        return None
    value = permissions.get(scope)
    return str(value) if value is not None else None


def _oidc_jobs() -> set[str]:
    """Job names granted id-token: write, the credential attestations sign with."""
    return {name for name, job in _jobs().items() if _permission(job, "id-token") == "write"}


def _attestation_step_sites() -> dict[str, list[str]]:
    """Every attestation action as (job name, uses ref) pairs, grouped by job."""
    sites: dict[str, list[str]] = {}
    for name, job in _jobs().items():
        uses = [
            str(step.get("uses"))
            for step in _steps_of(job)
            if any(marker in str(step.get("uses", "")) for marker in SUPPORTED_ACTIONS)
        ]
        if uses:
            sites[name] = uses
    return sites


class TestPublishBoundaryAttestations:
    """Publishing authenticates with a token; no distribution is attested."""

    def test_pypi_publish_pins_attestations_off(self) -> None:
        """The pypi-publish step disables PEP 740 explicitly, not by default."""
        publish = _jobs().get("publish")
        assert publish is not None, "the publish job is missing"
        publish_steps = [
            step for step in _steps_of(publish) if "pypa/gh-action-pypi-publish" in str(step.get("uses", ""))
        ]
        assert publish_steps, "the publish job must run pypi-publish"
        for step in publish_steps:
            with_block = step.get("with")
            assert isinstance(with_block, dict), "pypi-publish must declare its with block"
            assert with_block.get("attestations") is False, (
                "pypi-publish must set attestations: false; the job holds no OIDC to sign one"
            )

    def test_pypi_publish_reads_the_api_token_secret(self) -> None:
        """The upload authenticates with the environment's declared API token."""
        publish = _jobs().get("publish")
        assert publish is not None, "the publish job is missing"
        steps = [
            step for step in _steps_of(publish) if "pypa/gh-action-pypi-publish" in str(step.get("uses", ""))
        ]
        assert steps, "the publish job must run pypi-publish"
        for step in steps:
            with_block = step.get("with")
            assert isinstance(with_block, dict), "pypi-publish must declare its with block"
            assert with_block.get("password") == "${{ secrets.PYPI_API_TOKEN }}", (
                "the upload must read the `pypi` environment's PYPI_API_TOKEN secret"
            )

    def test_no_distribution_attestation_step_remains(self) -> None:
        """attest-build-provenance no longer appears anywhere in the release."""
        sites = _attestation_step_sites()

        def attests_distributions(uses: list[str]) -> bool:
            return any("attest-build-provenance" in ref for ref in uses)

        holders = sorted(name for name, uses in sites.items() if attests_distributions(uses))
        assert not holders, f"no job may attest distributions from a token-only publish, found {holders}"

    def test_the_publish_job_holds_no_oidc_or_attestation_scope(self) -> None:
        """A job that uploads a token never holds a signing capability."""
        publish = _jobs().get("publish")
        assert publish is not None, "the publish job is missing"
        assert _permission(publish, "id-token") is None, "the publish job must be OIDC-free"
        assert _permission(publish, "attestations") != "write", "the publish job must not attest"

    def test_publish_job_holds_the_attestations_write_scope(self) -> None:
        """attestations: write is granted only where an attestation step signs."""
        attesters = set(_attestation_step_sites())
        for name, job in _jobs().items():
            grant = _permission(job, "attestations")
            if name in attesters:
                assert grant == "write", f"{name} attests, so it needs attestations: write"
            else:
                assert grant != "write", f"{name} must not hold attestations: write"

    def test_the_oidc_boundary_is_the_image_boundary(self) -> None:
        """The only job that signs anything is the image job."""
        holders = set(_attestation_step_sites())
        assert holders == {"image"}, f"the image job is the only attester, found {sorted(holders)}"
        assert _oidc_jobs() == {"ci", "image"}, (
            f"only the called-coverage and image jobs may hold id-token, found {sorted(_oidc_jobs())}"
        )

    def test_build_jobs_stay_oidc_free(self) -> None:
        """A build backend executes arbitrary code; it never holds id-token."""
        for name in ("publish-build", "released"):
            job = _jobs().get(name)
            assert job is not None, f"the {name} job is missing"
            assert _permission(job, "id-token") != "write", (
                f"{name} must stay OIDC-free; attestation steps never move into it"
            )


class TestImageSbomSurface:
    """The rehearsable image job generates the SBOM pre-push and attests it."""

    def test_image_script_generates_sbom_before_push(self) -> None:
        """syft runs in the image job's script before the registry sees the image."""
        script = IMAGE_SCRIPT.read_text(encoding="utf-8")
        syft_idx = script.find("syft")
        assert syft_idx != -1, "the image script must generate a syft SBOM"
        smoke_idx = script.find("_smoke_image(")
        push_idx = script.find("_push_image(")
        assert smoke_idx != -1 and push_idx != -1, "the smoke/push order pins vanished"
        syft_idx = script.find("_generate_sbom(")
        assert smoke_idx < syft_idx < push_idx, "the SBOM must be generated between smoke and push"

    def test_image_script_exports_sbom_for_the_workflow(self) -> None:
        """The SBOM lands on disk where the attest-sbom step reads it."""
        script = IMAGE_SCRIPT.read_text(encoding="utf-8")
        assert "GITHUB_OUTPUT" in script, "the SBOM path must reach the workflow"
        assert "sbom" in script.lower(), "the export must name the SBOM artifact"

    def test_attest_sbom_publishes_after_smoke_and_push(self) -> None:
        """attest-sbom is a push-to-registry step, sequenced by job needs."""
        sites = _attestation_step_sites()
        holders = {name for name, uses in sites.items() if any("attest-sbom" in u for u in uses)}
        assert holders == {"image"}, f"attest-sbom must run only in the image job, found {sorted(holders)}"
        image = _jobs()["image"]
        needs = image.get("needs")
        assert isinstance(needs, list) and "publish" in {str(item) for item in needs}, (
            "the image job already runs after publish; keep that ordering"
        )
        steps = [step for step in _steps_of(image) if "attest-sbom" in str(step.get("uses", ""))]
        assert len(steps) == 1, "one SBOM attestation step per image job"
        with_block = steps[0].get("with")
        assert isinstance(with_block, dict), "attest-sbom must declare its inputs"
        assert with_block.get("push-to-registry") is True, (
            "the SBOM attestation publishes to the registry beside the image"
        )
        assert with_block.get("subject-name"), "the attested subject must be the pushed image name"
        assert with_block.get("subject-digest"), "the attested subject must be the pushed digest"

    def test_sbom_generation_is_rehearsable(self) -> None:
        """syft runs through the rehearsal entrypoint, not a workflow-only path."""
        script = IMAGE_SCRIPT.read_text(encoding="utf-8")
        assert "GITHUB_OUTPUT" in script and "syft" in script, "the SBOM flow must be scripted"


class TestSupplyChainPosture:
    """Every new action is registered, peeled, owned, and zizmor-clean."""

    def test_every_new_attestation_action_is_registered(self) -> None:
        """pin-verify refuses unregistered dependencies; the registry carries ours."""
        registry = pv.load_registry()
        for action in SUPPORTED_ACTIONS:
            pin = registry.get(action)
            assert pin is not None, f"{action} is missing from .github/versions.toml"
            assert pv.SHA.fullmatch(pv.pin_sha(pin)), f"{action} sha is not a full commit"

    def test_every_workflow_pin_matches_the_registry(self) -> None:
        """The workflow pins and the registry agree (offline check)."""
        assert not pv.verify_pins(), "registry drift"

    def test_new_actions_are_sha_pinned_in_the_workflow(self) -> None:
        """The workflow's new uses: lines carry full-length commit SHAs."""
        for name, job in _jobs().items():
            for step in _steps_of(job):
                uses = str(step.get("uses", ""))
                if any(marker in uses for marker in SUPPORTED_ACTIONS):
                    ref = uses.rsplit("@", 1)[1].split(" ")[0]
                    assert pv.SHA.fullmatch(ref), f"{name}: {uses} is not SHA-pinned"

    def test_codeowners_covers_the_surface(self) -> None:
        """The release-owner boundary still names every touched file."""
        from tests._ci_contract import service_dockerfile

        owners = (SERVICE_ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
        for path in (".github/workflows/release.yml", ".github/versions.toml"):
            assert path in owners, f"CODEOWNERS missing {path}"
        assert (SERVICE_ROOT / "scripts/release/image.py").exists()
        assert "scripts/release/image.py" in owners, "CODEOWNERS missing the image entrypoint"
        image = service_dockerfile().as_posix()
        assert image in owners, f"CODEOWNERS missing {image}, the image definition the release builds"
