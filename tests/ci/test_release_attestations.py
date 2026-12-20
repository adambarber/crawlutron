"""The release attestation surface: image SBOM, and the trusted-publish boundary.

Attestation lives at the image boundary; the distribution publish signs its own
PEP 740 attestations through Trusted Publishing, never a repository token.
"""

from __future__ import annotations

import inspect
import json

import yaml

import scripts.pin_verify as pv
from tests._ci_contract import (
    ENV_CREDENTIAL_INPUTS,
    RELEASE_WORKFLOW_PATH,
    WORKFLOW_PATH,
)
from tests._host_assert import host_in_text
from tests._walk_primitives import read_file_text
from tests._workflow_documents import typed_jobs
from tests.chokepoint_paths import REPO_ROOT
from tests.ci._release_doc_claims import (
    exit_code_offenders,
    job_spans_from_text,
    live_job_spans,
    sbom_wording_offenders,
    stale_citation_offenders,
)
from tests.release._script_loader import load_script

SERVICE_ROOT = REPO_ROOT
IMAGE_SCRIPT = SERVICE_ROOT / "scripts" / "release" / "image.py"
SUPPORTED_ACTIONS = ("actions/attest-sbom", "actions/attest")
#: Env-key markers that name a credential a publish job must never bind.
_CREDENTIAL_MARKERS = ("PYPI", "TOKEN", "PASSWORD", "USERNAME")


def _workflow(path=RELEASE_WORKFLOW_PATH) -> dict[str, object]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{path.name} is not a workflow"
    return document


def _jobs(document: dict[str, object] | None = None) -> dict[str, dict[str, object]]:
    document = _workflow() if document is None else document
    jobs = document.get("jobs")
    assert isinstance(jobs, dict), "the workflow declares no jobs"
    return typed_jobs(document)


def _publish_jobs():
    """Each publish job in the release and testpypi workflows, asserted present."""
    for path, name in ((RELEASE_WORKFLOW_PATH, "publish"), (WORKFLOW_PATH, "testpypi")):
        job = _jobs(_workflow(path)).get(name)
        assert job is not None, f"{path.name} job {name} is missing"
        yield path, name, job


def _steps_of(job: dict[str, object]) -> list[dict[str, object]]:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return []  # a reusable `uses:` job declares no steps
    return [step for step in steps if isinstance(step, dict)]


def _permission(block: dict[str, object], scope: str) -> str | None:
    permissions = block.get("permissions")
    if not isinstance(permissions, dict):
        return None
    value = permissions.get(scope)
    return str(value) if value is not None else None


def _oidc_jobs() -> set[str]:
    """Job names granted id-token: write, the credential attestations sign with."""
    return {name for name, job in _jobs().items() if _permission(job, "id-token") == "write"}


def _attestation_step_sites(document: dict[str, object] | None = None) -> dict[str, list[str]]:
    """Every attestation action as (job name, uses ref) pairs, grouped by job."""
    sites: dict[str, list[str]] = {}
    for name, job in _jobs(document).items():
        uses = [
            str(step.get("uses"))
            for step in _steps_of(job)
            if any(marker in str(step.get("uses", "")) for marker in SUPPORTED_ACTIONS)
        ]
        if uses:
            sites[name] = uses
    return sites


def _attestation_scope_offenders(document: dict[str, object]) -> list[str]:
    """Grants that miss or exceed the attestation steps they scope."""
    attesters = set(_attestation_step_sites(document))
    offenders = ["workflow-level"] if _permission(document, "attestations") == "write" else []
    for name, job in _jobs(document).items():
        grant = _permission(job, "attestations")
        if name in attesters and grant != "write":
            offenders.append(f"{name} attests without attestations: write")
        elif name not in attesters and grant == "write":
            offenders.append(f"{name} holds attestations: write without attesting")
    return offenders


class TestPublishBoundaryTrust:
    """Publishing authenticates with Trusted Publishing; no token path remains."""

    def test_publish_steps_authenticate_with_no_password(self) -> None:
        """Both publish steps ride the job's OIDC credential, never a secret."""
        for path, name, job in _publish_jobs():
            steps = [
                step for step in _steps_of(job) if "pypa/gh-action-pypi-publish" in str(step.get("uses", ""))
            ]
            assert steps, f"{path.name} job {name} must run pypi-publish"
            for step in steps:
                with_block = step.get("with")
                assert isinstance(with_block, dict), "pypi-publish must declare its with block"
                assert "password" not in with_block, (
                    f"{path.name} job {name} must not wire a password; trusted publishing only"
                )

    def test_publish_steps_sign_attestations_and_keep_skip_existing(self) -> None:
        """The trusted flow signs PEP 740 attestations; retries stay resume-only."""
        for path, name, job in _publish_jobs():
            for step in _steps_of(job):
                if "pypa/gh-action-pypi-publish" not in str(step.get("uses", "")):
                    continue
                with_block = step.get("with")
                assert isinstance(with_block, dict), "pypi-publish must declare its with block"
                assert with_block.get("attestations") is True, (
                    f"{path.name} job {name} must sign PEP 740 attestations; the trusted flow signs them"
                )
                assert with_block.get("skip-existing") is True, (
                    f"{path.name} job {name} resumes a partial upload instead of repeating it"
                )

    def test_no_token_refusal_step_remains(self) -> None:
        """The empty-token guards outlived the token path; nothing may rebind a PyPI secret."""
        for path, name, job in _publish_jobs():
            for step in _steps_of(job):
                env = step.get("env") or {}
                assert isinstance(env, dict)
                bound = sorted(
                    str(key) for key in env if any(m in str(key).upper() for m in _CREDENTIAL_MARKERS)
                )
                assert not bound, (
                    f"{path.name} job {name} step {step.get('name')!r} binds a credential ({bound}); "
                    "publishing is OIDC-only"
                )
                assert "-z" not in str(step.get("run", "")), (
                    f"{path.name} job {name} still carries an empty-token guard"
                )

    def test_publish_jobs_hold_the_oidc_grant(self) -> None:
        """Trusted publishing needs id-token: write, and only on the upload jobs."""
        for path, name, job in _publish_jobs():
            permissions = job.get("permissions") or {}
            assert isinstance(permissions, dict)
            assert permissions.get("id-token") == "write", (
                f"{path.name} job {name} must grant id-token: write for trusted publishing"
            )

    def test_publish_jobs_download_and_upload_only(self) -> None:
        """A job holding the OIDC grant runs no checkout and no build machinery."""
        for path, name, job in _publish_jobs():
            for step in _steps_of(job):
                uses = str(step.get("uses", ""))
                assert not uses.startswith("actions/checkout@"), (
                    f"{path.name} job {name} holds id-token and must not check out or build"
                )
                run = str(step.get("run", ""))
                assert "uv build" not in run and "twine" not in run, (
                    f"{path.name} job {name} holds id-token and must not execute build code"
                )

    def test_the_oidc_grant_is_scoped_to_uploaders_and_attesters(self) -> None:
        """Build machinery never shares a run with the OIDC credential."""
        for name in ("publish-build", "validate-all", "released"):
            job = _jobs().get(name)
            assert job is not None, f"the {name} job is missing"
            assert _permission(job, "id-token") != "write", (
                f"{name} must stay OIDC-free; a build backend cannot share a run with id-token"
            )

    def test_no_distribution_attestation_step_remains(self) -> None:
        """attest-build-provenance no longer appears anywhere in the release."""
        sites = _attestation_step_sites()

        def attests_distributions(uses: list[str]) -> bool:
            return any("attest-build-provenance" in ref for ref in uses)

        holders = sorted(name for name, uses in sites.items() if attests_distributions(uses))
        assert not holders, f"no job may attest distributions from a token-only publish, found {holders}"

    def test_publish_job_holds_the_attestations_write_scope(self) -> None:
        """attestations: write is granted only where an attestation step signs."""
        checked: set[tuple[str, str]] = set()
        for path in (RELEASE_WORKFLOW_PATH, WORKFLOW_PATH):
            document = _workflow(path)
            offenders = _attestation_scope_offenders(document)
            assert not offenders, f"{path.name}: {offenders}"
            checked |= {(path.name, name) for name in _jobs(document)}
        assert ("ci.yml", "testpypi") in checked, "the TestPyPI publish job must be covered"

    def test_a_workflow_level_attestations_grant_is_an_offender(self) -> None:
        """GitHub merges document permissions into every job: the job walk alone misses it."""
        document = _workflow(RELEASE_WORKFLOW_PATH)
        granted = {**document, "permissions": {"contents": "read", "attestations": "write"}}
        assert _attestation_scope_offenders(granted) == ["workflow-level"]

    def test_each_job_level_attestation_mismatch_is_an_offender(self) -> None:
        """Both directions bite: an attester without the grant, and a grant without a step."""
        jobs = _jobs()
        attest = {**jobs["attest-image"], "permissions": {"contents": "read"}}
        assert _attestation_scope_offenders({**_workflow(), "jobs": {**jobs, "attest-image": attest}}) == [
            "attest-image attests without attestations: write"
        ]
        publish = {**jobs["publish"], "permissions": {"id-token": "write", "attestations": "write"}}
        assert _attestation_scope_offenders({**_workflow(), "jobs": {**jobs, "publish": publish}}) == [
            "publish holds attestations: write without attesting"
        ]

    def test_the_env_credential_inputs_are_the_marker_family(self) -> None:
        """One family, two detectors: a marker dropped from either leaves the other blind."""
        named = {key.removeprefix("INPUT_") for key in ENV_CREDENTIAL_INPUTS}
        assert named, "the credential input set is empty: the env scan would be vacuous"
        marked = {
            marker for marker in _CREDENTIAL_MARKERS if any(marker in key for key in ENV_CREDENTIAL_INPUTS)
        }
        assert marked == named, f"the marker scan and the input set disagree: {sorted(marked ^ named)}"

    def test_the_oidc_boundary_is_the_image_and_upload_boundary(self) -> None:
        """Every artifact boundary signs: the image SBOM, the dist bundle, the dist upload."""
        holders = set(_attestation_step_sites())
        assert holders == {"attest-image", "release-artifacts"}, (
            f"only the SBOM matrix and the distribution bundle attest in the release, found {sorted(holders)}"
        )
        assert _oidc_jobs() == {"attest-image", "ci", "image", "publish", "release-artifacts"}, (
            f"only the called-coverage, image, attest-image, publish, and bundle jobs may hold id-token, "
            f"found {sorted(_oidc_jobs())}"
        )


class TestImageSbomSurface:
    """The rehearsable image job generates the SBOM pre-push and attests it."""

    def test_image_script_generates_sbom_before_push(self) -> None:
        """syft runs in the image job's script before the registry sees the image."""
        assert "syft" in IMAGE_SCRIPT.read_text(encoding="utf-8"), (
            "the image script must generate a syft SBOM"
        )
        # The sequencing lives in main() now that the smoke family is its own module.
        main_source = inspect.getsource(load_script("image").main)
        smoke = main_source.index("_smoke_image(")
        sbom = main_source.index("_generate_sbom(")
        publish = main_source.index("_publish(")
        assert smoke < sbom < publish, "the SBOM must be generated between smoke and push"

    def test_image_script_exports_sbom_for_the_workflow(self) -> None:
        """The SBOM lands on disk where the attest-sbom step reads it."""
        script = IMAGE_SCRIPT.read_text(encoding="utf-8")
        assert "GITHUB_OUTPUT" in script, "the SBOM path must reach the workflow"
        assert "sbom" in script.lower(), "the export must name the SBOM artifact"

    def test_attest_sbom_publishes_after_smoke_and_push(self) -> None:
        """attest-sbom is a push-to-registry step, sequenced by job needs."""
        sites = _attestation_step_sites()
        holders = {name for name, uses in sites.items() if any("attest-sbom" in u for u in uses)}
        assert holders == {"attest-image"}, (
            f"attest-sbom must run only in the derived registry matrix, found {sorted(holders)}"
        )
        image = _jobs()["image"]
        needs = image.get("needs")
        assert isinstance(needs, list) and "publish" in {str(item) for item in needs}, (
            "the image job already runs after publish; keep that ordering"
        )
        attest = _jobs()["attest-image"]
        attest_needs = attest.get("needs")
        assert isinstance(attest_needs, list) and "image" in {str(item) for item in attest_needs}, (
            "the attestation matrix consumes the image job's published subjects"
        )
        steps = [step for step in _steps_of(attest) if "attest-sbom" in str(step.get("uses", ""))]
        assert len(steps) == 1, "one SBOM attestation step per derived registry matrix entry"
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

    def test_image_sbom_attestation_iterates_every_published_registry(self) -> None:
        """The attest job's matrix is derived from the image output, never a ghcr literal."""
        attest = _jobs().get("attest-image")
        assert attest is not None, "the image SBOM attestation must run in its own matrix job"
        strategy = attest.get("strategy")
        assert isinstance(strategy, dict), "the attest job must declare a matrix strategy"
        matrix = strategy.get("matrix")
        assert isinstance(matrix, dict), "the attest matrix must be derived from the image output"
        rendered = " ".join(str(value) for value in matrix.values())
        assert "fromJSON(needs.image.outputs.subjects)" in rendered
        steps = [step for step in _steps_of(attest) if "attest-sbom" in str(step.get("uses", ""))]
        assert len(steps) == 1, "one SBOM attestation step per derived registry subject"
        with_block = steps[0].get("with")
        assert isinstance(with_block, dict), "attest-sbom must declare its inputs"
        assert with_block.get("subject-name") == "${{ matrix.subject.name }}"
        assert with_block.get("subject-digest") == "${{ matrix.subject.digest }}"
        assert not host_in_text(json.dumps(with_block), "ghcr.io")

    def test_release_signer_derives_every_published_reference(self) -> None:
        """The signer receives the published refs from the image step, never a typed IMAGE."""
        image = _jobs()["image"]
        sign = next(step for step in _steps_of(image) if "sign_image_digests" in str(step.get("run", "")))
        env = sign.get("env")
        assert isinstance(env, dict), "the signer step must declare its env contract"
        assert "IMAGE" not in env, "a hand-typed registry reference bypasses published_refs"
        assert env.get("PUBLISHED_REFS") == "${{ steps.image.outputs.refs }}"
        assert env.get("VERSION") == "${{ needs.released.outputs.root_version }}"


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


REHEARSAL_SPEC = REPO_ROOT / "docs" / "REHEARSAL-SPEC.md"


class TestAttestationClaimsMatchTheWorkflow:
    """The docs name the attestation that actually runs, never the removed provenance one."""

    def test_release_workflow_comment_matches_attest_sbom_only(self) -> None:
        """Kills mutant: restoring the false Provenance attestation comment or dropping attest-sbom."""
        text = read_file_text(RELEASE_WORKFLOW_PATH)
        assert "Provenance attestation" not in text
        assert "SBOM attestation signs each published image with OIDC." in text
        assert "actions/attest-sbom" in text

    def test_rehearsal_spec_names_attest_sbom_and_never_build_provenance(self) -> None:
        """Kills mutant: restoring actions/attest-build-provenance or stale prose."""
        spec = read_file_text(REHEARSAL_SPEC)
        assert "attest-build-provenance" not in spec
        assert "attest-sbom" in spec
        assert "attest-image" in spec


def test_every_rehearsal_spec_workflow_range_matches_a_derived_job_span() -> None:
    """Kills mutant: a stale job line range surviving in the rehearsal spec."""
    spans = live_job_spans()
    assert spans["release.yml"]["image"] == (253, 313)
    assert spans["release.yml"]["publish-build"] == (118, 155)
    assert spans["release.yml"]["release-artifacts"] == (388, 433)
    assert spans["release.yml"]["install-graph"] == (221, 251)
    assert spans["released.yml"]["released"] == (29, 50)
    assert stale_citation_offenders(read_file_text(REHEARSAL_SPEC), spans) == []


def test_the_range_gate_bites_a_stale_citation_and_a_shifted_workflow() -> None:
    """Kills mutant: comparing against hand-typed ranges instead of derived job spans."""
    synthetic = "jobs:\n  first:\n    runs-on: x\n\n  second:\n    runs-on: y\n"
    spans = job_spans_from_text(synthetic)
    assert spans == {"first": (2, 3), "second": (5, 6)}
    adjacent = "jobs:\n  first:\n    runs-on: x\n  second:\n    runs-on: y\n"
    assert job_spans_from_text(adjacent) == {"first": (2, 3), "second": (4, 5)}
    spec = read_file_text(REHEARSAL_SPEC)
    planted = spec.replace("release.yml:118-155", "release.yml:101-163", 1)
    assert planted != spec
    offenders = stale_citation_offenders(planted, live_job_spans())
    assert any("release.yml:101-163 is not a live job span" in item for item in offenders)
    planted_single = spec.replace("release.yml:256", "release.yml:9999", 1)
    assert planted_single != spec
    assert any(
        "release.yml:9999 is outside every job" in item
        for item in stale_citation_offenders(
            planted_single,
            {"release.yml": spans, "released.yml": spans},
        )
    )


def test_first_platform_sbom_wording_is_derived_from_image_and_workflow() -> None:
    """Kills mutant: naming the wrong SBOM file or a hand-typed image-sbom artifact."""
    image = load_script("image")
    filename = image._sbom_path(image.PLATFORMS[0]).name
    assert filename == "crawlutron-sbom-amd64.cdx.json"
    workflow = yaml.safe_load(read_file_text(RELEASE_WORKFLOW_PATH))
    image_job = workflow["jobs"]["image"]
    assert image_job["outputs"]["sbom-path"] == "${{ steps.image.outputs.sbom-path }}"
    uploads = [
        step
        for step in image_job["steps"]
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
        and "image.outputs.sbom-path" in str(step.get("with", {}).get("path", ""))
    ]
    assert len(uploads) == 1
    artifact = uploads[0]["with"]["name"]
    assert artifact == "image-sbom"
    spec = read_file_text(REHEARSAL_SPEC)
    assert sbom_wording_offenders(spec, filename, artifact) == []
    planted = spec.replace(filename, "crawlutron-sbom.cdx.json", 1)
    assert planted != spec
    assert any(
        f"omits derived filename {filename}" in item
        for item in sbom_wording_offenders(planted, filename, artifact)
    )
    no_artifact = spec.replace("`image-sbom` artifact", "wrong artifact", 1)
    assert any(
        f"omits derived artifact {artifact}" in item
        for item in sbom_wording_offenders(no_artifact, filename, artifact)
    )
    no_platform = spec.replace("`PLATFORMS[0]`, ", "", 1)
    assert any(
        "omits PLATFORMS[0]" in item for item in sbom_wording_offenders(no_platform, filename, artifact)
    )
    assert sbom_wording_offenders("no sentence here", filename, artifact)


def test_exit_code_map_rows_match_derived_script_codes_and_exact_sentences() -> None:
    """Kills mutant: a stale image push-only scope or missing documented exit code."""
    spec = read_file_text(REHEARSAL_SPEC)
    assert exit_code_offenders(spec) == []
    stale_image = spec.replace(
        _image_exit_line(),
        "Exit codes: 0 success (smoke passed, pushed); 2 env/version error; "
        "3 build or smoke failure; 4 push failure.",
        1,
    )
    assert stale_image != spec
    assert any("exit-code sentence drifted" in item for item in exit_code_offenders(stale_image))
    dropped = spec.replace("4 upload failure.", "upload failure.", 1)
    assert dropped != spec
    assert any("documented exit codes" in item for item in exit_code_offenders(dropped))
    assert exit_code_offenders("no sections", ((("Name: missing"), ("x",), "expected"),))
    assert exit_code_offenders("Name: x\nno exit line", ((("Name: x"), ("x",), "expected"),))


def _image_exit_line() -> str:
    for line in read_file_text(REHEARSAL_SPEC).splitlines():
        if line.startswith("Exit codes: 0 success (smoke passed"):
            return line
    raise AssertionError("the image exit-code sentence is missing")
