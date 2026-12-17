import json
import tempfile
import unittest
from itertools import islice
from pathlib import Path

from kraken_replay.core import read_records
from kraken_replay.verify import verify


DATA = Path(__file__).resolve().parents[1] / "data" / "research"


class VerificationTests(unittest.TestCase):
    def report(self, rows):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "capture.ndjson"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            return verify(path)

    def test_identical_passes_can_end_with_an_unresolved_gap(self):
        snapshot = next(read_records(DATA / "2026-08-30.ndjson.gz"))
        gap = dict(kind="gap", clock="exchange", event_ns=snapshot["event_ns"] + 1, reason="socket closed")
        result = self.report([snapshot, gap])
        self.assertTrue(result["identical"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["coverage"], "incomplete")

    def test_declared_gap_requires_new_snapshot_and_preserves_segment_history(self):
        first = next(read_records(DATA / "2026-08-30.ndjson.gz"))
        second = next(read_records(DATA / "2026-10-04.ndjson.gz"))
        gap = dict(kind="gap", clock="exchange", event_ns=first["event_ns"] + 1, reason="disconnect")
        result = self.report([first, gap, second])
        self.assertTrue(result["ok"])
        self.assertEqual(result["coverage"], "segmented")
        self.assertEqual(result["verified_segments"], 2)
        self.assertEqual(result["interruptions"], 1)

    def test_recovery_does_not_erase_an_integrity_failure(self):
        rows = list(islice(read_records(DATA / "2026-08-30.ndjson.gz"), 6))
        recovered = next(read_records(DATA / "2026-10-04.ndjson.gz"))
        for damaged in (rows[:4] + rows[5:], rows[:1] + [dict(rows[1], raw="invalid json")]):
            with self.subTest(damage=damaged[-1]["raw"][:12]):
                result = self.report([*damaged, recovered])
                self.assertTrue(result["identical"])
                self.assertFalse(result["ok"])
                self.assertEqual(result["coverage"], "segmented")
                self.assertEqual(result["integrity_failures"], 1)

    def test_published_examples_match_from_another_directory(self):
        import subprocess
        import sys
        script = DATA.parents[1] / "scripts" / "check_replay.py"
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-IS", str(script)], cwd=directory,
                                    capture_output=True, text=True, check=True)
        self.assertIn("4,853 verified frames", result.stdout)
        self.assertIn("4,847 updates", result.stdout)
        self.assertIn("Bid 26 is 78027.2 instead of 78026.8", result.stdout)

    def test_archived_fault_drill_uses_a_real_later_snapshot(self):
        from kraken_replay.drill import run_drill
        result = run_drill(DATA / "2026-08-30.ndjson.gz", DATA / "2026-10-04.ndjson.gz", 5)
        self.assertEqual(result["dropped"]["changes"], [
            dict(side="ask", price="78060.0", before="6.49112032", after="6.45914992")
        ])
        self.assertEqual(result["detected"]["record"], 6)
        self.assertEqual(result["undetected_divergence"]["published_frames"], 0)
        self.assertEqual(result["withheld_updates"], 4847)
        self.assertTrue(result["ok"])
        self.assertEqual(result["recovery"]["verified_frames"], 296)
        self.assertEqual(result["recovery"]["recovered_sha256"], result["recovery"]["fresh_sha256"])

    def test_deep_update_can_be_invisible_to_exchange_crc(self):
        from kraken_replay.drill import run_drill
        result = run_drill(DATA / "2026-08-30.ndjson.gz", DATA / "2026-10-04.ndjson.gz", 2)
        divergence = result["undetected_divergence"]
        self.assertEqual(divergence["published_frames"], 1)
        self.assertEqual(divergence["first_match_after"], 4)
        self.assertEqual(divergence["first"], {
            "record": 3, "checksum": 3560415443, "side": "bid", "rank": 26,
            "clean": {"price": "78026.8", "quantity": "0.74955800"},
            "damaged": {"price": "78027.2", "quantity": "0.03365823"},
        })
        self.assertIsNone(result["detected"])
        self.assertFalse(result["ok"])

    def test_first_difference_includes_a_missing_tail(self):
        from decimal import Decimal
        from dataclasses import replace
        from kraken_replay.core import Frame
        from kraken_replay.drill import _first_difference
        frame = Frame(1, 1, "update", asks=((Decimal("12.0"), Decimal("0.050")),))
        empty = replace(frame, asks=())
        self.assertEqual(_first_difference(frame, empty), {
            "side": "ask", "rank": 1, "clean": {"price": "12.0", "quantity": "0.050"},
            "damaged": None,
        })
        self.assertIsNone(_first_difference(frame, frame))


if __name__ == "__main__":
    unittest.main()
