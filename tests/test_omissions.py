"""The streaming experiment must agree with a fresh replay for each omission."""

import json
import tempfile
import unittest
from itertools import islice
from pathlib import Path

from kraken_replay.core import Engine, read_records
from kraken_replay.omissions import summarize, trials


ROOT = Path(__file__).resolve().parents[1]
CAPTURES = sorted((ROOT / "data" / "research").glob("*.ndjson.gz"))


class OmissionTests(unittest.TestCase):
    def test_every_outcome_against_fresh_prefix_replays(self):
        for capture in CAPTURES:
            records = list(islice(read_records(capture), 40))
            actual = list(trials(records))
            self.assertEqual(len(actual), len(records) - 2)
            for index, trial in enumerate(actual, 1):
                with self.subTest(source=capture.name, omitted=trial.omitted):
                    self.assertEqual((trial.omitted, trial.observed), (index + 1, index + 2))
                    reference, alternate = Engine(), Engine()
                    for j, row in enumerate(records[:index + 2]):
                        good = reference.feed(row)
                        if j != index:
                            damaged = alternate.feed(row)
                    if damaged.kind == "mismatch":
                        expected = "rejected"
                    else:
                        self.assertEqual(damaged.kind, "update")
                        same = good.asks == damaged.asks and good.bids == damaged.bids
                        expected = "matched" if same else "stale_depth"
                    self.assertEqual(trial.outcome, expected)

    def test_control_message_is_not_a_trial_or_successor(self):
        rows = list(islice(read_records(CAPTURES[0]), 3))
        rows.insert(2, dict(rows[1], raw='{"channel":"heartbeat"}'))
        only, = trials(rows)
        self.assertEqual((only.omitted, only.observed, only.outcome), (2, 4, "stale_depth"))

    def test_incomplete_or_broken_reference_is_rejected(self):
        rows = list(islice(read_records(CAPTURES[0]), 3))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "short.ndjson"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows[:2]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "two updates"):
                summarize(path)
        for bad in (rows[1:], [rows[0], rows[0]], [rows[0], dict(rows[1], raw="bad json")]):
            with self.assertRaises(ValueError):
                list(trials(bad))

    def test_published_experiment(self):
        saved = json.loads((ROOT / "results" / "omissions.json").read_bytes())
        self.assertEqual([summarize(path) for path in CAPTURES], saved)
        for row in saved:
            self.assertEqual(row["omissions"], row["matched"] + row["rejected"] + row["stale_depth"])
