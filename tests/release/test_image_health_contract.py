"""Release workflow, rehearsal-spec and ownership contracts for the image health wait."""

from __future__ import annotations

import yaml

from scripts.release import image_health
from scripts.walk_primitives import read_file_text
from tests.chokepoint_paths import REPO_ROOT


def test_release_image_job_timeout_covers_both_platform_health_waits() -> None:
    """Kills m11-workflow-timeout: the image job timeout covers two derived waits."""
    document = yaml.safe_load(read_file_text(REPO_ROOT / ".github/workflows/release.yml"))
    timeout_minutes = int(document["jobs"]["image"]["timeout-minutes"])
    timing = image_health.load_health_timing()
    argv = image_health.curl_probe_argv("http://127.0.0.1:8765/health", timing)
    curl_max = float(argv[argv.index("--max-time") + 1])
    worst_case_smoke = 2 * (timing.budget_seconds + curl_max)
    assert timeout_minutes * 60 > worst_case_smoke


def test_rehearsal_spec_states_the_derived_budget_and_triage_contract() -> None:
    """Kills m18-spec-max-time-phrase and docs-phrase."""
    text = read_file_text(REPO_ROOT / "docs/REHEARSAL-SPEC.md")
    assert "start_period + retries * (interval + timeout) + margin" in text
    assert ".State.Status" in text and ".State.Health.Status" in text
    assert "FailingStreak" in text and "ExitCode" in text
    assert "bounded curl probes" in text
    assert "max-time = min(parsed timeout, 10s)" in text
    assert "BuildKit v0.35.2" in text
    assert "follows BuildKit v0.35.2 `parser.Parse` rules with two deliberate divergences:" in text
    assert (
        "a trailing continuation at EOF is refused as incomplete "
        "(parser.Parse returns no error and accepts the truncated line)"
    ) in text
    assert (
        "lines longer than 65535 bytes are scanned (parser.Parse's 64KiB scanner stops: "
        "a file with no instructions before any instruction, or a dockerfile line greater "
        "than max allowed size of 65535 after one)"
    ) in text
    assert "<<- EOF" in text
    assert all(command in text for command in ("ADD", "COPY", "RUN"))
    assert "quote arithmetic shifts" in text
    assert "Dockerfile heredoc syntax" in text
    assert "exact integer nanoseconds" in text
    assert (
        "Exit codes: 0 success (smoke passed, pushed, published-manifest identity proved) or a no-op "
        "when `NATIVE_VERSION` is empty; 2 env/version or output error; 3 build, smoke, SBOM or stage "
        "failure; 4 checkout-tag mismatch, push, manifest/digest-read failure, or published-manifest "
        "digest-chain mismatch."
    ) in text
    assert " 60 s " not in text and "60s" not in text


def test_codeowners_covers_the_health_chokepoint() -> None:
    """Kills m17-codeowners-model-row-removed and a new module without a CODEOWNERS row."""
    text = read_file_text(REPO_ROOT / ".github/CODEOWNERS")
    assert "scripts/release/image_health.py @adambarber" in text
    assert "scripts/release/dockerfile_heredoc.py @adambarber" in text
    assert "utils/image_health_model.py @adambarber" in text
