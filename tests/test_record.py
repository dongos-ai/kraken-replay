import io
import json
import unittest
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from kraken_replay.core import Engine
from kraken_replay.record import SUBSCRIBE, capture, main


def book(kind, checksum, bids, asks):
    return json.dumps({"channel": "book", "type": kind, "data": [{
        "symbol": "BTC/USD", "bids": bids, "asks": asks, "checksum": checksum,
    }]}, indent=1)


INITIAL = book("snapshot", 2721176021, [{"price": "100.0", "qty": "1"}],
               [{"price": "101.0", "qty": "1"}])
NEW_ASK = [{"price": "101.0", "qty": 0}, {"price": "102.0", "qty": "1"}]
# Exchange moves the bid's quantity from 1 to 2 before it replaces the best ask.
# Dropping the bid change makes the checksum of the subsequent ask update fail.
AFTER_DROP = book("update", 3048705932, [], NEW_ASK)
FRESH = book("snapshot", 3048705932, [{"price": "100.0", "qty": "2"}], [NEW_ASK[1]])
UNCHANGED = book("update", 3048705932, [], [])


class FakeFeed:
    def __init__(self, sessions):
        self.sessions = iter(sessions)
        self.now = 0.0
        self.subscriptions = []
        self.closed = 0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    @contextmanager
    def connect(self, timeout):
        self.messages = iter(next(self.sessions))
        try:
            yield self
        finally:
            self.closed += 1

    def send(self, text):
        self.subscriptions.append(text)

    def recv(self, timeout):
        item = next(self.messages, None)
        if item is None:
            self.now += timeout
            raise TimeoutError
        self.now += 0.01
        if isinstance(item, Exception):
            raise item
        return item

    def record(self, duration, idle_timeout=5):
        stream = io.StringIO()
        counts = capture(stream, duration, idle_timeout, open_socket=self.connect,
                         clock=self.clock, sleep=self.sleep)
        return counts, [json.loads(line) for line in stream.getvalue().splitlines()]


class RecorderTests(unittest.TestCase):
    def test_missing_update_opens_new_socket_and_persists_unmodified_raw(self):
        # The post-failure update on the old socket must never be read.
        feed = FakeFeed([[INITIAL, AFTER_DROP, UNCHANGED], [FRESH, UNCHANGED]])
        counts, records = feed.record(2)
        self.assertEqual((counts.raw, counts.snapshots, counts.updates, counts.gaps), (4, 2, 1, 1))
        self.assertEqual(feed.subscriptions, [SUBSCRIBE, SUBSCRIBE])
        self.assertEqual(feed.closed, 2)
        self.assertTrue(json.loads(SUBSCRIBE)["params"]["snapshot"])
        self.assertEqual([r["raw"] for r in records if r["kind"] == "raw"],
                         [INITIAL, AFTER_DROP, FRESH, UNCHANGED])
        engine = Engine()
        events = [engine.feed(record) for record in records]
        self.assertEqual([event.kind for event in events], ["snapshot", "mismatch", "gap", "snapshot", "update"])
        self.assertGreater(events[-1].segment, events[0].segment)

    def test_idle_connection_marks_gap_and_subscribes_again(self):
        feed = FakeFeed([[INITIAL], [FRESH]])
        counts, records = feed.record(2.5, idle_timeout=1.0)
        self.assertEqual((counts.snapshots, counts.gaps), (2, 1))
        self.assertIn("timeout", next(record["reason"] for record in records if record["kind"] == "gap"))

    def test_connection_loss_before_first_snapshot_persists_gap(self):
        feed = FakeFeed([[ConnectionResetError("connection reset")], [FRESH]])
        _, records = feed.record(2)
        self.assertEqual(records[0]["reason"], "connection reset")
        self.assertEqual(records[1]["source"], "Kraken public WebSocket v2 (local recording)")

    def test_new_captures_number_every_raw_message_and_gap_across_reconnect(self):
        heartbeat = '{"channel":"heartbeat"}'
        feed = FakeFeed([[ConnectionResetError("connection reset")], [heartbeat, FRESH, UNCHANGED]])
        _, records = feed.record(2)
        self.assertEqual([r.get("capture_seq") for r in records], [1, 2, 3, 4])
        self.assertEqual(records[0]["source"], "Kraken public WebSocket v2 (local recording)")
        self.assertEqual(records[1]["raw"], heartbeat)

    def test_disk_error_is_fatal_instead_of_recording_a_network_gap(self):
        class FullDisk(io.StringIO):
            def flush(self):
                raise OSError("disk full")

        feed = FakeFeed([[INITIAL]])
        with self.assertRaisesRegex(RuntimeError, "cannot persist recording"):
            capture(FullDisk(), 3, open_socket=feed.connect, clock=feed.clock, sleep=feed.sleep)
        self.assertEqual(feed.closed, 1)

    def test_reconnect_latency_uses_monotonic_elapsed_time_and_one_utc_anchor(self):
        feed = FakeFeed([[INITIAL, ConnectionResetError("connection reset")], [FRESH]])
        utc_origin = 1_800_000_000_000_000_000
        # A backwards correction to system UTC during a run must never distort
        # a one-second horizon or make the next arrival precede its predecessor.
        with patch("kraken_replay.record.time.time_ns", side_effect=[utc_origin, utc_origin - 5_000_000_000]) as wall:
            with patch("kraken_replay.record.time.monotonic_ns", side_effect=lambda: round(feed.now * 1e9)):
                _, rows = feed.record(2)
        wall.assert_called_once_with()
        self.assertEqual([r["recv_ns"] - utc_origin for r in rows],
                         [10_000_000, 20_000_000, 1_030_000_000])

    def test_recorder_refuses_to_overwrite_existing_capture(self):
        with TemporaryDirectory() as directory:
            saved = Path(directory, "capture.ndjson")
            saved.write_text("existing", encoding="utf-8")
            self.assertEqual(main([str(saved), "--seconds", "1"]), 1)
            self.assertEqual(saved.read_text(encoding="utf-8"), "existing")
