"""Profile and measure the reference engine against an immutable recording."""

import argparse
import cProfile
import gc
import hashlib
import json
import math
import platform
import pstats
import statistics
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path
from time import get_clock_info, perf_counter_ns

from .core import Change, Engine, fingerprint, read_records


class FullDiffEngine(Engine):
    """Control implementation: compare every old/new level after applying a message."""

    @staticmethod
    def _apply_side(previous, updates, depth, side):
        if not isinstance(updates, list):
            raise ValueError(f"{side} levels must be an array")
        if not updates:
            return previous, ()
        before = dict(previous)
        levels = before.copy()
        # For numerically equal prices with different scale use the first wire
        # spelling in the diff, including when a level is eventually removed.
        price_union = {}
        for update in updates:
            raw_price, raw_qty = update["price"], update["qty"]
            if isinstance(raw_price, bool) or isinstance(raw_qty, bool):
                raise ValueError("boolean price or quantity")
            price = Decimal(raw_price)
            qty = Decimal(raw_qty)
            if not price.is_finite() or not qty.is_finite() or price <= 0 or qty < 0:
                raise ValueError("invalid price or quantity")
            price_union[price] = None
            levels.pop(price, None)
            if qty:
                levels[price] = qty
        descending = side == "bid"
        ranked = tuple(sorted(levels.items(), reverse=descending)[:depth])
        after = dict(ranked)
        price_union.update(before)
        price_union.update(after)
        changes = tuple(
            Change(side, price, before.get(price), after.get(price))
            for price in sorted(price_union, reverse=descending)
            if before.get(price) != after.get(price)
        )
        return ranked, changes


ENGINES = {"incremental": Engine, "full-diff": FullDiffEngine}


def audit(path, engine_class):
    """Hash the full transcript outside the timer and reject integrity failures."""
    engine = engine_class()
    counts = Counter()

    def frames():
        for number, record in enumerate(read_records(path), 1):
            frame = engine.feed(record)
            counts[frame.kind if frame is not None else "ignored"] += 1
            if frame is None:
                continue
            if frame.integrity_failure:
                raise ValueError(f"integrity failure at record {number}: {frame.reason}")
            yield frame

    trace = fingerprint(frames())
    if not counts["update"]:
        raise ValueError("no checksum-verified updates in this recording")
    if not engine.synced:
        raise ValueError("recording ends unsynchronized")
    return trace, counts


def replay(path: Path, latencies: list[int] | None = None, engine_class=Engine) -> Counter:
    engine = engine_class()
    counts = Counter()
    for record in read_records(path):
        if latencies is None:
            frame = engine.feed(record)
        else:
            start = perf_counter_ns()
            frame = engine.feed(record)
            elapsed = perf_counter_ns() - start
            if frame is not None and frame.kind == "update":
                latencies.append(elapsed)
        counts[frame.kind if frame is not None else "ignored"] += 1
    return counts


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def nearest_rank(samples: list[int], percentile: int) -> int:
    """Nearest-rank percentile. A single observation is its own p99."""
    if not samples or not 1 <= percentile <= 100:
        raise ValueError("nearest rank requires samples and a percentile in 1..100")
    return sorted(samples)[(percentile * len(samples) + 99) // 100 - 1]


def latency_summary(samples: list[int]) -> dict:
    return {
        **{f"p{p}": nearest_rank(samples, p) / 1000 for p in (50, 95, 99)},
        "max": max(samples) / 1000,
    }


def benchmark(path: Path, repeats: int, warmup: int, *, engine="incremental", expected=None) -> dict:
    if repeats < 1 or warmup < 0:
        raise ValueError("repeats must be positive and warmup nonnegative")

    engine_class = ENGINES[engine]
    recording_hash = file_hash(path)
    trace, expected_counts = audit(path, engine_class)
    identity = {"recording_sha256": recording_hash, "state_trace_sha256": trace}
    if expected is not None:
        for key, value in identity.items():
            if expected.get(key) != value:
                raise ValueError(f"{key} differs from expected report")
    for _ in range(warmup):
        if replay(path, engine_class=engine_class) != expected_counts:
            raise ValueError("frame counts changed during warmup")

    runs = []
    for _ in range(repeats):
        start = perf_counter_ns()
        counts = replay(path, engine_class=engine_class)
        duration = perf_counter_ns() - start
        if counts != expected_counts:
            raise ValueError("frame counts changed between benchmark passes")
        runs.append({
            "elapsed_s": duration / 1e9,
            "verified_updates_per_s": counts["update"] * 1e9 / duration,
        })

    latencies = []
    latency_runs = []
    for _ in range(repeats):
        run_samples = []
        if replay(path, run_samples, engine_class) != expected_counts:
            raise ValueError("frame counts changed in latency passes")
        latency_runs.append({"samples": len(run_samples), **latency_summary(run_samples)})
        latencies.extend(run_samples)
    if audit(path, engine_class) != (trace, expected_counts):
        raise ValueError("full replay trace changed between correctness checks")
    if file_hash(path) != recording_hash:
        raise ValueError("recording changed during measurement")

    latency_us = latency_summary(latencies)
    return {
        "engine": engine,
        "recording": path.name,
        **identity,
        "source_sha256": {
            name: file_hash(Path(__file__).with_name(name)) for name in ("core.py", "bench.py")
        },
        "correctness_scope": "Untimed complete state and diff hashes before and after timing; all measured pass counts agree. Recorded interruptions must recover at a verified snapshot. Integrity failures reject the run.",
        "recording_bytes": path.stat().st_size,
        "environment": {
            "python": platform.python_implementation() + " " + platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "processor": platform.processor(),
            "gc_enabled": gc.isenabled(),
            "timer_resolution_ns": math.ceil(get_clock_info("perf_counter").resolution * 1e9),
        },
        "warmup_passes": warmup,
        "measured_passes_per_metric": repeats,
        "record_counts_per_pass": dict(expected_counts),
        "throughput_scope": "Warm-cache verified updates per wall second for whole-file replay. Includes reads, decompression, envelope and raw decoding, book updates, CRC, diffs, ignored records, snapshots and gaps.",
        "throughput_runs": runs,
        "median_verified_updates_per_s": statistics.median(r["verified_updates_per_s"] for r in runs),
        "latency_scope": "Separate passes measuring Engine.feed wall time for verified updates only. Includes raw parsing, mutation, CRC and frame creation. Excludes envelope parsing, disk, network, ML and UI.",
        "latency_runs": latency_runs,
        "latency_us": latency_us,
        "update_latency_samples": len(latencies),
        "p99_update_latency_us_nearest_rank": latency_us["p99"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    profiler = commands.add_parser("profile", help="show cumulative hotspots for one full replay")
    profiler.add_argument("path", type=Path)
    profiler.add_argument("--limit", type=int, default=12, help="number of profile rows")
    measure = commands.add_parser("run", help="measure replay throughput and update latency")
    measure.add_argument("path", type=Path)
    measure.add_argument("--repeats", type=int, default=5)
    measure.add_argument("--warmup", type=int, default=1)
    for command in (profiler, measure):
        command.add_argument("--engine", choices=ENGINES, default="incremental")
    measure.add_argument("--expect-report", type=Path,
                         help="require this report's recording SHA-256 and state trace SHA-256")
    args = parser.parse_args()

    try:
        if args.command == "profile":
            if args.limit < 1:
                parser.error("--limit must be positive")
            profile = cProfile.Profile()
            engine_class = ENGINES[args.engine]
            trace, expected_counts = audit(args.path, engine_class)
            counts = profile.runcall(replay, args.path, engine_class=engine_class)
            if counts != expected_counts:
                raise ValueError("frame counts changed in profiling pass")
            print(f"{args.path.name} engine={args.engine} sha256={file_hash(args.path)} "
                  f"trace={trace} counts={dict(counts)}")
            pstats.Stats(profile, stream=sys.stdout).strip_dirs().sort_stats("cumulative").print_stats(args.limit)
        else:
            expected = None
            if args.expect_report:
                expected = json.loads(args.expect_report.read_text(encoding="utf-8-sig"))
                if not isinstance(expected, dict):
                    raise ValueError("expected benchmark report must be a JSON object")
            print(json.dumps(benchmark(args.path, args.repeats, args.warmup,
                                       engine=args.engine, expected=expected), indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"benchmark failed: {exc}\n")


if __name__ == "__main__":
    main()
