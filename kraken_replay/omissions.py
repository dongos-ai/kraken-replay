"""Measure the next published book after each possible single update omission."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from copy import copy
from dataclasses import dataclass
from pathlib import Path

from .core import Engine, Frame, read_records


@dataclass(frozen=True)
class Trial:
    omitted: int
    observed: int
    depth: int
    outcome: str


def classify(clean: Frame, damaged: Frame | None) -> str:
    if damaged is not None and damaged.kind == "mismatch":
        return "rejected"
    if damaged is None or damaged.kind != "update":
        raise ValueError("unexpected result after omission")
    if (damaged.bids, damaged.asks) == (clean.bids, clean.asks):
        return "matched"
    # A CRC collision inside the covered levels would need a different category.
    if damaged.bids[:10] != clean.bids[:10] or damaged.asks[:10] != clean.asks[:10]:
        raise ValueError("accepted book differs inside the checksum window")
    return "stale_depth"


def trials(records: Iterable[dict]) -> Iterator[Trial]:
    """Feed each update twice at most. The final update has no observable successor.

    The clean engine is never mutated by a trial. Its levels are immutable tuples
    of Decimals, so a shallow copy before update i can skip i and apply i+1.
    Unlike a fresh replay per omission, this needs only a constant number of books.
    """
    clean = Engine()
    before_previous = None
    previous = 0
    for position, record in enumerate(records, 1):
        before = copy(clean)
        frame = clean.feed(record)
        if frame is None:
            # Control messages are not book updates. An update before a snapshot
            # would otherwise be silently ignored by the live engine.
            if not clean.synced:
                raise ValueError("expected a verified snapshot first")
            continue
        if frame.segment != 1 or frame.kind not in ("snapshot", "update"):
            raise ValueError(f"expected one uninterrupted verified session at record {position}")
        if frame.kind == "snapshot":
            continue
        if before_previous is not None:
            damaged = before_previous.feed(record)
            yield Trial(previous, position, clean.depth, classify(frame, damaged))
        before_previous, previous = before, position


def summarize(source: Path) -> dict:
    counts = dict(rejected=0, matched=0, stale_depth=0)
    depth = None
    for trial in trials(read_records(source)):
        counts[trial.outcome] += 1
        depth = trial.depth
    if depth is None:
        raise ValueError(f"{source.name} needs a snapshot and at least two updates")
    return dict(source=source.name, depth=depth, omissions=sum(counts.values()), **counts)
