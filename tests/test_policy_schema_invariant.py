"""The policy-schema law holds in history and in the gate (#561).

Two pins, one law: any feat!-shaped commit touching crawl_policy.py in the recorded history bumped
POLICY_SCHEMA_VERSION, and the commit-msg gate refuses a synthetic breaking-feat touch without a bump.
"""

from __future__ import annotations

import subprocess

import pytest

from tests.chokepoint_paths import REPO_ROOT

SERVICE_ROOT = REPO_ROOT
POLICY_PATH = "packages/core/src/crawlutron/models/crawl_policy.py"
_DECL = 'POLICY_SCHEMA_VERSION = "'


def _git(*args: str) -> str:
    out = subprocess.run(
        ("/usr/bin/git", *args), cwd=SERVICE_ROOT, capture_output=True, text=True, check=True
    )
    return out.stdout


def _tree_decl(rev: str) -> str | None:
    blob = _git("show", f"{rev}:{POLICY_PATH}")
    for line in blob.splitlines():
        stripped = line.strip()
        if stripped.startswith(_DECL):
            return stripped[len(_DECL) :].strip('"')
    return None


def test_history_feats_touching_policy_bumped_the_schema_version():
    """Refuse a shallow clone, which would make this assertion pass over zero commits.

    ``git log`` in a shallow checkout answers with the fetched commits only. The job
    running this suite must therefore fetch the history it judges (fetch-depth: 0).
    """
    if _git("rev-parse", "--is-shallow-repository").strip() == "true":
        raise AssertionError(
            f"{SERVICE_ROOT} is a shallow clone, so the policy-schema history gate "
            "would pass over zero commits; the job running this suite must check out "
            "full history (fetch-depth: 0)"
        )
    shas = _git(
        "log",
        "--diff-filter=M",
        "--pretty=%H",
        "-E",
        "--grep=^feat!|^feat\\([^)]*\\)!:",
        "--extended-regexp",
        POLICY_PATH,
    ).split()
    bumps = []
    for sha in shas:
        current, parent = _tree_decl(sha), _tree_decl(f"{sha}^")
        assert current is not None and parent is not None
        assert current != parent, f"feat! {sha} touched {POLICY_PATH} without a schema bump"
        bumps.append((sha, parent, current))
    assert bumps == []


@pytest.mark.parametrize(
    ("bumped", "expected"),
    [(False, 1), (True, 0)],
    ids=["refused-without-bump", "accepted-with-bump"],
)
def test_the_gate_law(tmp_path, monkeypatch, bumped, expected):
    import scripts.commit_citation_gate as gate

    monkeypatch.setattr(
        gate,
        "_diff_paths",
        lambda: ["packages/core/src/crawlutron/models/crawl_policy.py", "msg.txt"],
    )
    monkeypatch.setattr(gate, "_schema_bumped", lambda _patch: bumped)
    monkeypatch.setattr(gate, "_policy_patch", lambda: "staged policy patch")
    msg_file = tmp_path / "COMMIT_EDITMSG"
    msg_file.write_text("feat(policy)!: break the wire\n\nCloses #561\n", encoding="utf-8")
    assert gate.main([str(msg_file)]) == expected
