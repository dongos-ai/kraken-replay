"""Record the public BTC/USD Level 2 socket to a new JSONL file."""

from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from .core import Engine

URL = "wss://ws.kraken.com/v2"
DEPTH = 10
SUBSCRIBE = json.dumps({
    "method": "subscribe",
    "params": {"channel": "book", "symbol": ["BTC/USD"], "depth": DEPTH, "snapshot": True},
})


@dataclass
class Counts:
    raw: int = 0
    snapshots: int = 0
    updates: int = 0
    gaps: int = 0


@contextmanager
def live_socket(open_timeout):
    try:
        from websockets.sync.client import connect
        from websockets.exceptions import WebSocketException
    except ImportError as error:
        raise RuntimeError("Recording requires websockets>=12. Install the live extra.") from error
    try:
        with connect(URL, open_timeout=open_timeout, close_timeout=1) as socket:
            yield socket
    except WebSocketException as error:
        raise ConnectionError(str(error)) from error


def _append(stream, record, counts):
    record["capture_seq"] = counts.raw + counts.gaps + 1
    if record["capture_seq"] == 1 or (record["kind"] == "raw" and counts.raw == 0):
        record["source"] = "Kraken public WebSocket v2 (local recording)"
    # A disk error must stop the recorder, even when it occurs inside a socket loop.
    try:
        stream.write(json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n")
        stream.flush()
    except OSError as error:
        raise RuntimeError(f"cannot persist recording: {error}") from error


def capture(stream, seconds, idle_timeout=5.0, *, open_socket=live_socket,
            clock=time.monotonic, sleep=time.sleep):
    """Subscribe again on any loss of continuity and only publish verified books.

    recv_ns is captured just after recv, on a monotonic clock anchored to Unix UTC
    at startup. The exact inbound text is flushed before parsing or verification.
    """
    if not all(math.isfinite(x) and x > 0 for x in (seconds, idle_timeout)):
        raise ValueError("duration and idle timeout must be positive finite seconds")
    start_tick = time.monotonic_ns()
    start_utc = time.time_ns()

    def stamp():
        return start_utc + (time.monotonic_ns() - start_tick)

    counts = Counts()
    engine = Engine(DEPTH)
    end = clock() + seconds
    backoff = 1.0
    while (remaining := end - clock()) > 0:
        try:
            with open_socket(min(10.0, remaining)) as socket:
                socket.send(SUBSCRIBE)
                snapshot_deadline = clock() + idle_timeout
                while (remaining := end - clock()) > 0:
                    timeout = min(remaining, idle_timeout)
                    if not engine.synced:
                        timeout = min(timeout, snapshot_deadline - clock())
                        if timeout <= 0:
                            raise ConnectionError("no verified snapshot before timeout")
                    try:
                        raw = socket.recv(timeout=timeout)
                        received_at = stamp()
                    except TimeoutError as error:
                        if clock() >= end:
                            return counts
                        raise ConnectionError("socket idle or snapshot timeout") from error
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8")
                    record = {"kind": "raw", "recv_ns": received_at, "depth": DEPTH, "raw": raw}
                    _append(stream, record, counts)
                    counts.raw += 1
                    frame = engine.feed(record)
                    if frame is None:
                        if not engine.synced:
                            message = json.loads(raw, parse_float=str)
                            if message.get("method") == "subscribe" and message.get("success") is False:
                                raise ConnectionError(f"subscription rejected: {message.get('error')}")
                    elif frame.kind == "snapshot":
                        counts.snapshots += 1
                        backoff = 1.0
                    elif frame.kind == "update":
                        counts.updates += 1
                    elif frame.kind in ("gap", "mismatch"):
                        raise ConnectionError(frame.reason)
        except (OSError, UnicodeError) as error:
            gap = {"kind": "gap", "recv_ns": stamp(), "depth": DEPTH, "reason": str(error)}
            _append(stream, gap, counts)
            engine.feed(gap)
            counts.gaps += 1
            sleep(min(backoff, max(0.0, end - clock())))
            backoff = min(30.0, 2 * backoff)
    return counts


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="new .ndjson or .ndjson.gz recording")
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument("--idle-timeout", type=float, default=5.0,
                        help="reconnect after this many seconds without data or an initial snapshot")
    args = parser.parse_args(argv)
    if not all(math.isfinite(x) and x > 0 for x in (args.seconds, args.idle_timeout)):
        parser.error("duration and idle timeout must be positive finite seconds")
    opener = gzip.open if args.path.suffix == ".gz" else open
    try:
        args.path.parent.mkdir(parents=True, exist_ok=True)
        with opener(args.path, "xt", encoding="utf-8", newline="\n") as stream:
            counts = capture(stream, args.seconds, args.idle_timeout)
    except (OSError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(asdict(counts)))
    if counts.snapshots == 0:
        print("No verified snapshot arrived. See gap records for connection details.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
