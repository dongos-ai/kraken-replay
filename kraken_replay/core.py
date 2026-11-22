"""Reference implementation of the Kraken v2 BTC/USD Level 2 book."""

from __future__ import annotations

import gzip
import hashlib
import json
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

SYMBOL = "BTC/USD"
DEPTHS = (10, 25, 100, 500, 1000)
Levels = tuple[tuple[Decimal, Decimal], ...]


@dataclass(frozen=True)
class Change:
    side: str
    price: Decimal
    before: Decimal | None
    after: Decimal | None


@dataclass(frozen=True)
class Frame:
    ts_ns: int
    segment: int
    kind: str
    bids: Levels = ()
    asks: Levels = ()
    changes: tuple[Change, ...] = ()
    checksum: int | None = None
    reason: str = ""
    gap_code: str = ""

    @property
    def integrity_failure(self) -> bool:
        return self.kind == "mismatch" or self.gap_code in ("invalid_feed", "missing_records")


def book_checksum(bids: Levels, asks: Levels) -> int:
    """CRC32 of the best ten levels per side. Inputs are best-price first."""
    digits = []
    for price, qty in asks[:10] + bids[:10]:
        for number in (price, qty):
            digits.append(format(number, "f").replace(".", "").lstrip("0"))
    return zlib.crc32("".join(digits).encode("ascii"))


def _side(previous: Levels, updates: list, depth: int, side: str) -> tuple[Levels, tuple[Change, ...]]:
    if not isinstance(updates, list):
        raise ValueError(f"{side} levels must be an array")
    if not updates:
        return previous, ()
    descending = side == "bid"
    levels = dict(previous)
    before = {}
    for update in updates:
        raw_price, raw_qty = update["price"], update["qty"]
        if isinstance(raw_price, bool) or isinstance(raw_qty, bool):
            raise ValueError("boolean price or quantity")
        price = Decimal(raw_price)
        qty = Decimal(raw_qty)
        if not price.is_finite() or not qty.is_finite() or price <= 0 or qty < 0:
            raise ValueError("invalid price or quantity")
        # Save the original quantity exactly once for a repeatedly touched price.
        # Popping replaces the key too when a feed changes its decimal scale.
        old_qty = levels.pop(price, None)
        before.setdefault(price, old_qty)
        if qty:
            levels[price] = qty
    ranked = sorted(levels.items(), reverse=descending)
    # Eviction is an implicit deletion, even if the exchange did not mention it.
    for price, qty in ranked[depth:]:
        before.setdefault(price, qty)
        del levels[price]
    changes = tuple(
        Change(side, price, before[price], levels.get(price))
        for price in sorted(before, reverse=descending)
        if before[price] != levels.get(price)
    )
    return tuple(ranked[:depth]), changes


def _record_time(record: dict) -> tuple[str, int]:
    clock = record.get("clock", "receipt")
    if clock not in ("receipt", "exchange"):
        raise ValueError(f"unknown recording clock: {clock!r}")
    field = "recv_ns" if clock == "receipt" else "event_ns"
    timestamp = record.get(field)
    if type(timestamp) is not int or timestamp < 0:
        raise ValueError(f"{field} must be nonnegative integer nanoseconds")
    return clock, timestamp


class Engine:
    """Apply records in wire order. A valid snapshot begins each segment."""

    _apply_side = staticmethod(_side)

    def __init__(self, depth: int = 10):
        if type(depth) is not int or depth not in DEPTHS:
            raise ValueError("unsupported Kraken subscription depth")
        self.default_depth = depth
        self.depth = depth
        self.segment = 0
        self.synced = False
        self.bids: Levels = ()
        self.asks: Levels = ()
        self.clock: str | None = None
        self._last_ts = -1

    def _invalidate(self, ts: int, kind: str, reason: str, gap_code: str = "") -> Frame:
        self.synced = False
        self.bids = self.asks = ()
        return Frame(ts, self.segment, kind, reason=reason, gap_code=gap_code)

    def feed(self, record: dict) -> Frame | None:
        clock, ts = _record_time(record)
        if self.clock is not None and self.clock != clock:
            raise ValueError("mixed recording clocks within one replay")
        if ts < self._last_ts:
            raise ValueError(f"{clock} timestamps must be nondecreasing in wire order")
        self.clock = clock
        self._last_ts = ts
        if record["kind"] == "gap":
            return self._invalidate(ts, "gap", record["reason"], record.get("gap_code", ""))
        if record["kind"] != "raw":
            raise ValueError(f"unknown recording record: {record['kind']!r}")

        try:
            message = json.loads(record["raw"], parse_float=Decimal)
            if message.get("channel") != "book":
                return None
            kind = message["type"]
            if kind not in ("snapshot", "update"):
                raise ValueError(f"unexpected book message type {kind!r}")
            if not isinstance(message["data"], list) or not message["data"]:
                raise ValueError("empty book message")
            books = [item for item in message["data"] if item["symbol"] == SYMBOL]
            if not books:
                return None
            if len(books) != 1:
                raise ValueError("expected one BTC/USD book per message")
            if kind == "update" and not self.synced:
                return None
            depth = record.get("depth", self.default_depth if kind == "snapshot" else self.depth)
            if type(depth) is not int or depth not in DEPTHS:
                raise ValueError("unsupported recorded subscription depth")
            if kind == "update" and depth != self.depth:
                raise ValueError("subscription depth changed without a snapshot")
            book = books[0]
            old_bids, old_asks = ((), ()) if kind == "snapshot" else (self.bids, self.asks)
            if kind == "snapshot" and ("bids" not in book or "asks" not in book):
                raise ValueError("snapshot requires both bids and asks")
            bids, bid_changes = self._apply_side(old_bids, book.get("bids", []), depth, "bid")
            asks, ask_changes = self._apply_side(old_asks, book.get("asks", []), depth, "ask")
            expected = book["checksum"]
            if type(expected) is not int or not 0 <= expected <= 0xFFFFFFFF:
                raise ValueError("missing or invalid unsigned checksum")
        except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation) as error:
            return self._invalidate(ts, "gap", f"invalid feed message: {error}", "invalid_feed")

        actual = book_checksum(bids, asks)
        if actual != expected:
            return self._invalidate(ts, "mismatch", f"exchange CRC32 {expected}, local CRC32 {actual}")
        if bids and asks and bids[0][0] >= asks[0][0]:
            return self._invalidate(ts, "gap", "invalid feed message: locked or crossed BTC/USD book",
                                    "invalid_feed")
        if kind == "snapshot":
            self.segment += 1
            self.depth = depth
        self.bids, self.asks, self.synced = bids, asks, True
        return Frame(ts, self.segment, kind, bids, asks, bid_changes + ask_changes, actual)


def read_records(path: str | Path) -> Iterator[dict]:
    """Read wire order and surface missing rows in locally numbered recordings.

    Legacy archives have no capture_seq. A forward jump inserts a coverage
    break before the surviving message, which might itself be a fresh snapshot.
    """
    path = Path(path)
    opener = gzip.open if path.suffix == ".gz" else open
    numbered = False
    expected_seq = 1
    with opener(path, "rt", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError("expected recording envelope")
                has_seq = "capture_seq" in record
                if line_no == 1:
                    numbered = has_seq
                if numbered != has_seq:
                    raise ValueError("capture_seq metadata changed within one recording")
                if numbered:
                    seq = record["capture_seq"]
                    if type(seq) is not int or seq < expected_seq:
                        raise ValueError(f"invalid capture_seq {seq!r}, expected {expected_seq} or later")
                    if seq > expected_seq:
                        clock, ts = _record_time(record)
                        field = "recv_ns" if clock == "receipt" else "event_ns"
                        gap = {"kind": "gap", "clock": clock, field: ts, "gap_code": "missing_records",
                               "reason": f"capture_seq expected {expected_seq}, received {seq}"}
                        if "source" in record:
                            gap["source"] = record["source"]
                        yield gap
                    expected_seq = seq + 1
            except ValueError as error:
                raise ValueError(f"{path}:{line_no}: {error}") from error
            yield record


def recording_clock(path: str | Path) -> str:
    """Read the first envelope's clock; Engine checks consistency across the file."""
    records = read_records(path)
    try:
        first = next(records, None)
        if first is None:
            raise ValueError(f"{path}: empty recording")
        return _record_time(first)[0]
    finally:
        records.close()


def iter_frames(path: str | Path, depth: int = 10) -> Iterator[Frame]:
    engine = Engine(depth)
    for record in read_records(path):
        frame = engine.feed(record)
        if frame is not None:
            yield frame


def fingerprint(frames: Iterable[Frame]) -> str:
    """Hash every accepted book, change, segment boundary and integrity event."""
    digest = hashlib.sha256()
    for frame in frames:
        values = (
            frame.ts_ns, frame.segment, frame.kind, frame.bids, frame.asks,
            [(c.side, c.price, c.before, c.after) for c in frame.changes],
            frame.checksum, frame.reason,
        )
        if frame.gap_code:
            values += (frame.gap_code,)
        digest.update(json.dumps(values, default=str, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()
