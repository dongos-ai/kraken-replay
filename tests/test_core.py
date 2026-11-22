import gzip
import json
import random
import tempfile
import unittest
import zlib
from dataclasses import replace
from decimal import Decimal
from itertools import islice
from pathlib import Path

from kraken_replay.core import Change, Engine, fingerprint, iter_frames, read_records, recording_clock


def record(ts, kind, bids, asks, checksum):
    # Price/quantity literals go onto the wire as JSON numbers, including scale.
    def levels(pairs):
        return "[" + ",".join('{"price":%s,"qty":%s}' % level for level in pairs) + "]"

    raw = (
        '{"channel":"book","type":"%s","data":[{"symbol":"BTC/USD",'
        '"bids":%s,"asks":%s,"checksum":%d}]}'
        % (kind, levels(bids), levels(asks), checksum)
    )
    return {"kind": "raw", "recv_ns": ts, "raw": raw}


def crc(text):
    return zlib.crc32(text.encode("ascii"))


# Official reference snapshot, independent oracle 3310070434.
# https://docs.kraken.com/exchange/guides/websockets/book-checksum-v2
KRAKEN_BIDS = [
    ("45283.5", "0.10000000"), ("45283.4", "1.54582015"),
    ("45282.1", "0.10000000"), ("45281.0", "0.10000000"),
    ("45280.3", "1.54592586"), ("45279.0", "0.07990000"),
    ("45277.6", "0.03310103"), ("45277.5", "0.30000000"),
    ("45277.3", "1.54602737"), ("45276.6", "0.15445238"),
]
KRAKEN_ASKS = [
    ("45285.2", "0.00100000"), ("45286.4", "1.54571953"),
    ("45286.6", "1.54571109"), ("45289.6", "1.54560911"),
    ("45290.2", "0.15890660"), ("45291.8", "1.54553491"),
    ("45294.7", "0.04454749"), ("45296.1", "0.35380000"),
    ("45297.5", "0.09945542"), ("45299.5", "0.18772827"),
]


def recovery_sequence():
    # Individually specified CRC strings: ask price/qty, then bid price/qty.
    return [
        record(0, "snapshot", [(100, 3)], [(101, 4)], crc("10141003")),
        record(1, "update", [(100, 9)], [], crc("10141009")),
        record(2, "update", [], [(101, 8)], crc("10181009")),
        record(3, "update", [], [(101, 5)], crc("10151009")),
        record(4, "snapshot", [(100, 2)], [(102, 7)], crc("10271002")),
        record(5, "update", [(100, 1)], [], crc("10271001")),
    ]


class CoreTests(unittest.TestCase):
    def test_seeded_integer_oracle_matches_every_decimal_state_and_change(self):
        # The oracle uses integer price ticks / quantity units, sorts and compares
        # the full maps each time, and never calls the production CRC or diff.
        rng = random.Random(83629)
        engine = Engine(depth=25)
        book = {"bid": {}, "ask": {}}
        sign = {"bid": -1, "ask": 1}

        def price(ticks):
            return f"{ticks // 10}.{ticks % 10}"

        def qty(units):
            return f"{units // 10**8}.{units % 10**8:08d}"

        def ranked(side):
            return sorted(book[side].items(), reverse=side == "bid")

        for i in range(350):
            snapshot = i % 125 == 0
            if snapshot:
                book = {"bid": {}, "ask": {}}
            diffs, wire, expected = [], {}, {}
            for side in book:
                old = book[side].copy()
                steps = []
                midpoint = 650_000
                for k in range(25 if snapshot else rng.randrange(9)):
                    if snapshot:
                        tick = midpoint + sign[side] * (1 + k)
                    elif steps and rng.random() < .4:
                        tick = steps[-1][0]
                    else:
                        tick = midpoint + sign[side] * rng.randint(1, 75)
                    units = 0 if not snapshot and rng.random() < .35 else rng.randint(1, 10**9)
                    steps.append((tick, units))
                    if units:
                        book[side][tick] = units
                    else:
                        book[side].pop(tick, None)
                book[side] = dict(ranked(side)[:25])
                for tick in sorted(old.keys() | book[side].keys(), reverse=side == "bid"):
                    before, after = old.get(tick), book[side].get(tick)
                    if before != after:
                        diffs.append((side, price(tick), qty(before) if before else None,
                                      qty(after) if after else None))
                wire[side] = [(price(tick), qty(units)) for tick, units in steps]
                expected[side] = [(price(tick), qty(units)) for tick, units in ranked(side)]
            parts = []
            for side in ("ask", "bid"):
                for tick, units in ranked(side)[:10]:
                    # BTC/USD has 1 and 8 decimal places here. The exact input
                    # digits after removing decimal points and leading zeroes
                    # are the (positive) integer tick and quantity-unit values.
                    parts.extend((str(tick), str(units)))
            crc32 = crc("".join(parts))
            # Adjacent records sometimes share a timestamp. Wire order prevails.
            row = record(i // 3, "snapshot" if snapshot else "update", wire["bid"], wire["ask"], crc32)
            frame = engine.feed(row)
            with self.subTest(i=i):
                self.assertEqual(frame.checksum, crc32)
                for side, levels in (("bid", frame.bids), ("ask", frame.asks)):
                    self.assertEqual([(format(p, "f"), format(q, "f")) for p, q in levels], expected[side])
                actual = [(c.side, format(c.price, "f"), format(c.before, "f") if c.before else None,
                           format(c.after, "f") if c.after else None) for c in frame.changes]
                self.assertEqual(actual, diffs)

    def test_capture_ordinals_detect_loss_below_exchange_checksum_depth(self):
        bids = [(p, 1) for p in range(100, 89, -1)]
        visible = "".join(f"{p}{q}" for p, q in bids[:10])
        old_crc, new_crc = crc("2001" + visible), crc("2002" + visible)
        source = [
            record(0, "snapshot", bids, [(200, 1)], old_crc),
            record(1, "update", [(90, 9)], [], old_crc),
            record(2, "update", [], [(200, 2)], new_crc),
            record(3, "snapshot", bids[:10] + [(90, 9)], [(200, 2)], new_crc),
        ]
        source = [dict(row, depth=25, capture_seq=i) for i, row in enumerate(source, 1)]
        # Both branches pass the venue CRC after the top ask changes. The
        # unseen eleventh bid is wrong if the second raw record disappeared.
        blind = Engine()
        ignored = [blind.feed(r) for r in (source[0], source[2])]
        self.assertEqual(ignored[-1].bids[-1], (90, 1))
        self.assertEqual(ignored[-1].checksum, new_crc)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "dropped.ndjson")
            path.write_text("".join(json.dumps(r) + "\n" for r in (source[0], *source[2:])),
                            encoding="utf-8")
            frames = list(iter_frames(path))
        self.assertEqual([f.kind for f in frames], ["snapshot", "gap", "snapshot"])
        self.assertIn("capture_seq", frames[1].reason)
        self.assertEqual(frames[1].bids, ())
        self.assertEqual(frames[-1].bids[-1], (90, 9))
        self.assertEqual(frames[-1].segment, 2)

    def test_capture_ordinals_fail_closed_on_missing_duplicate_or_reordered_metadata(self):
        base = recovery_sequence()
        malformed = (
            [dict(base[0], capture_seq=1), base[1]],
            [dict(base[0], capture_seq=1), dict(base[1], capture_seq=1)],
            [base[0], dict(base[1], capture_seq=2)],
            [dict(base[0], capture_seq=True)],
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "bad.ndjson")
            for rows in malformed:
                with self.subTest(rows=rows):
                    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                    with self.assertRaisesRegex(ValueError, "capture_seq"):
                        list(read_records(path))

    def test_locked_or_crossed_crc_valid_book_is_quarantined_at_message_boundary(self):
        for ask in (100, 99):
            with self.subTest(ask=ask):
                engine = Engine()
                engine.feed(recovery_sequence()[0])
                bad = record(1, "update", [], [(101, 0), (ask, 4)], crc(f"{ask}41003"))
                frame = engine.feed(bad)
                self.assertEqual(frame.kind, "gap")
                self.assertIn("locked or crossed", frame.reason)
                self.assertEqual((frame.bids, frame.asks), ((), ()))
                self.assertIsNone(engine.feed(recovery_sequence()[2]))
                self.assertEqual(engine.feed(recovery_sequence()[4]).kind, "snapshot")

    def test_structurally_invalid_book_cannot_verify_as_empty_or_numeric_boolean(self):
        sample = record(0, "snapshot", [(1, 1)], [], crc("11"))
        for old, new in (('"price":1', '"price":true'), ('"qty":1', '"qty":true'),
                         ('"asks":[]', '"asks":null'), ('"asks":[],', '')):
            with self.subTest(new=new):
                row = dict(sample, raw=sample["raw"].replace(old, new))
                self.assertEqual(Engine().feed(row).kind, "gap")
        # Explicitly empty ladders can occur. They are valid exchange states
        # with no two-sided quote and no spread.
        self.assertEqual(Engine().feed(sample).bids, ((1, 1),))

    def test_official_snapshot_and_decimal_precision(self):
        frame = Engine().feed(record(0, "snapshot", KRAKEN_BIDS, KRAKEN_ASKS, 3310070434))
        self.assertEqual(frame.kind, "snapshot")
        self.assertEqual(frame.checksum, 3310070434)
        self.assertEqual(str(frame.bids[0][1]), "0.10000000")
        self.assertEqual(str(frame.asks[0][1]), "0.00100000")
        self.assertIsInstance(frame.asks[0][0], Decimal)

    def test_dropped_checksum_changing_update_quarantine_and_fresh_snapshot(self):
        rows = recovery_sequence()
        clean = Engine()
        baseline = [clean.feed(row) for row in rows]
        self.assertEqual([f.kind for f in baseline], [
            "snapshot", "update", "update", "update", "snapshot", "update"
        ])
        self.assertNotEqual(baseline[0].checksum, baseline[1].checksum)
        self.assertEqual(baseline[1].changes, (Change("bid", Decimal(100), Decimal(3), Decimal(9)),))

        damaged = Engine()
        start, mismatch, suppressed, recovery, next_update = [
            damaged.feed(row) for row in rows[:1] + rows[2:]
        ]
        self.assertEqual(mismatch.kind, "mismatch")
        self.assertIn(str(crc("10181003")), mismatch.reason)
        self.assertEqual((mismatch.bids, mismatch.asks, mismatch.changes), ((), (), ()))
        self.assertIsNone(suppressed)
        self.assertGreater(recovery.segment, start.segment)
        self.assertEqual([recovery, next_update], baseline[-2:])

    def test_whole_message_then_depth_trim_and_deletion_diff(self):
        engine = Engine()
        ten = [(i, 1) for i in range(100, 90, -1)]

        def bid_crc(pairs):
            return crc("2001" + "".join(f"{price}{qty}" for price, qty in pairs))

        engine.feed(record(0, "snapshot", ten, [(200, 1)], bid_crc(ten)))
        # Temporary eleventh level disappears in the same wire message.
        frame = engine.feed(record(1, "update", [(101, 3), (101, 0)], [], bid_crc(ten)))
        self.assertEqual(frame.changes, ())
        new = [(101, 2)] + ten[:-1]
        frame = engine.feed(record(2, "update", [(101, 7), (101, 2)], [], bid_crc(new)))
        self.assertEqual(frame.changes, (Change("bid", 101, None, 2), Change("bid", 91, 1, None)))
        self.assertEqual(frame.bids, tuple(new))
        frame = engine.feed(record(3, "update", [(101, 0)], [], bid_crc(ten[:-1])))
        self.assertEqual(frame.bids, tuple(ten[:-1]))
        self.assertEqual(frame.changes, (Change("bid", 101, 2, None),))

    def test_archive_missing_best_ask_update_and_recovery(self):
        path = Path(__file__).resolve().parents[1] / "data" / "market.ndjson.gz"
        rows = list(islice(read_records(path), 10))
        pristine = Engine()
        clean = [pristine.feed(row) for row in rows]
        # The seventh raw envelope changes the top ask. The very next message
        # changes a different price and independently supplies the exchange CRC.
        self.assertEqual(clean[6].changes, (
            Change("ask", Decimal("78060.0"), Decimal("6.49112032"), Decimal("6.45914992")),
        ))
        self.assertNotEqual(clean[5].checksum, clean[6].checksum)
        self.assertEqual(clean[7].checksum, 2539274884)
        damaged = Engine()
        for row in rows[:6]:
            damaged.feed(row)
        mismatch = damaged.feed(rows[7])
        self.assertEqual(mismatch.kind, "mismatch")
        self.assertEqual(mismatch.reason, "exchange CRC32 2539274884, local CRC32 698118805")
        self.assertIsNone(damaged.feed(rows[8]))
        # The archive contains no reconnect. Emulate its response with the
        # independent clean book at row 8 and that row's actual exchange CRC.
        fresh = clean[8]
        snapshot = record(fresh.ts_ns, "snapshot", fresh.bids, fresh.asks, fresh.checksum)
        recovered = damaged.feed(dict(snapshot, depth=100))
        self.assertEqual(recovered.kind, "snapshot")
        self.assertEqual(recovered.segment, 2)
        self.assertEqual(damaged.feed(rows[9]), replace(clean[9], segment=2))

    def test_depth_metadata_only_changes_with_snapshot(self):
        engine = Engine()
        bids = [(i, 1) for i in range(100, 80, -1)]
        checksum = crc("2001" + "".join(f"{price}1" for price, _ in bids[:10]))
        start = record(0, "snapshot", bids, [(200, 1)], checksum)
        frame = engine.feed(dict(start, depth=100))
        self.assertEqual(len(frame.bids), 20)
        frame = engine.feed(dict(record(1, "update", [], [], checksum), depth=10))
        self.assertEqual(frame.kind, "gap")
        frame = engine.feed(dict(start, recv_ns=2))
        self.assertEqual(len(frame.bids), 10)
        self.assertEqual(frame.segment, 2)

    def test_equal_decimal_price_replaces_its_checksum_representation(self):
        engine = Engine()
        engine.feed(record(0, "snapshot", [("100.0", "2.00")], [(101, 4)], crc("10141000200")))
        # 100.00 is the same price; the exchange CRC preserves its wire scale.
        update = record(1, "update", [("100.00", "3e-5")], [], crc("1014100003"))
        frame = engine.feed(update)
        self.assertEqual(frame.kind, "update")
        self.assertEqual(len(frame.bids), 1)
        self.assertEqual(str(frame.bids[0][0]), "100.00")
        self.assertEqual(frame.changes, (Change("bid", Decimal("100.00"), Decimal("2.00"), Decimal("0.00003")),))

    def test_recorded_gap_and_bad_snapshot_invalidate_book(self):
        rows = recovery_sequence()
        engine = Engine()
        good = engine.feed(rows[0])
        gap = engine.feed({"kind": "gap", "recv_ns": 0, "reason": "disconnect"})
        self.assertEqual((gap.kind, gap.reason), ("gap", "disconnect"))
        self.assertIsNone(engine.feed(rows[1]))
        bad = engine.feed(record(2, "snapshot", [(100, 3)], [(101, 4)], 123))
        self.assertEqual(bad.kind, "mismatch")
        self.assertIsNone(engine.feed(rows[3]))
        self.assertEqual(engine.feed(rows[4]).segment, good.segment + 1)

    def test_controls_and_invalid_payload(self):
        engine = Engine()
        self.assertIsNone(engine.feed({"kind": "raw", "recv_ns": 0, "raw": '{"channel":"heartbeat"}'}))
        engine.feed(recovery_sequence()[0])
        damaged = engine.feed({"kind": "raw", "recv_ns": 1, "raw": '{"channel":'})
        self.assertEqual(damaged.kind, "gap")
        self.assertFalse(engine.synced)
        with self.assertRaisesRegex(ValueError, "nondecreasing"):
            engine.feed({"kind": "gap", "recv_ns": 0, "reason": "clock regressed"})

    def test_exchange_clock_uses_event_ns_and_rejects_time_basis_changes(self):
        start, delta = recovery_sequence()[:2]
        exchange = dict(start, clock="exchange", event_ns=123456789)
        del exchange["recv_ns"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "archive.ndjson"
            path.write_text(json.dumps(exchange) + "\n", encoding="utf-8")
            self.assertEqual(recording_clock(path), "exchange")
            self.assertEqual(next(iter_frames(path)).ts_ns, 123456789)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(delta) + "\n")
            with self.assertRaisesRegex(ValueError, "mixed recording clocks"):
                list(iter_frames(path))
        with self.assertRaisesRegex(ValueError, "event_ns"):
            Engine().feed(dict(start, clock="exchange"))
        with self.assertRaisesRegex(ValueError, "unknown recording clock"):
            Engine().feed(dict(start, clock="local"))

    def test_two_pass_fingerprints_cover_intermediate_states_and_diffs(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.ndjson.gz"
            rows = recovery_sequence()
            with gzip.open(path, "wt", encoding="utf-8") as stream:
                for row in rows:
                    stream.write(json.dumps(row) + "\n")
            self.assertEqual(list(read_records(path)), rows)
            first = list(iter_frames(path))
            self.assertEqual(fingerprint(first), fingerprint(iter_frames(path)))
            first[1] = replace(first[1], changes=())
            self.assertNotEqual(fingerprint(first), fingerprint(iter_frames(path)))


if __name__ == "__main__":
    unittest.main()
