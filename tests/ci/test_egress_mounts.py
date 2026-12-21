"""Bind-mount dirs admit the container's non-root user; existing files are repaired too (#2347, #2456)."""

from __future__ import annotations

import inspect
import os
import stat
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
import yaml

import tests.ci._egress_mounts as egress_mounts
from crawlutron.config.file_read import read_bytes
from scripts.walk_primitives import discovered_files, read_file_text
from tests._release_git import git_env
from tests._subprocess_helpers import run_cmd
from tests.chokepoint_paths import REPO_ROOT
from tests.ci._egress_mounts import (
    BIND_MOUNTS,
    COMPOSE_CACHE_DIR_ENV,
    COMPOSE_LOGS_DIR_ENV,
    ContainerTarget,
    bind_mount_env,
    prepare_bind_mounts,
    refuse_checkout_mount_root,
    scratch_mount_targets,
    stack_mount_env,
)


def _mode(path: Path) -> int:
    """Permission bits of one path."""
    return stat.S_IMODE(path.stat().st_mode)


def test_bind_mount_dirs_are_created_writable(tmp_path: Path) -> None:
    """A fresh checkout gets both dirs, each writable by anyone including appuser."""
    prepare_bind_mounts(tmp_path)
    for name in BIND_MOUNTS:
        mount = tmp_path / name
        assert mount.is_dir()
        assert mount.stat().st_mode & 0o777 == 0o777


def test_bind_mount_dirs_are_repaired_when_present_read_only(tmp_path: Path) -> None:
    """A root-owned or read-only dir (the Docker-created shape) is repaired, not trusted."""
    for name in BIND_MOUNTS:
        (tmp_path / name).mkdir()
        (tmp_path / name).chmod(0o500)
    prepare_bind_mounts(tmp_path)
    for name in BIND_MOUNTS:
        assert (tmp_path / name).stat().st_mode & 0o222 == 0o222
        assert _mode(tmp_path / name) == 0o777


@pytest.mark.parametrize("mode", [0o400, 0o600, 0o644])
def test_existing_files_become_world_writable_with_bytes_preserved(tmp_path: Path, mode: int) -> None:
    """Kills skip-files and wrong-mode mutants: runner-owned files become 0666 untouched in content."""
    cache = tmp_path / "cache"
    logs = tmp_path / "logs"
    cache.mkdir()
    logs.mkdir()
    database = cache / "crawler.db"
    wal = cache / "crawler.db-wal"
    log = logs / "crawlutron.jsonl"
    database.write_bytes(b"sqlite-wal-bytes")
    wal.write_bytes(b"wal-frames")
    log.write_text("log line\n", encoding="utf-8")
    for path in (database, wal, log):
        path.chmod(mode)
    prepare_bind_mounts(tmp_path)
    assert read_bytes(database) == b"sqlite-wal-bytes"
    assert read_bytes(wal) == b"wal-frames"
    assert read_file_text(log) == "log line\n"
    for path in (database, wal, log):
        assert _mode(path) == 0o666


def test_nested_directories_and_files_inside_mounts_are_repaired(tmp_path: Path) -> None:
    """Kills top-level-only mutants: nested dirs become 0777 and nested files 0666."""
    nested_dir = tmp_path / "cache" / "nested"
    nested_dir.mkdir(parents=True)
    nested_dir.chmod(0o700)
    nested_file = nested_dir / "entry.bin"
    nested_file.write_bytes(b"payload")
    nested_file.chmod(0o600)
    prepare_bind_mounts(tmp_path)
    assert _mode(nested_dir) == 0o777
    assert _mode(nested_file) == 0o666
    assert read_bytes(nested_file) == b"payload"


def test_symlink_entry_target_is_left_untouched(tmp_path: Path) -> None:
    """Kills the follow-symlink mutant: a link inside cache must not chmod its target."""
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    outside.chmod(0o600)
    cache = tmp_path / "cache"
    cache.mkdir()
    link = cache / "linked.txt"
    link.symlink_to(outside)
    sibling = cache / "sibling.db"
    sibling.write_bytes(b"db")
    sibling.chmod(0o644)
    prepare_bind_mounts(tmp_path)
    assert link.is_symlink()
    assert _mode(outside) == 0o600
    assert read_bytes(outside) == b"secret"
    assert _mode(sibling) == 0o666


def test_non_regular_entry_is_left_untouched(tmp_path: Path) -> None:
    """A FIFO entry is neither a file nor a dir; repair leaves its mode untouched."""
    cache = tmp_path / "cache"
    cache.mkdir()
    fifo = cache / "pipe.fifo"
    os.mkfifo(fifo, 0o600)
    fifo.chmod(0o600)
    prepare_bind_mounts(tmp_path)
    assert stat.S_ISFIFO(fifo.lstat().st_mode)
    assert _mode(fifo) == 0o600


def test_symlink_mount_path_is_not_followed(tmp_path: Path) -> None:
    """Documented skip contract row: cache -> external dir stays untouched and still a link."""
    external = tmp_path / "external"
    external.mkdir()
    external.chmod(0o700)
    database = external / "crawler.db"
    database.write_bytes(b"db")
    database.chmod(0o600)
    (tmp_path / "cache").symlink_to(external)
    prepare_bind_mounts(tmp_path)
    assert (tmp_path / "cache").is_symlink()
    assert _mode(external) == 0o700
    assert _mode(database) == 0o600


def _budget_refusal(root: Path, monkeypatch, limit: int) -> str:
    """Run mount repair with a patched budget and return the exact RuntimeError message."""
    monkeypatch.setattr(egress_mounts, "BIND_MOUNT_ENTRY_LIMIT", limit)
    with pytest.raises(RuntimeError) as caught:
        prepare_bind_mounts(root)
    return str(caught.value)


def test_entry_budget_refuses_oversized_mount_tree(tmp_path: Path, monkeypatch) -> None:
    """Kills unbounded-walk and detail mutants: exact RuntimeError names mount and limit."""
    cache = tmp_path / "cache"
    cache.mkdir()
    for index in range(3):
        (cache / f"file-{index}").write_bytes(b"x")
    assert _budget_refusal(tmp_path, monkeypatch, 2) == f"bind mount {cache} exceeds 2 entries"


def test_nested_two_directory_total_budget_counts_across_directories(tmp_path: Path, monkeypatch) -> None:
    """Kills per-directory seen-reset mutant: budget spans cache/ and cache/nested/."""
    cache = tmp_path / "cache"
    nested = cache / "nested"
    nested.mkdir(parents=True)
    cache_file = cache / "cache-file"
    cache_file.write_bytes(b"a")
    cache_file.chmod(0o600)
    nested_file = nested / "nested-file"
    nested_file.write_bytes(b"b")
    nested_file.chmod(0o600)
    assert _budget_refusal(tmp_path, monkeypatch, 2) == f"bind mount {cache} exceeds 2 entries"
    assert _mode(cache_file) == 0o666
    assert _mode(nested) == 0o777
    assert _mode(nested_file) == 0o600


def test_budget_failure_repairs_only_entries_within_budget(tmp_path: Path, monkeypatch) -> None:
    """Kills chmod-before-limit mutant: the entry tripping the budget stays unrepaired."""
    cache = tmp_path / "cache"
    cache.mkdir()
    files = [cache / f"file-{index}" for index in range(3)]
    for path in files:
        path.write_bytes(b"x")
        path.chmod(0o600)
    assert _budget_refusal(tmp_path, monkeypatch, 2) == f"bind mount {cache} exceeds 2 entries"
    assert sorted(_mode(path) for path in files) == [0o600, 0o666, 0o666]


@pytest.mark.skipif(
    sys.platform == "darwin", reason="APFS rejects non-UTF-8 filenames with EILSEQ; Linux CI covers this row"
)
def test_non_utf8_filename_is_repaired(tmp_path: Path) -> None:
    """Surrogate-escaped non-UTF-8 entry names are repaired without a decode failure."""
    cache = tmp_path / "cache"
    cache.mkdir()
    raw_path = os.fsencode(cache) + b"/bad-\xff.bin"
    path = Path(os.fsdecode(raw_path))
    path.write_bytes(b"x")
    path.chmod(0o600)
    prepare_bind_mounts(tmp_path)
    assert _mode(path) == 0o666
    assert read_bytes(path) == b"x"


def test_regular_file_at_mount_path_is_refused_with_named_error(tmp_path: Path) -> None:
    """Kills the FileExistsError-at-mkdir mutant: a regular file at cache/ is named."""
    cache = tmp_path / "cache"
    cache.write_bytes(b"not-a-dir")
    cache.chmod(0o600)
    with pytest.raises(NotADirectoryError) as caught:
        prepare_bind_mounts(tmp_path)
    assert str(caught.value) == f"bind mount path {cache} is not a directory"
    assert _mode(cache) == 0o600
    assert read_bytes(cache) == b"not-a-dir"


def test_unreadable_directory_fails_loud_with_named_error(tmp_path: Path, monkeypatch) -> None:
    """Kills silent-skip and raw-PermissionError mutants: scandir refusal names mount and dir."""
    cache = tmp_path / "cache"
    nested = cache / "blocked"
    nested.mkdir(parents=True)
    real_scandir = egress_mounts.scandir

    def refuse(path):
        if Path(path) == nested:
            raise PermissionError(13, "Permission denied", str(path))
        return real_scandir(path)

    monkeypatch.setattr(egress_mounts, "scandir", refuse)
    with pytest.raises(RuntimeError) as caught:
        prepare_bind_mounts(tmp_path)
    assert str(caught.value) == f"bind mount {cache} cannot read {nested}: PermissionError"


def test_unreadable_nested_directory_mode_is_repaired_before_descent(tmp_path: Path) -> None:
    """An owner-held 0000 nested dir is chmodded 0777 before its entries are walked."""
    nested = tmp_path / "cache" / "locked"
    nested.mkdir(parents=True)
    entry = nested / "entry.bin"
    entry.write_bytes(b"x")
    entry.chmod(0o600)
    nested.chmod(0o000)
    prepare_bind_mounts(tmp_path)
    assert _mode(nested) == 0o777
    assert _mode(entry) == 0o666


def test_default_entry_limit_keeps_headroom_over_content_cache_default() -> None:
    """Pins the chosen bound at exactly 5x ContentCache's 10,000-entry default."""
    from crawlutron.transport.content_cache import ContentCache

    default = inspect.signature(ContentCache).parameters["max_entries"].default
    assert egress_mounts.BIND_MOUNT_ENTRY_LIMIT == default * 5


def test_bind_mount_env_routes_app_mounts_into_scratch(tmp_path: Path) -> None:
    """Kills repo-relative and swapped-root mutants: env points under scratch, never the checkout."""
    env = bind_mount_env(tmp_path)
    assert env == {
        COMPOSE_CACHE_DIR_ENV: str(tmp_path / "cache"),
        COMPOSE_LOGS_DIR_ENV: str(tmp_path / "logs"),
    }
    for raw in env.values():
        target = Path(raw).resolve()
        assert target.is_relative_to(tmp_path.resolve())
        assert not target.is_relative_to(REPO_ROOT.resolve())


def test_stack_mount_env_prepares_scratch_mounts_and_keeps_base_env(tmp_path: Path) -> None:
    """Kills dropped-prepare and precedence mutants: scratch mounts and empty port win over base."""
    base = {
        "PATH": "/bin",
        "COMPOSE_HOST_PORT": "9999",
        COMPOSE_CACHE_DIR_ENV: str(REPO_ROOT / "cache"),
        COMPOSE_LOGS_DIR_ENV: str(REPO_ROOT / "logs"),
    }
    env = stack_mount_env(tmp_path, base)
    assert env == {
        "PATH": "/bin",
        "COMPOSE_HOST_PORT": "",
        COMPOSE_CACHE_DIR_ENV: str(tmp_path / "cache"),
        COMPOSE_LOGS_DIR_ENV: str(tmp_path / "logs"),
    }
    for name in BIND_MOUNTS:
        mount = tmp_path / name
        assert mount.is_dir()
        assert _mode(mount) == 0o777


def test_base_compose_bind_mounts_are_scratch_relocatable() -> None:
    """Kills literal repo-volume mutants: base compose binds the scratch interpolation vars."""
    document = yaml.safe_load(read_file_text(REPO_ROOT / "docker-compose.yml"))
    volumes = document["services"]["crawlutron"]["volumes"]
    assert volumes == [
        f"${{{COMPOSE_LOGS_DIR_ENV}:-./logs}}:/app/logs",
        f"${{{COMPOSE_CACHE_DIR_ENV}:-./cache}}:/app/cache",
    ]


def _assert_checkout_refused(root: Path) -> None:
    """Assert stack_mount_env and prepare_bind_mounts refuse root with the exact message."""
    for call in (lambda: stack_mount_env(root, {}), lambda: prepare_bind_mounts(root)):
        with pytest.raises(ValueError) as caught:
            call()
        assert str(caught.value) == f"egress bind mounts must live outside the checkout: {root}"


def test_checkout_mount_root_is_refused_before_preparing(monkeypatch, tmp_path: Path) -> None:
    """Kills removed-guard mutants: checkout, nested, relative and symlink roots refuse cleanly."""
    nested = REPO_ROOT / "tmp" / f"egress-mounts-refused-{tmp_path.name}"
    relative = Path("tmp") / f"egress-mounts-refused-rel-{tmp_path.name}"
    alias = tmp_path / "alias"
    alias.symlink_to(REPO_ROOT)
    prefix = REPO_ROOT.with_name(REPO_ROOT.name + "-sibling-absent")
    cache_before = (REPO_ROOT / "cache").exists()
    logs_before = (REPO_ROOT / "logs").exists()
    assert not nested.exists() and not (REPO_ROOT / relative).exists() and not prefix.exists()
    for name in ("cache", "logs", "tmp"):
        assert not (tmp_path / name).exists()

    monkeypatch.chdir(REPO_ROOT)
    for root in (REPO_ROOT, nested, relative, alias):
        _assert_checkout_refused(root)
    refuse_checkout_mount_root(prefix)
    refuse_checkout_mount_root(tmp_path)

    assert not nested.exists()
    assert not (REPO_ROOT / relative).exists()
    assert not prefix.exists()
    assert (REPO_ROOT / "cache").exists() == cache_before
    assert (REPO_ROOT / "logs").exists() == logs_before
    assert alias.is_symlink()
    for name in ("cache", "logs", "tmp"):
        assert not (tmp_path / name).exists()


def test_samefile_oserror_refuses_checkout_mounts_without_creating_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills checkout-contains-oserror-swallowed: PermissionError refuses before mkdir."""
    root = tmp_path / "mounts"

    def refuse(_left: Path, _right: Path) -> bool:
        raise PermissionError(13, "Permission denied", str(root))

    monkeypatch.setattr(egress_mounts, "samefile", refuse, raising=False)
    with pytest.raises(ValueError) as caught:
        prepare_bind_mounts(root)
    assert str(caught.value) == f"egress bind mounts must live outside the checkout: {root}"
    assert not root.exists()


def _assert_probe_refusal(root: Path, install: Callable[[], None]) -> None:
    """Install one path-method refusal seam and assert prepare_bind_mounts refuses with no dirs."""
    install()
    with pytest.raises(ValueError) as caught:
        prepare_bind_mounts(root)
    assert str(caught.value) == f"egress bind mounts must live outside the checkout: {root}"
    assert not os.path.lexists(root)


def test_checkout_probe_resolve_permission_error_refuses_without_creating_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills checkout-probe-partial-guard resolve mutant: PermissionError refuses before mkdir."""
    root = tmp_path / "mounts"
    real_resolve = Path.resolve

    def refuse(self: Path, strict: bool = False) -> Path:
        if self == root:
            raise PermissionError(13, "Permission denied", str(self))
        return real_resolve(self, strict=strict)

    _assert_probe_refusal(root, lambda: monkeypatch.setattr(Path, "resolve", refuse))


def test_checkout_probe_exists_permission_error_refuses_without_creating_dirs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Kills checkout-probe-partial-guard exists mutant: PermissionError refuses before mkdir."""
    root = tmp_path / "mounts"
    real_exists = Path.exists

    def refuse(self: Path, *, follow_symlinks: bool = True) -> bool:
        real_exists(self, follow_symlinks=follow_symlinks)
        raise PermissionError(13, "Permission denied", str(self))

    _assert_probe_refusal(root, lambda: monkeypatch.setattr(Path, "exists", refuse))


_CASE_INSENSITIVE_ALIAS = Path(str(REPO_ROOT).lower())


@pytest.mark.skipif(
    not _CASE_INSENSITIVE_ALIAS.exists(),
    reason="checkout volume is case-sensitive (Linux); case-insensitive CI covers this row",
)
def test_case_insensitive_checkout_alias_is_refused_when_volume_is_insensitive() -> None:
    """Kills case-sensitive containment mutants on case-insensitive volumes; skipped on Linux."""
    alias = _CASE_INSENSITIVE_ALIAS
    assert alias.samefile(REPO_ROOT)
    for root in (alias, alias / "tmp" / "egress-mounts-never-created"):
        _assert_checkout_refused(root)


def _compose_documents(root: Path) -> dict[str, object]:
    """Load discovered compose files keyed by their relative POSIX path."""
    compose_files = discovered_files(root, "docker-compose*.yml")
    assert compose_files, "no compose file discovered"
    return {path.relative_to(root).as_posix(): yaml.safe_load(read_file_text(path)) for path in compose_files}


def test_every_compose_app_mount_uses_scratch_interpolation() -> None:
    """Kills literal-volume mutants in every compose layer, dev included."""
    expected = frozenset({ContainerTarget.parse("/app/logs"), ContainerTarget.parse("/app/cache")})
    documents = _compose_documents(REPO_ROOT)
    assert scratch_mount_targets(documents) == expected


def _write_compose_document(path: Path, volumes: Sequence[object]) -> None:
    """Write one minimal compose document with the given app volumes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"services": {"app": {"image": "busybox", "volumes": list(volumes)}}}
    path.write_text(yaml.safe_dump(document), encoding="utf-8")


def _commit_compose_tree(root: Path) -> None:
    """Make root a git-bearing repo so discovery exercises its git branch."""
    commands = (
        ["git", "init", str(root)],
        ["git", "-C", str(root), "add", "-A"],
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=test",
            "commit",
            "-m",
            "compose tree",
        ],
    )
    for command in commands:
        done = run_cmd(command, env=git_env())
        assert done.returncode == 0, done.stderr


_NESTED_COMPLIANT = ["${COMPOSE_LOGS_DIR:-./logs}:/app/logs", "${COMPOSE_CACHE_DIR:-./cache}:/app/cache"]
_NESTED_VIOLATING = ["./logs:/app/logs", "${COMPOSE_CACHE_DIR:-./cache}:/app/cache"]


@pytest.mark.parametrize(
    ("root_volumes", "nested_volumes", "expected_error"),
    [
        (
            _NESTED_VIOLATING,
            _NESTED_COMPLIANT,
            "docker-compose.yml: service 'app' volumes[0]: /app/logs binds './logs', "
            "not '${COMPOSE_LOGS_DIR:-./logs}'",
        ),
        (
            _NESTED_COMPLIANT,
            _NESTED_VIOLATING,
            "nested/docker-compose.yml: service 'app' volumes[0]: /app/logs binds './logs', "
            "not '${COMPOSE_LOGS_DIR:-./logs}'",
        ),
    ],
    ids=["root-violates-nested-compliant", "nested-violates-root-compliant"],
)
def test_compose_document_keys_keep_duplicate_basenames_distinct_while_violating(
    tmp_path: Path, root_volumes: list[object], nested_volumes: list[object], expected_error: str
) -> None:
    """Kills duplicate-basename and git-pathspec-root-only mutants: exact relative keys name the layer."""
    _write_compose_document(tmp_path / "docker-compose.yml", root_volumes)
    _write_compose_document(tmp_path / "nested" / "docker-compose.yml", nested_volumes)
    _commit_compose_tree(tmp_path)
    documents = _compose_documents(tmp_path)
    assert set(documents) == {"docker-compose.yml", "nested/docker-compose.yml"}
    with pytest.raises(AssertionError) as caught:
        scratch_mount_targets(documents)
    assert str(caught.value) == expected_error


def test_compose_document_keys_keep_duplicate_basenames_distinct_when_compliant(tmp_path: Path) -> None:
    """Kills duplicate-basename and git-pathspec-root-only mutants: exact nested relative keys validate."""
    _write_compose_document(tmp_path / "docker-compose.yml", _NESTED_COMPLIANT)
    _write_compose_document(tmp_path / "nested" / "docker-compose.yml", _NESTED_COMPLIANT)
    _commit_compose_tree(tmp_path)
    documents = _compose_documents(tmp_path)
    assert set(documents) == {"docker-compose.yml", "nested/docker-compose.yml"}
    expected = frozenset({ContainerTarget.parse("/app/logs"), ContainerTarget.parse("/app/cache")})
    assert scratch_mount_targets(documents) == expected
