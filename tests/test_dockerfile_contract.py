"""The Dockerfile's build contract: the venv is the image's only source tree,
and the build fetches the browser over the wire."""

from __future__ import annotations

import pathlib
import tomllib

import yaml

from tests._walk_primitives import discovered_files, workspace_package_dirs
from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT


def _dockerfile_path() -> pathlib.Path:
    """The image definition, owned by the app whose wheel it deploys."""
    owners = [
        directory
        for path, directory in workspace_package_dirs().items()
        if path.startswith("apps/") and discovered_files(directory, "Dockerfile")
    ]
    assert len(owners) == 1, f"expected exactly one app-owned Dockerfile, found {owners}"
    return owners[0] / "Dockerfile"


DOCKERFILE_PATH = _dockerfile_path()


def _read(path: pathlib.Path) -> str:
    """One tracked file's text, through the suite's file door."""
    texts = discovered_files(path.parent, path.name, include_content=True)
    assert path in texts, f"{path} is not a tracked file"
    return texts[path]


def _stages() -> list[str]:
    return _read(DOCKERFILE_PATH).split("\nFROM ")


def _stage(alias: str) -> str:
    """One stage's text, found by the alias it declares."""
    for stage in _stages():
        if stage.splitlines() and stage.splitlines()[0].rstrip().endswith(f"AS {alias}"):
            return stage
    raise AssertionError(f"the Dockerfile declares no {alias} stage")


def _syncing_stages() -> list[str]:
    stages = [stage for stage in _stages() if "uv sync --locked" in stage]
    assert stages, "no stage runs uv sync --locked; the gate would pass vacuously"
    return stages


def _alias_of(stage: str) -> str | None:
    """The AS name of a stage chunk, or None for the pre-FROM header."""
    lines = stage.splitlines()
    if not lines or " AS " not in lines[0]:
        return None
    return lines[0].rsplit(" AS ", 1)[1].strip()


def _default_stage() -> str:
    """The last stage, which the bare build produces when no --target is given."""
    return _stages()[-1]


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
    text = _read(DOCKERFILE_PATH)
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


def _dockerignore() -> str:
    """The build context's allowlist, which lives at the context root."""
    return _read(SERVICE_ROOT / ".dockerignore")


def test_dockerfile_fetches_the_browser_without_a_seed_mount() -> None:
    """A bare checkout builds: the pinned installer ships in the context, no seed mount."""
    text = _read(DOCKERFILE_PATH)
    assert "python -m camoufox_offline_fetch" in text, "the pinned installer must run at build time"
    assert "COPY scripts/camoufox_offline_fetch.py" in text
    assert "from=seed" not in text, "no seed bind mount: the image must build from a bare checkout"


def test_every_stage_that_syncs_the_workspace_first_copies_the_members() -> None:
    """`uv sync --locked` resolves every member; a syncing stage must COPY and
    allowlist both packages/ and apps/, or it dies resolving a workspace source.
    """
    for stage in _syncing_stages():
        copies = [line for line in stage.splitlines() if line.startswith("COPY ")]
        for tree in ("packages", "apps"):
            assert any(f"COPY {tree}/" in line for line in copies), (
                f"a stage runs `uv sync --locked` without copying {tree}/: the workspace "
                f"members it resolves live there, and its COPY lines are {copies!r}"
            )
    ignore = _dockerignore()
    for tree in ("packages", "apps"):
        assert f"!{tree}/" in ignore and f"!{tree}/**" in ignore, (
            f".dockerignore does not re-admit {tree}/ for the syncing stages"
        )


def test_builder_installs_root_so_the_image_reports_the_release_version() -> None:
    """Without the root dist, crawlutron.__version__ reads the core member's version."""
    text = _read(DOCKERFILE_PATH)
    assert "COPY pyproject.toml uv.lock README.md LICENSE ./" in text
    assert "uv sync --locked --no-editable --python /usr/local/bin/python" in text
    ignore = _dockerignore()
    assert "!README.md" in ignore and "!LICENSE" in ignore


def _cmd_of(stage: str) -> str:
    """The stage's final CMD line, found by its directive."""
    lines = [line for line in stage.splitlines() if line.startswith("CMD ")]
    assert lines, f"the stage declares no CMD: {stage.splitlines()[0]!r}"
    return lines[-1]


def _service_manifest() -> dict[str, object]:
    """The service app's manifest, read beside the Dockerfile it owns."""
    text = _read(DOCKERFILE_PATH.parent / "pyproject.toml")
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
    text = _read(DOCKERFILE_PATH)
    assert "--mount=type=secret" not in text
    assert "GITHUB_TOKEN" not in text
    assert "python -m fpgen fetch" not in text
    assert "python -m camoufox fetch" not in text
    assert "python -m camoufox_offline_fetch" in text
    assert "ensure_fpgen_model()" in text
    assert "!scripts/camoufox_offline_fetch.py" in _dockerignore()


def _workflow(name: str) -> dict[str, object]:
    """One workflow document, read through the suite's file door."""
    path = SERVICE_ROOT / ".github/workflows" / name
    document = yaml.safe_load(_read(path))
    assert isinstance(document, dict), f"{name} is not a workflow document"
    return document


def _relative_dockerfile() -> str:
    """The Dockerfile path as a build caller names it: repository-root relative."""
    return DOCKERFILE_PATH.relative_to(SERVICE_ROOT).as_posix()


def _build_steps(name: str) -> list[dict[str, object]]:
    """Every image-build step of one workflow."""
    jobs = _workflow(name).get("jobs")
    assert isinstance(jobs, dict)
    return [
        step
        for job in jobs.values()
        if isinstance(job, dict) and isinstance(job.get("steps"), list)
        for step in job["steps"]
        if isinstance(step, dict) and "docker/build-push-action" in str(step.get("uses", ""))
    ]


def test_image_builds_supply_no_secret() -> None:
    """A build-time token is unreadable under BuildKit and unnecessary here."""
    builds = _build_steps("packaging.yml")
    assert builds, "packaging.yml has no image build step"
    for step in builds:
        with_ = step.get("with")
        assert isinstance(with_, dict)
        assert "secrets" not in with_, "packaging.yml passes a secret into a build"
        assert with_.get("file") == _relative_dockerfile(), (
            f"packaging.yml must build the app-owned Dockerfile, got {with_.get('file')!r}"
        )
        assert with_.get("context") == ".", "packaging.yml must keep the repository-root build context"


def test_the_release_workflow_builds_through_the_script() -> None:
    """The release workflow builds via scripts.release.image, which resolves the
    app-owned Dockerfile itself; a secret passed into the build would break here."""
    jobs = _workflow("release.yml").get("jobs")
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
        assert "secrets" not in step.get("with", {}), "release.yml passes a secret into a build"


def test_default_build_target_is_the_reload_free_runtime() -> None:
    """The bare build must ship the production image, not hot-reload dev."""
    stages = {alias: stage for stage in _stages() if (alias := _alias_of(stage))}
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
    document = yaml.safe_load(_read(SERVICE_ROOT / "docker-compose.dev.yml"))
    assert isinstance(document, dict)
    assert document["services"]["crawlutron"]["build"]["target"] == "development"
