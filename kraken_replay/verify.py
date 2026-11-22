"""Replay a capture twice and compare every published state and change."""

import argparse
from collections import Counter
import json
from pathlib import Path

from .core import fingerprint, iter_frames, recording_clock


def summarize(path):
    counts = Counter()
    first_ns = None
    last_ns = None
    integrity_failures = 0
    interruptions = 0
    interrupted = False

    def observed():
        nonlocal first_ns, last_ns, integrity_failures, interruptions, interrupted
        for frame in iter_frames(path):
            counts[frame.kind] += 1
            if frame.kind in ("snapshot", "update"):
                if first_ns is None:
                    first_ns = frame.ts_ns
                last_ns = frame.ts_ns
                interrupted = False
            elif frame.kind in ("gap", "mismatch"):
                if not interrupted:
                    interruptions += 1
                interrupted = True
                if frame.integrity_failure:
                    integrity_failures += 1
            yield frame

    digest = fingerprint(observed())
    return {
        "frames": dict(counts),
        "first_book_ns": first_ns,
        "last_book_ns": last_ns,
        "state_trace_sha256": digest,
        "interruptions": interruptions,
        "integrity_failures": integrity_failures,
        "ends_synchronized": last_ns is not None and not interrupted,
    }


def verify(path):
    passes = [summarize(path) for _ in range(2)]
    first = passes[0]
    counts = first["frames"]
    same = passes[0] == passes[1]
    segments = counts.get("snapshot", 0)
    if not first["ends_synchronized"]:
        coverage = "incomplete" if segments else "no_verified_book"
    else:
        coverage = "segmented" if segments > 1 or first["interruptions"] else "continuous"
    return {
        "recording": Path(path).name,
        "clock": recording_clock(path),
        "ok": same and first["ends_synchronized"] and first["integrity_failures"] == 0,
        "identical": same,
        "coverage": coverage,
        "verified_segments": segments,
        "interruptions": first["interruptions"],
        "integrity_failures": first["integrity_failures"],
        "verified_book_frames": counts.get("snapshot", 0) + counts.get("update", 0),
        "mismatches": counts.get("mismatch", 0),
        "passes": passes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="raw NDJSON or .ndjson.gz recording")
    args = parser.parse_args()
    try:
        report = verify(args.path)
    except (OSError, ValueError, EOFError) as error:
        parser.exit(1, f"verification failed: {error}\n")
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
