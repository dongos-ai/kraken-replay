"""Temporal and probability regressions, using integer nanosecond decision times."""
import json
import tempfile
import unittest
from bisect import bisect_right
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from kraken_replay.core import Frame, iter_frames
from kraken_replay.ml import (
    DAY, SECOND, Sample, collect, evaluate, features, input_manifest, iter_online_probabilities,
    load_model, main, metrics,
)


def book(ts, spread=1, segment=1, qty=1):
    bids = ((Decimal(100), Decimal(qty)), (Decimal(99), Decimal(1)))
    asks = ((Decimal(100 + spread), Decimal(1)), (Decimal(101 + spread), Decimal(1)))
    return Frame(ts, segment, "update", bids, asks)


class ArchiveTests(unittest.TestCase):
    def test_bundled_models_match_their_recorded_digests(self):
        results = Path(__file__).resolve().parents[1] / "results"
        for name in ("market-research.json", "scenario.json"):
            with self.subTest(report=name):
                report = json.loads((results / name).read_text(encoding="utf-8"))
                expected = report["model_artifact"]
                self.assertEqual(input_manifest(results / expected["filename"]), expected)


class LabelTests(unittest.TestCase):
    def test_streaming_labels_match_a_batch_asof_on_real_sessions(self):
        research = Path(__file__).resolve().parents[1] / "data" / "research"
        for filename in ("2026-08-30.ndjson.gz", "2026-10-04.ndjson.gz",
                         "2026-10-15.ndjson.gz", "2026-11-01.ndjson.gz"):
            with self.subTest(filename=filename):
                frames = list(iter_frames(research / filename))
                self.assertEqual({f.segment for f in frames}, {1})
                times = [f.ts_ns for f in frames]
                spread = [f.asks[0][0] - f.bids[0][0] for f in frames]
                oracle = []
                for time, initial in zip(times, spread):
                    deadline = time + 1_000_000_000
                    if deadline <= times[-1]:
                        endpoint = bisect_right(times, deadline) - 1
                        oracle.append((time, int(spread[endpoint] > initial)))
                rows, _ = collect(iter(frames))
                self.assertEqual([(r.ts_ns, r.y) for r in rows], oracle)

    def test_exact_endpoint_final_tie_and_stale_asof(self):
        frames = [book(0), book(200), book(SECOND, 1), book(SECOND, 2),
                  book(SECOND + 300, 1)]
        rows, _ = collect(frames)
        self.assertEqual([(0, 1), (200, 1)], [(r.ts_ns, r.y) for r in rows])
        # The market can widen and narrow within the interval; only the endpoint counts.
        rows, _ = collect([book(0), book(SECOND//2, 4), book(SECOND), book(SECOND+1, 5)])
        self.assertEqual([0], [r.y for r in rows])

    def test_gap_quarantine_new_segment_midnight_and_file_edges(self):
        for boundary in ("gap", "mismatch", "waiting"):
            with self.subTest(boundary=boundary):
                rows, _ = collect([book(0), Frame(SECOND//2, 1, boundary),
                                   book(2*SECOND, 3, segment=2), book(3*SECOND, 4, segment=2)])
                self.assertEqual([(2*SECOND, 1)], [(r.ts_ns, r.y) for r in rows])
        self.assertEqual([], collect([book(0), book(2*SECOND, segment=2)])[0])
        self.assertEqual([], collect([book(DAY-SECOND), book(DAY), book(DAY+1)])[0])
        self.assertEqual([], collect([book(0), book(SECOND-1)])[0])
        self.assertEqual([], collect([book(SECOND+1)])[0])
        self.assertEqual([], collect([book(0), Frame(2*SECOND, 1, "gap")])[0])
        self.assertEqual([], collect([book(0), book(SECOND), Frame(SECOND, 1, "gap")])[0])
        self.assertEqual([], collect([book(0), book(SECOND), book(SECOND, segment=2)])[0])

    def test_eof_preserves_exact_final_endpoint_and_ties(self):
        rows, _ = collect([book(0), book(SECOND, 1), book(SECOND, 3)])
        self.assertEqual([(r.ts_ns, r.y) for r in rows], [(0, 1)])

    def test_online_frequency_waits_for_strictly_mature_labels_and_resets(self):
        prefix = [book(0), book(SECOND, 1), book(SECOND, 3), book(SECOND+1, 4)]
        score = list(iter_online_probabilities(prefix))
        self.assertEqual([(p, n) for _, p, n in score], [(None, 0)]*3 + [(1., 1)])
        trace = list(iter_online_probabilities(prefix + [Frame(2*SECOND, 1, "mismatch"),
                                                         book(5*SECOND, segment=2)]))
        self.assertEqual(score, trace[:4])
        self.assertEqual((None, 0), trace[-1][1:])
        first = collect(prefix + [book(2*SECOND+1, 2)])[0]
        second = collect(prefix + [book(2*SECOND+1, 6)])[0]
        self.assertEqual(first[-1].x, second[-1].x)
        self.assertNotEqual(first[-1].y, second[-1].y)


class ModelTests(unittest.TestCase):
    def candidates(self):
        # Quantity differs by class, and the four mechanical UTC sessions do not overlap.
        rows = []
        for day in range(4):
            for i in range(30):
                y = i % 2
                frame = book(day*DAY + i*SECOND, qty=1+y*8)
                rows.append(Sample(frame.ts_ns, features(frame), y, None))
        return rows

    def test_later_entire_days_and_train_only_fits(self):
        rows = self.candidates()
        report, model = evaluate(rows, {0, 1, 2, 3}, 2, "synthetic")
        self.assertEqual(report["test_days"], ["1970-01-03", "1970-01-04"])
        self.assertEqual(report["test_examples"], 60)
        self.assertEqual((report["train_positives"], report["test_positives"]), (30, 30))
        self.assertEqual(report["held_out"]["frequency"]["brier"], .25)
        self.assertLess(report["held_out"]["logistic"]["brier"], .20)
        self.assertLess(report["held_out"]["boosted_tree"]["brier"], .20)
        self.assertEqual(model.predict(book(DAY+1)), {})
        self.assertEqual(model.predict(Frame(3*DAY, 2, "gap")), {})
        predicted = model.predict(book(2*DAY))
        self.assertEqual(set(predicted), {"frequency", "logistic", "boosted_tree"})
        changed = [replace(r, y=1-r.y) if r.ts_ns >= 2*DAY else r for r in rows]
        _, model2 = evaluate(changed, {0, 1, 2, 3}, 2, "synthetic")
        self.assertEqual(model, model2)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.json"
            model.save(path)
            self.assertEqual(load_model(path).predict(book(2*DAY)), predicted)
            self.assertEqual(load_model(path).provenance, "synthetic")
            self.assertEqual(load_model(path).clock, "receipt")

    def test_exchange_clock_requires_matching_input_at_inference(self):
        report, model = evaluate(self.candidates(), set(range(4)), clock="exchange")
        self.assertEqual(report["clock"], "exchange")
        self.assertEqual(model.predict(book(3*DAY)), {})
        self.assertEqual(model.predict(book(3*DAY), clock="receipt"), {})
        self.assertIn("boosted_tree", model.predict(book(3*DAY), clock="exchange"))

    def test_daily_slices_reproduce_pooled_brier_and_zero_comparator(self):
        rows = [r for r in self.candidates() if r.ts_ns != 2*DAY]
        report, model = evaluate(rows, {0, 1, 2, 3, 4}, holdout_days=3)
        slices = report["held_out_by_day"]
        self.assertEqual(list(slices), ["1970-01-03", "1970-01-04", "1970-01-05"])
        self.assertEqual([(s["examples"], s["positives"]) for s in slices.values()],
                         [(29, 15), (30, 15), (0, 0)])
        self.assertEqual(report["constant_zero_brier"], 30/59)
        first = slices["1970-01-03"]
        self.assertEqual(first["constant_zero_brier"], 15/29)
        self.assertIsNone(slices["1970-01-05"]["constant_zero_brier"])
        for name, aggregate in report["held_out"].items():
            self.assertAlmostEqual(aggregate["brier"], sum(
                s["models"][name]["brier"] * s["examples"] for s in slices.values() if s["examples"]
            ) / 59)
            expected = [model.probabilities(r.x)[name] for r in rows if r.ts_ns // DAY == 2]
            self.assertAlmostEqual(first["models"][name]["mean_probability"], sum(expected)/len(expected))

    def test_ml_cli_protects_inputs_and_refuses_stale_model_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            recording = Path(tmp) / "interrupted.ndjson"
            raw = b'{"kind":"gap","recv_ns":2500000000,"reason":"socket closed"}\n'
            recording.write_bytes(raw)
            report, artifact = Path(tmp) / "report.json", Path(tmp) / "model.json"
            artifact.write_bytes(b"previous training run")
            for args in ([str(recording), "--report", str(recording)],
                         [str(recording), "--model", str(artifact), "--report", str(artifact)]):
                with self.subTest(args=args), redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                    main(args)
            self.assertEqual(recording.read_bytes(), raw)
            with redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(SystemExit):
                main([str(recording), "--report", str(report), "--model", str(artifact)])
            self.assertFalse(json.loads(report.read_text())["model_written"])
            self.assertEqual(artifact.read_bytes(), b"previous training run")

    def test_non_overlapping_slice_keeps_first_eligible_quote_and_exact_one_second_deadlines(self):
        train = self.candidates()[:30]
        origins = [(10, 0), (10, 1), (SECOND, 1), (SECOND + 10, 1), (SECOND + 20, 0)]
        test = [Sample(DAY + t, features(book(t)), y, None) for t, y in origins]
        report, _ = evaluate(train + test, {0, 1})
        self.assertEqual(report["test_examples"], 5)
        sampled = report["non_overlapping_holdout"]
        self.assertEqual((sampled["examples"], sampled["positives"]), (2, 1))
        self.assertEqual(sampled["constant_zero_brier"], .5)
        self.assertEqual(sampled["models"]["frequency"]["brier"], .25)

    def test_report_rejects_a_hardlink_to_raw_input_without_replacing_either_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            recording, alias = Path(tmp)/"raw.ndjson", Path(tmp)/"report.json"
            original = b'{"kind":"gap","recv_ns":2500000000,"reason":"disconnected"}\n'
            recording.write_bytes(original)
            try:
                alias.hardlink_to(recording)
                identity = nullcontext()
            except (PermissionError, NotImplementedError):
                # Restricted filesystems prohibit link creation. Preserve the same-file
                # result from the OS and exercise the CLI's output handling unchanged.
                alias.write_bytes(original)
                identity = patch.object(Path, "samefile", return_value=True)
            errors = StringIO()
            with identity, redirect_stdout(StringIO()), redirect_stderr(errors), self.assertRaises(SystemExit):
                main([str(recording), "--report", str(alias)])
            self.assertIn("distinct", errors.getvalue())
            self.assertEqual(alias.read_bytes(), original)
            self.assertEqual(recording.read_bytes(), original)

    def test_model_write_failure_preserves_previous_artifact_and_cleans_staging_file(self):
        _, model = evaluate(self.candidates(), set(range(4)))
        with tempfile.TemporaryDirectory() as tmp:
            artifact = Path(tmp) / "previous.json"
            artifact.write_bytes(b"previous model bytes")
            with patch.object(Path, "replace", side_effect=OSError("commit interrupted")):
                with self.assertRaisesRegex(OSError, "commit interrupted"):
                    model.save(artifact)
            self.assertEqual(artifact.read_bytes(), b"previous model bytes")
            self.assertEqual(list(Path(tmp).iterdir()), [artifact])

    def test_cli_rejects_duplicate_recording_bytes_under_different_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = [Path(tmp)/name for name in ("a.ndjson", "copy.ndjson")]
            for path in files:
                path.write_text('{"kind":"gap","recv_ns":2500000000,"reason":"socket closed"}\n')
            errors = StringIO()
            with redirect_stderr(errors), redirect_stdout(StringIO()), self.assertRaises(SystemExit):
                main(list(map(str, files)))
            self.assertIn("identical recording bytes", errors.getvalue())

    def test_model_training_support_survives_export_and_legacy_load(self):
        rows = self.candidates()
        # The held-out day's changed labels must never enter the model's support counts.
        rows = [replace(r, y=0) if r.ts_ns >= 3*DAY else r for r in rows]
        _, model = evaluate(rows, set(range(4)), clock="exchange")
        self.assertEqual((model.training_support, model.training_positives), (90, 45))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "model.json"
            model.save(path)
            loaded = load_model(path)
            self.assertEqual((loaded.training_support, loaded.training_positives), (90, 45))
            legacy = json.loads(path.read_text(encoding="utf-8"))
            del legacy["training_support"], legacy["training_positives"]
            path.write_text(json.dumps(legacy), encoding="utf-8")
            old = load_model(path)
            self.assertEqual((old.training_support, old.training_positives), (None, None))
            self.assertEqual(old.predict(book(3*DAY), clock="exchange"),
                             model.predict(book(3*DAY), clock="exchange"))

    def test_no_fallback_single_day_or_empty_holdout(self):
        rows = self.candidates()[:30]
        for days in ({0}, {0, 1}):
            report, model = evaluate(rows, days)
            self.assertIsNone(model)
            self.assertFalse(report["held_out"])
            self.assertIn("preliminary", report["status"])

    def test_degenerate_training_class_only_reports_frequency(self):
        rows = [replace(r, y=0) for r in self.candidates()]
        report, _ = evaluate(rows, {0, 1, 2, 3})
        self.assertEqual(set(report["held_out"]), {"frequency"})
        self.assertIn("one training class", report["status"])

    def test_sparse_market_holdout_and_input_identity(self):
        rows = [replace(r, y=0) if r.ts_ns >= 3*DAY else r for r in self.candidates()]
        report, _ = evaluate(rows, {0, 1, 2, 3})
        self.assertEqual((report["train_positives"], report["test_positives"]), (45, 0))
        self.assertIn("preliminary", report["status"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "example.ndjson"
            path.write_bytes(b"abc")
            self.assertEqual(input_manifest(path), {"filename": path.name,
                "sha256": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"})

    def test_calibration_70_percent_bin_boundaries_and_brier(self):
        report = metrics([(.65, 1), (.7, 0), (.75, 1), (1., 1)])
        band = report["near_70"]
        self.assertEqual(band["n"], 2)
        self.assertEqual(band["positives"], 1)
        self.assertEqual(band["observed_frequency"], .5)
        self.assertAlmostEqual(band["mean_probability"], .675)
        self.assertAlmostEqual(report["brier"], (.35**2+.7**2+.25**2)/4)
        self.assertEqual(sum(b["n"] for b in report["reliability"]), 4)
        self.assertIsNone(metrics([(0., 0)])["near_70"]["observed_frequency"])
