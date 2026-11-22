import json
import tempfile
import unittest
import zlib
from pathlib import Path

from kraken_replay.bench import benchmark, nearest_rank


class BenchmarkTests(unittest.TestCase):
    def test_nearest_rank_p99(self):
        self.assertEqual(nearest_rank([7], 99), 7)
        self.assertEqual(nearest_rank(list(reversed(range(1, 102))), 99), 100)

    def write_clip(self, directory, *, fault=None):
        records = []
        for index, kind in enumerate(["snapshot", "update"]):
            qty = f"{index + 1}.0"
            checksum = zlib.crc32(f"1001101000{index + 1}0".encode("ascii"))
            data = {"symbol": "BTC/USD", "bids": [{"price": "100.0", "qty": qty}], "checksum": checksum}
            if kind == "snapshot":
                data["asks"] = [{"price": "100.1", "qty": "1.0"}]
            raw = json.dumps({"channel": "book", "type": kind, "data": [data]})
            records.append({"kind": "raw", "recv_ns": index + 1, "raw": raw})
        if fault == "checksum":
            bad = json.loads(records[-1]["raw"])
            bad["data"][0]["checksum"] ^= 1
            records.append({"kind": "raw", "recv_ns": 3, "raw": json.dumps(bad)})
        elif fault == "malformed":
            records.append({"kind": "raw", "recv_ns": 3, "raw": "{"})
        records.append({"kind": "gap", "recv_ns": 4, "reason": "fixture interruption"})
        if fault != "unresolved":
            records.append({**records[0], "recv_ns": 5})
        if fault == "missing":
            # A lost interior control envelope is invisible to the exchange CRC.
            # The next surviving row is a fresh snapshot, so replay can recover.
            for seq, row in enumerate(records, 1):
                row["capture_seq"] = seq if seq < len(records) else seq + 1
        path = Path(directory) / "clip.ndjson"
        path.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
        return path

    def test_latency_excludes_non_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_clip(directory)
            report = benchmark(path, repeats=2, warmup=1)

        self.assertEqual(report["record_counts_per_pass"], {"snapshot": 2, "update": 1, "gap": 1})
        self.assertEqual(report["update_latency_samples"], 2)
        self.assertEqual(len(report["throughput_runs"]), 2)
        self.assertGreater(report["median_verified_updates_per_s"], 0)
        self.assertEqual([run["samples"] for run in report["latency_runs"]], [1, 1])
        self.assertEqual(report["latency_us"]["p99"], report["p99_update_latency_us_nearest_rank"])
        self.assertLessEqual(report["latency_us"]["p50"], report["latency_us"]["p99"])
        self.assertLessEqual(report["latency_us"]["p99"], report["latency_us"]["max"])

    def test_corrupt_recording_never_produces_performance_claims(self):
        for fault in ("checksum", "malformed"):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                with self.assertRaisesRegex(ValueError, "record 3"):
                    benchmark(self.write_clip(directory, fault=fault), repeats=1, warmup=0)

    def test_refuses_lost_envelope_even_with_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "capture_seq expected"):
                benchmark(self.write_clip(directory, fault="missing"), repeats=1, warmup=0)

    def test_refuses_unrecovered_gap_at_end(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "unsynchronized"):
                benchmark(self.write_clip(directory, fault="unresolved"), repeats=1, warmup=0)

    def test_engines_must_match_pinned_input_and_complete_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self.write_clip(directory)
            reference = benchmark(path, repeats=1, warmup=0, engine="full-diff")
            result = benchmark(path, repeats=1, warmup=0, expected=reference)
            self.assertEqual(result["state_trace_sha256"], reference["state_trace_sha256"])
            self.assertNotEqual(result["engine"], reference["engine"])
            for key in ("recording_sha256", "state_trace_sha256"):
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                    benchmark(path, repeats=1, warmup=0, expected={**reference, key: "0" * 64})


if __name__ == "__main__":
    unittest.main()
