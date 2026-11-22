import json
import tempfile
import unittest
from itertools import islice
from pathlib import Path
from unittest.mock import patch

from kraken_replay.core import read_records
from kraken_replay.demo import Session
from kraken_replay.export import export


SCENARIO = Path(__file__).resolve().parents[1] / "data" / "scenario.ndjson.gz"


class ViewerTests(unittest.TestCase):
    def test_export_refuses_hardlink_to_model_and_preserves_previous_demo_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "capture.ndjson"
            first = next(read_records(SCENARIO))
            source.write_text(json.dumps(first), encoding="utf-8")
            model = root / "model.json"
            model.write_text("existing model contents", encoding="utf-8")
            alias = root / "model-alias.html"
            with self.assertRaisesRegex(ValueError, "distinct"):
                export(source, model, model)
            try:
                alias.hardlink_to(model)
            except (OSError, NotImplementedError):
                pass  # Some sandboxed filesystems prohibit creating hard links.
            else:
                with self.assertRaisesRegex(ValueError, "distinct"):
                    export(source, alias, model)
            self.assertEqual(model.read_text(encoding="utf-8"), "existing model contents")
            target = root / "demo.html"
            target.write_text("working demo", encoding="utf-8")
            files_before = set(root.iterdir())
            with patch.object(Path, "replace", side_effect=OSError("simulated replace failure")):
                with self.assertRaisesRegex(OSError, "simulated replace"):
                    export(source, target)
            self.assertEqual(target.read_text(encoding="utf-8"), "working demo")
            self.assertEqual(set(root.iterdir()), files_before)

    def test_cursor_statistics_stop_at_deadlines_and_restart_after_a_gap(self):
        records = list(islice(read_records(SCENARIO), 6))
        start = records[0]["recv_ns"]
        for row, ms in zip(records, (0, 250, 400, 1000, 1800, 2000)):
            row["recv_ns"] = start + ms * 1_000_000
        records += [{"kind": "gap", "recv_ns": start + 2_500_000_000, "reason": "disconnected"},
                    dict(records[0], recv_ns=start + 4_000_000_000)]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sparse.ndjson"
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            viewer = Session(path, Path(tmp) / "index.sqlite")
            rows = json.loads(viewer.page(0, len(records)))
            self.assertEqual(rows[3]["support"], 0)  # Exact deadline still open for timestamp ties.
            self.assertEqual([int(ns) - start for ns, _ in rows[4]["maturities"]],
                             [1_000_000_000, 1_250_000_000, 1_400_000_000])
            self.assertEqual(rows[4]["wider"], sum(y for _, y in rows[4]["maturities"]))
            self.assertEqual(rows[4]["coverage"], rows[3]["coverage"])
            self.assertIsNone(rows[6]["coverage"])
            self.assertNotEqual(rows[7]["coverage"], rows[5]["coverage"])
            self.assertEqual(rows[7]["maturities"], [])

    @patch("kraken_replay.demo.load_model")
    def test_landing_leaves_a_next_frame_on_market_and_synthetic_recordings(self, load):
        records = list(islice(read_records(SCENARIO), 5))
        # Best match to 70% lies at EOF. An opening frame must still permit stepping.
        scores = dict(zip((r["recv_ns"] for r in records), (None, .10, .30, .60, .70)))
        model = load.return_value
        model.clock = "receipt"
        model.last_training_day = 0
        model.training_support, model.training_positives = 100, 25
        model.predict.side_effect = lambda f, clock: {"logistic": scores[f.ts_ns]} if scores[f.ts_ns] else {}
        with tempfile.TemporaryDirectory() as tmp:
            for source, expected in (("market", 1), ("synthetic", 3)):
                with self.subTest(source=source):
                    path = Path(tmp) / (source + ".ndjson")
                    path.write_text("\n".join(json.dumps(dict(r, source=source)) for r in records),
                                    encoding="utf-8")
                    model.provenance = source
                    viewer = Session(path, Path(tmp) / (source + ".sqlite"), "model.json")
                    self.assertEqual(viewer.info["initial"], expected)
                    self.assertEqual(len(json.loads(viewer.page(expected, 2))), 2)

    def test_asof_ties_exact_decimals_and_empty_book_during_gap(self):
        records = list(islice(read_records(SCENARIO), 3))
        t = records[0]["recv_ns"]
        records[1]["recv_ns"] = records[2]["recv_ns"] = t + 1
        records.append({"kind": "gap", "recv_ns": t + 5, "reason": "disconnected"})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "renamed.ndjson"
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
            viewer = Session(path, Path(tmp) / "index.sqlite")
            self.assertTrue(viewer.info["synthetic"])
            self.assertEqual(viewer.info["clock"], "receipt")
            self.assertEqual([viewer.seek(t + n) for n in (0, 1, 4, 5)], [0, 2, 2, 3])
            book, gap = json.loads(viewer.page(2, 2))
            self.assertEqual(book["ns"], str(t + 1))
            self.assertIsInstance(book["bids"][0][0], str)
            self.assertTrue(book["changes"])
            self.assertEqual(gap["reason"], "disconnected")
            self.assertEqual([gap[key] for key in ("bids", "asks", "changes")], [[], [], []])
            self.assertIsNone(gap["probabilities"]["online"])

    @patch("kraken_replay.demo.load_model")
    def test_model_provenance_and_time_basis_are_checked_before_replay(self, load):
        bundle = load.return_value
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "index.sqlite"
            bundle.provenance = "market"
            with self.assertRaisesRegex(ValueError, "provenance"):
                Session(SCENARIO, db, "model.json")
            bundle.provenance, bundle.clock = "synthetic", "exchange"
            with self.assertRaisesRegex(ValueError, "time bases"):
                Session(SCENARIO, db, "model.json")


if __name__ == "__main__":
    unittest.main()
