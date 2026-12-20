"""The walk-primitives shim's declared surface, grouped by where each name lives."""

from __future__ import annotations

_DECLARED_BY_ORIGIN: dict[str, tuple[str, ...]] = {
    "paths": (
        "ADMISSION_ROOT",
        "APP_ROOT",
        "APP_ROOTS",
        "MCP_ROOT",
        "PACKAGE_ROOTS",
        "REPO_ROOT",
        "REST_ROOT",
        "SAFE_URL_ROOT",
        "SCAN_ROOTS",
        "TESTS_DIR",
        "TRANSPORT_DIR",
        "get_test_roots",
        "import_roots",
        "is_exempt",
        "member_import_names",
        "member_src_roots",
        "package_roots",
        "path_components",
        "prepend_member_roots",
        "python_bearing_roots",
        "relative_posix",
        "root_module_files",
        "scan_roots",
        "uv_workspace_members",
        "workspace_package_dirs",
        "workspace_project",
    ),
    "scripts": (
        "canonical_tree",
        "canonical_tree_from_source",
        "discovered_files",
        "read_file_text",
        "tree_paths_under",
    ),
    "shim": (
        "COMMAND_TOKENS",
        "python_files_under",
        "reachable_command_texts",
        "scan_findings",
        "scanned_files",
    ),
}

DECLARED_SURFACE = tuple(sorted(name for names in _DECLARED_BY_ORIGIN.values() for name in names))

__all__ = ["DECLARED_SURFACE", "_DECLARED_BY_ORIGIN"]
