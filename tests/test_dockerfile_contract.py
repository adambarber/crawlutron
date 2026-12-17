"""The Dockerfile's build contract: the venv is the image's only source tree,
and the build fetches the browser over the wire."""

from __future__ import annotations

import pathlib
import tomllib

import pytest
import yaml

from tests._ci_contract import service_dockerfile
from tests._image_contract import (
    DOCKERFILE_PATH,
    SERVICE_ROOT,
    dockerfile_stages,
    dockerignore,
    image_build_steps,
    read_tracked,
    run_workflow_step,
    stage_by_alias,
    workflow_document,
)
from tests._walk_primitives import workspace_package_dirs
from tests.release._script_loader import load_script
from tests.workflows._model import workflow as modelled_workflow


def _strings(value: object) -> list[str]:
    """Every string nested anywhere in a workflow value, keys included."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [part for key, inner in value.items() for part in [str(key), *_strings(inner)]]
    if isinstance(value, (list, tuple)):
        return [part for inner in value for part in _strings(inner)]
    return []


def _job_steps(jobs: dict[str, object]) -> list[tuple[str, dict[str, object]]]:
    """Every (job name, step) pair in a workflow document."""
    pairs: list[tuple[str, dict[str, object]]] = []
    for name, job in jobs.items():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps", []):
            if isinstance(step, dict):
                pairs.append((name, step))
    return pairs


def _write_workspace_root(base: pathlib.Path) -> None:
    """The workspace root manifest: the member glob plus the root's own project table."""
    (base / "pyproject.toml").write_text(
        '[tool.uv.workspace]\nmembers = ["apps/*"]\n\n[project]\nname = "root"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )


def _write_member(base: pathlib.Path, name: str, *, scripts: str) -> None:
    """One workspace member with an optional console-script declaration and an image."""
    member = base / "apps" / name
    (member / "src").mkdir(parents=True)
    (member / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling"]\nbuild-backend = "hatchling.build"\n\n'
        f'[project]\nname = "{name}"\nversion = "1.0.0"\n' + scripts,
        encoding="utf-8",
    )
    (member / "src" / "__init__.py").write_text("", encoding="utf-8")
    (member / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")


def test_a_second_app_dockerfile_does_not_displace_the_service_image(tmp_path: pathlib.Path) -> None:
    """The image is chosen by the manifest that declares the service script, not by count.

    Selecting ``len(app Dockerfiles) == 1`` would hard-red the whole battery the day another
    app ships its own image, and would silently follow a copy that stopped being the service.
    """
    _write_workspace_root(tmp_path)
    _write_member(tmp_path, "service", scripts='[project.scripts]\ncrawlutron-service = "app:main"\n')
    _write_member(tmp_path, "cli", scripts='[project.scripts]\ncrawl = "cli:main"\n')
    assert service_dockerfile(tmp_path).as_posix() == "apps/service/Dockerfile"


def test_two_members_declaring_the_service_script_are_refused(tmp_path: pathlib.Path) -> None:
    """Two claimants to the service script is refused, naming both: no silent first-match."""
    _write_workspace_root(tmp_path)
    for name in ("service", "impostor"):
        _write_member(tmp_path, name, scripts='[project.scripts]\ncrawlutron-service = "app:main"\n')
    with pytest.raises(AssertionError, match="impostor"):
        service_dockerfile(tmp_path)


def test_the_release_builder_and_the_suite_select_the_same_image() -> None:
    """The release script and this suite derive the image separately; one row pins them equal.

    Two hand-kept copies of one criterion drift the day either side is edited alone, and a
    release that builds a different file than the contract gates is the silent failure.
    """
    image = load_script("image")
    assert image._dockerfile_path() == service_dockerfile().as_posix()


def _stage(alias: str) -> str:
    """One stage's text, found by the alias it declares."""
    return stage_by_alias(alias)


def _dockerignore() -> str:
    """The build context's allowlist, which lives at the context root."""
    return dockerignore()


def _syncing_stages(stages: list[str]) -> list[str]:
    """Every stage that runs `uv sync --locked`, or a refusal when none does."""
    syncing = [stage for stage in stages if "uv sync --locked" in stage]
    assert syncing, "no stage runs uv sync --locked; the gate would pass vacuously"
    return syncing


def _copy_sources(stage: str) -> set[str]:
    """The context paths one stage copies, read from each COPY's source arguments."""
    sources: set[str] = set()
    for line in stage.splitlines():
        if not line.startswith("COPY "):
            continue
        words = [word for word in line.split() if not word.startswith("--")]
        sources |= {word.rstrip("/") for word in words[1:-1]}
    return sources


def _member_trees() -> set[str]:
    """The top-level trees holding declared workspace members, derived from the glob."""
    return {member.split("/", 1)[0] for member in workspace_package_dirs() if "/" in member}


def _uncopied_members(text: str) -> list[str]:
    """Declared members a syncing stage copies no path for, as ``stage:member``."""
    found: list[str] = []
    for stage in _syncing_stages(text.split("\nFROM ")):
        copied = _copy_sources(stage)
        for member in sorted(workspace_package_dirs()):
            if "/" in member and not any(
                member == source or member.startswith(f"{source}/") for source in copied
            ):
                found.append(f"{_alias_of(stage) or 'pre-FROM'}:{member}")
    return found


def _per_member_copies(text: str, kept: set[str]) -> str:
    """The text with the wholesale packages/ copy replaced by one copy per named member."""
    lines = "\n".join(f"COPY {member}/ ./{member}/" for member in sorted(kept))
    materialised = text.replace("COPY packages/ ./packages/\n", f"{lines}\n", 1)
    assert materialised != text, "the Dockerfile no longer copies packages/ wholesale"
    return materialised


def _alias_of(stage: str) -> str | None:
    """The AS name of a stage chunk, or None for the pre-FROM header."""
    lines = stage.splitlines()
    if not lines or " AS " not in lines[0]:
        return None
    return lines[0].rsplit(" AS ", 1)[1].strip()


def _default_stage() -> str:
    """The last stage, which the bare build produces when no --target is given."""
    return dockerfile_stages()[-1]


def _effective_text(alias: str, stages: dict[str, str]) -> str:
    """A stage plus every earlier stage it derives from, following FROM bases."""
    parts: list[str] = []
    seen: set[str] = set()
    pending = [alias]
    while pending:
        current = pending.pop()
        if current in seen or current not in stages:
            continue
        seen.add(current)
        stage = stages[current]
        parts.append(stage)
        head = stage.splitlines()[0].split(" AS ")[0].strip()
        if head and not head.startswith("${"):
            pending.append(head)
    return "\n".join(parts)


def test_base_image_is_digest_pinned_3_12() -> None:
    """The 3.12 base must be pinned by tag AND digest, so a rebuild is
    byte-for-byte reproducible and the major version is explicit (#625).
    """
    text = read_tracked(DOCKERFILE_PATH)
    arg = [line for line in text.splitlines() if line.startswith("ARG CRAWLUTRON_BASE_IMAGE=")]
    assert len(arg) == 1, "exactly one CRAWLUTRON_BASE_IMAGE ARG must pin the base"
    value = arg[0].split("=", 1)[1]
    assert "python:3.12" in value, f"base must be a 3.12 tag: {value!r}"
    assert "@sha256:" in value, f"base must be digest-pinned: {value!r}"


def test_the_runtime_stage_takes_its_source_from_the_venv() -> None:
    """#1171: a hand-kept COPY list is how safe_url and crawlutron_extract went
    missing from the image. The builder installs every member as a wheel, so the
    runtime stage owns no source tree at all.
    """
    assert "--no-editable" in _stage("builder"), "the builder must install members as wheels"
    copied = [
        line for line in _stage("runtime").splitlines() if line.startswith("COPY") and "packages" in line
    ]
    assert not copied, f"the runtime stage copies source trees the venv already carries: {copied}"
    assert "PYTHONPATH=/app" not in _stage("runtime"), (
        "the runtime stage must import from the venv, not from a source tree at /app"
    )


def test_every_stage_that_syncs_the_workspace_first_copies_the_members() -> None:
    """`uv sync --locked` resolves every declared member, so each must reach each stage."""
    text = read_tracked(DOCKERFILE_PATH)
    missing = _uncopied_members(text)
    assert not missing, f"a stage runs `uv sync --locked` and copies no path for these members: {missing}"
    ignore = _dockerignore()
    for tree in sorted(_member_trees()):
        assert f"!{tree}/" in ignore and f"!{tree}/**" in ignore, (
            f".dockerignore does not re-admit {tree}/ for the syncing stages"
        )


def test_a_syncing_stage_that_leaves_a_member_uncopied_is_named() -> None:
    """Kills the partial-COPY mutant: the uncopied member is named, not the tree."""
    text = read_tracked(DOCKERFILE_PATH)
    members = [member for member in sorted(workspace_package_dirs()) if member.startswith("packages/")]
    assert members, "the workspace declares no member under packages/ to leave out"
    dropped = members[0]
    planted = _per_member_copies(text, set(members) - {dropped})
    missing = _uncopied_members(planted)
    assert missing == [f"builder:{dropped}"], missing


def test_builder_installs_root_so_the_image_reports_the_release_version() -> None:
    """Without the root dist, crawlutron.__version__ reads the core member's version."""
    text = read_tracked(DOCKERFILE_PATH)
    assert "COPY pyproject.toml uv.lock README.md LICENSE ./" in text
    assert "uv sync --locked --no-editable --no-dev --python /usr/local/bin/python" in text
    ignore = _dockerignore()
    assert "!README.md" in ignore and "!LICENSE" in ignore


def test_the_builder_sync_installs_no_dev_group_or_extra() -> None:
    """The runtime venv is copied wholesale, so anything dev-only in it ships."""
    syncs = [line for line in _stage("builder").splitlines() if "uv sync" in line]
    assert syncs, "the builder runs no uv sync; the gate would pass vacuously"
    for line in syncs:
        assert "--no-dev" in line, f"the builder sync would install the dev group: {line}"
        assert "--extra dev" not in line, f"the builder sync would install the dev extra: {line}"


def test_dev_tools_are_an_extra_never_a_default_group() -> None:
    """uv sync installs [dependency-groups] by default, so a dev group reaches the image."""
    manifest = tomllib.loads(read_tracked(SERVICE_ROOT / "pyproject.toml"))
    assert "dependency-groups" not in manifest, "a dependency group is installed by a plain uv sync"
    dev = manifest["project"]["optional-dependencies"]["dev"]
    assert any(str(entry).startswith("pytest-split") for entry in dev), (
        "pytest-split belongs in the dev extra"
    )


def _cmd_of(stage: str) -> str:
    """The stage's final CMD line, found by its directive."""
    lines = [line for line in stage.splitlines() if line.startswith("CMD ")]
    assert lines, f"the stage declares no CMD: {stage.splitlines()[0]!r}"
    return lines[-1]


def _service_manifest() -> dict[str, object]:
    """The service app's manifest, read beside the Dockerfile it owns."""
    text = read_tracked(DOCKERFILE_PATH.parent / "pyproject.toml")
    return tomllib.loads(text)


def _console_script() -> str:
    """The service app's declared console-script name, from its own manifest."""
    project = _service_manifest()["project"]
    assert isinstance(project, dict), "the service app manifest declares no project table"
    scripts = project.get("scripts")
    assert isinstance(scripts, dict) and list(scripts) == ["crawlutron-service"], scripts
    return next(iter(scripts))


def test_the_container_runs_the_service_apps_entrypoint() -> None:
    """The image's command is the app's console script: how the service runs is
    declared once, in the app, and the image only names it.
    """
    script = _console_script()
    for alias in ("runtime", "development"):
        cmd = _cmd_of(_stage(alias))
        assert cmd == f'CMD ["{script}"]' or cmd.startswith(f'CMD ["{script}",'), (
            f"the {alias} stage must run the service app's {script} entrypoint, got {cmd}"
        )
        assert "uvicorn" not in cmd, f"the {alias} stage spells the server argv itself: {cmd}"
        assert "${CRAWLUTRON_" not in cmd, (
            f"the {alias} stage shell-expands its knobs; the app resolves them: {cmd}"
        )


def test_no_image_build_receives_a_credential() -> None:
    """Neither camoufox nor fpgen needs a token; unreadable mounts broke builds."""
    text = read_tracked(DOCKERFILE_PATH)
    assert "--mount=type=secret" not in text
    assert "GITHUB_TOKEN" not in text
    assert "python -m fpgen fetch" not in text
    assert "python -m camoufox fetch" not in text
    assert "python -m camoufox_offline_fetch" in text
    assert "ensure_fpgen_model()" in text
    assert "!scripts/camoufox_offline_fetch.py" in _dockerignore()


def _relative_dockerfile() -> str:
    """The Dockerfile path as a build caller names it: repository-root relative."""
    return DOCKERFILE_PATH.relative_to(SERVICE_ROOT).as_posix()


def test_image_builds_supply_no_secret() -> None:
    """A build-time token is unreadable under BuildKit and unnecessary here."""
    builds = image_build_steps("packaging.yml")
    assert builds, "packaging.yml has no image build step"
    for step in builds:
        with_ = step.get("with")
        assert isinstance(with_, dict)
        assert "secrets." not in " ".join(_strings(with_)), "packaging.yml passes a secret into a build"
        assert with_.get("file") == _relative_dockerfile(), (
            f"packaging.yml must build the app-owned Dockerfile, got {with_.get('file')!r}"
        )
        assert with_.get("context") == ".", "packaging.yml must keep the repository-root build context"


@pytest.mark.parametrize(
    ("event", "ref", "expected"),
    [
        ("push", "refs/heads/main", "type=gha,mode=max"),
        ("push", "refs/tags/v1.0.0", ""),
        ("pull_request", "refs/pull/7/merge", ""),
        ("workflow_dispatch", "refs/heads/main", ""),
    ],
)
def test_only_main_pushes_export_the_image_cache(event: str, ref: str, expected: str, tmp_path) -> None:
    """A tag push reads as `push` too, so the ref must be part of the condition."""
    outputs = run_workflow_step(
        "packaging.yml",
        "Select the cache export",
        values={"github.event_name": event, "github.ref": ref},
        cwd=tmp_path,
    )
    assert outputs == {"to": expected}


def test_the_release_workflow_builds_through_the_script() -> None:
    """The release workflow builds via scripts.release.image, which resolves the
    app-owned Dockerfile itself; a secret passed into the build would break here."""
    jobs = workflow_document("release.yml").get("jobs")
    assert isinstance(jobs, dict)
    image_steps = [
        step
        for job in jobs.values()
        if isinstance(job, dict) and job.get("name") == "Publish the container image"
        for step in job.get("steps", [])
        if isinstance(step, dict) and "scripts.release.image" in str(step.get("run", ""))
    ]
    assert image_steps, "release.yml must call scripts.release.image"
    for step in image_steps:
        assert "secrets." not in " ".join(_strings(step.get("with", {}))), (
            "release.yml passes a secret into a build"
        )


def test_the_release_image_step_carries_the_docker_hub_credentials() -> None:
    """The release image step carries the Docker Hub credentials and never runs on a pull request."""
    jobs = workflow_document("release.yml").get("jobs")
    assert isinstance(jobs, dict)
    image_steps = [
        step
        for job in jobs.values()
        if isinstance(job, dict) and job.get("name") == "Publish the container image"
        for step in job.get("steps", [])
        if isinstance(step, dict) and "scripts.release.image" in str(step.get("run", ""))
    ]
    assert image_steps, "release.yml must call scripts.release.image"
    for step in image_steps:
        env = step.get("env")
        assert isinstance(env, dict)
        assert env.get("DOCKERHUB_USERNAME") == "${{ secrets.DOCKERHUB_USERNAME }}"
        assert env.get("DOCKERHUB_TOKEN") == "${{ secrets.DOCKERHUB_TOKEN }}"
        assert step.get("if") == "github.event_name != 'pull_request'"


def test_packaging_authenticates_only_to_pull_and_never_pushes() -> None:
    """packaging.yml logs in once, before setup-buildx, guarded against fork and Dependabot runs."""
    jobs = workflow_document("packaging.yml").get("jobs")
    assert isinstance(jobs, dict)
    steps = _job_steps(jobs)
    logins = [(name, step) for name, step in steps if "docker/login-action" in str(step.get("uses", ""))]
    assert len(logins) == 1, f"packaging.yml must log in exactly once across every job, found {len(logins)}"
    assert logins[0][0] == "packaging-image", "the only Docker Hub login belongs to the image job"
    holders = [(name, step) for name, step in steps if "DOCKERHUB_" in " ".join(_strings(step))]
    assert [step for _, step in holders] == [logins[0][1]], (
        "no step but the login may name Docker Hub secrets"
    )
    image_steps = [step for step in jobs["packaging-image"].get("steps", []) if isinstance(step, dict)]
    login = image_steps.index(logins[0][1])
    buildx = [
        index
        for index, step in enumerate(image_steps)
        if "docker/setup-buildx-action" in str(step.get("uses", ""))
    ]
    builds = [
        index
        for index, step in enumerate(image_steps)
        if "docker/build-push-action" in str(step.get("uses", ""))
    ]
    assert buildx and builds, "packaging.yml must set up buildx and build the image"
    assert login < buildx[0], "the Docker Hub login must precede setup-buildx, which pulls buildkit"
    assert login < builds[0], "the Docker Hub login must precede the image build"
    with_ = logins[0][1].get("with")
    assert isinstance(with_, dict)
    assert with_.get("username") == "${{ secrets.DOCKERHUB_USERNAME }}"
    assert with_.get("password") == "${{ secrets.DOCKERHUB_TOKEN }}"
    guard = str(logins[0][1].get("if", ""))
    assert "github.event_name != 'pull_request'" in guard, "the login must skip fork pull requests"
    assert "github.event.pull_request.head.repo.full_name == github.repository" in guard
    assert "dependabot[bot]" in guard, "Dependabot runs carry no secrets, so they must skip the login"
    for step in image_build_steps("packaging.yml"):
        with_ = step.get("with")
        assert isinstance(with_, dict)
        assert with_.get("push") is False, "packaging.yml must never push"
        assert "secrets." not in " ".join(_strings(with_)), (
            "packaging.yml must not pass a secret into a build"
        )


@pytest.mark.parametrize(
    ("workflow", "job"),
    [("ci.yml", "packaging"), ("release.yml", "ci"), ("release-please.yml", "ci")],
)
def test_every_reusable_call_that_reaches_packaging_forwards_secrets(workflow: str, job: str) -> None:
    """A reusable call drops secrets unless it passes them, so the login would fail on empty inputs."""
    jobs = workflow_document(workflow).get("jobs")
    assert isinstance(jobs, dict)
    call = jobs.get(job)
    assert isinstance(call, dict), f"{workflow} has no {job} job"
    passed = call.get("secrets")
    assert isinstance(passed, dict), f"{workflow}'s {job} call must forward secrets"
    for name in ("DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"):
        expected = "${{ secrets." + name + " }}"
        assert passed.get(name) == expected, f"{workflow}'s {job} call must forward {name}"


@pytest.mark.parametrize("callee", ["ci", "packaging"])
def test_every_reusable_workflow_declares_the_docker_hub_secrets(callee: str) -> None:
    """A caller forwarding a secret the callee never declares is a workflow-dispatch error."""
    called = modelled_workflow(callee).on_.get("workflow_call")
    assert isinstance(called, dict), f"{callee}.yml is not a reusable workflow"
    declared = called.get("secrets")
    assert isinstance(declared, dict), f"{callee}.yml's workflow_call must declare the Docker Hub secrets"
    for name in ("DOCKERHUB_USERNAME", "DOCKERHUB_TOKEN"):
        assert name in declared, f"{callee}.yml's workflow_call does not declare {name}"
        spec = declared[name]
        assert isinstance(spec, dict) and spec.get("required") is False, (
            f"{callee}.yml's {name} secret must be declared required: false"
        )


def test_default_build_target_is_the_reload_free_runtime() -> None:
    """The bare build must ship the production image, not hot-reload dev."""
    stages = {alias: stage for stage in dockerfile_stages() if (alias := _alias_of(stage))}
    default = _alias_of(_default_stage())
    assert default is not None
    effective = _effective_text(default, stages)
    assert "--reload" not in effective, f"the default stage {default!r} runs uvicorn with --reload"
    assert "--log-level debug" not in effective


def test_default_stage_is_named_runtime() -> None:
    """The production stage is last so it is the build default."""
    assert _alias_of(_default_stage()) == "runtime"


def test_development_stage_keeps_hot_reload_as_an_opt_in() -> None:
    """The dev workflow survives via --target development."""
    dev_command = _cmd_of(_stage("development"))
    assert "--reload" in dev_command
    assert "--log-level" in dev_command and "debug" in dev_command


def test_compose_builds_the_development_target() -> None:
    """Local development compose opts into the hot-reload target explicitly."""
    document = yaml.safe_load(read_tracked(SERVICE_ROOT / "docker-compose.dev.yml"))
    assert isinstance(document, dict)
    assert document["services"]["crawlutron"]["build"]["target"] == "development"
