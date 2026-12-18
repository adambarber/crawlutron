"""Benchmark CrawlResultStore.put across shared-DB and eviction retention configs."""

from __future__ import annotations

import argparse
import json
import statistics
import tempfile
import time
from pathlib import Path
from typing import cast

from crawlutron.storage.coordination_counters import CoordinationCounters
from crawlutron.storage.result_store import CrawlResultStore

_DEFAULT_ITERATIONS = 300
_DEFAULT_PAYLOAD_BYTES = 500


def _payload(index: int, payload_bytes: int) -> dict[str, object]:
    pad = "x" * max(payload_bytes - 64, 0)
    return {"request_id": f"bench_{index}", "results": [], "pad": pad}


def _measure(db: Path, *, max_entries: int, iterations: int, payload_bytes: int, noisy: bool) -> list[float]:
    store = CrawlResultStore(db, max_entries=max_entries, max_payload_bytes=512 * 1024 * 1024)
    noise = CoordinationCounters(db)
    times: list[float] = []
    try:
        for index in range(iterations):
            if noisy:
                noise.add("unrelated_commit", 1.0)
            payload = _payload(index, payload_bytes)
            started = time.perf_counter()
            store.put(f"bench_{index}", payload, owner="bench")
            times.append(time.perf_counter() - started)
    finally:
        noise.close()
        store.close()
    return times


def _stats_us(times: list[float]) -> dict[str, float]:
    micros = sorted(value * 1_000_000.0 for value in times)
    p95_index = min(len(micros) - 1, int(len(micros) * 0.95))
    return {
        "count": float(len(micros)),
        "min_us": micros[0],
        "median_us": statistics.median(micros),
        "mean_us": statistics.mean(micros),
        "p95_us": micros[p95_index],
        "max_us": micros[-1],
    }


def run(
    iterations: int = _DEFAULT_ITERATIONS, payload_bytes: int = _DEFAULT_PAYLOAD_BYTES
) -> dict[str, object]:
    """Run the isolated, shared-DB and eviction configs and return the stats."""
    configs = (
        ("isolated", 1000, False),
        ("shared_db", 1000, True),
        ("eviction", 100, True),
    )
    rows: dict[str, object] = {}
    for name, max_entries, noisy in configs:
        with tempfile.TemporaryDirectory(prefix="bench-result-store-") as scratch:
            times = _measure(
                Path(scratch) / "crawler.db",
                max_entries=max_entries,
                iterations=iterations,
                payload_bytes=payload_bytes,
                noisy=noisy,
            )
            rows[name] = {
                "max_entries": max_entries,
                "unrelated_commit_each_put": noisy,
                **_stats_us(times),
            }
    return {
        "iterations": iterations,
        "payload_bytes": payload_bytes,
        "configs": rows,
    }


def _render(report: dict[str, object]) -> None:
    print("# CrawlResultStore.put benchmark")
    print(f"iterations={report['iterations']} payload_bytes={report['payload_bytes']}")
    configs = cast("dict[str, dict[str, object]]", report["configs"])
    for name, stats in configs.items():
        print(
            f"{name}: max_entries={stats['max_entries']} "
            f"unrelated_commit={stats['unrelated_commit_each_put']} "
            f"median={stats['median_us']:.1f}us mean={stats['mean_us']:.1f}us "
            f"p95={stats['p95_us']:.1f}us max={stats['max_us']:.1f}us"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bench_result_store")
    parser.add_argument("--iterations", type=int, default=_DEFAULT_ITERATIONS, help="puts per config")
    parser.add_argument(
        "--payload-bytes", type=int, default=_DEFAULT_PAYLOAD_BYTES, help="serialized payload size"
    )
    parser.add_argument("--json", type=Path, default=None, help="optional JSON output path")
    args = parser.parse_args(argv)
    report = run(iterations=args.iterations, payload_bytes=args.payload_bytes)
    _render(report)
    if args.json is not None:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
