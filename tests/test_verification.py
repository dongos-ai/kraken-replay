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

    def test_archived_fault_drill_uses_a_real_later_snapshot(self):
        from kraken_replay.drill import run_drill
        result = run_drill(DATA / "2026-08-30.ndjson.gz", DATA / "2026-10-04.ndjson.gz", 5)
        self.assertEqual(result["dropped"]["changes"], [
            dict(side="ask", price="78060.0", before="6.49112032", after="6.45914992")
        ])
        self.assertEqual(result["detected"]["record"], 6)
        self.assertEqual(result["withheld_updates"], 4847)
        self.assertTrue(result["ok"])
        self.assertEqual(result["recovery"]["verified_frames"], 296)
        self.assertEqual(result["recovery"]["recovered_sha256"], result["recovery"]["fresh_sha256"])

    def test_deep_update_can_be_invisible_to_exchange_crc(self):
        from kraken_replay.drill import run_drill
        result = run_drill(DATA / "2026-08-30.ndjson.gz", DATA / "2026-10-04.ndjson.gz", 2)
        self.assertIsNone(result["detected"])
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
