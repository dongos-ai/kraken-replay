import gzip
import json
from pathlib import Path
import tempfile
import unittest


class FrameStoreTests(unittest.TestCase):
    def test_random_page_and_export_chunks_preserve_the_exact_same_rows(self):
        from kraken_replay.frame_store import BLOCK_SIZE, build_store, compressed_blocks, page

        rows = [{"i": i, "text": "escaped,\n\u2603", "price": "100.00010"}
                for i in range(2 * BLOCK_SIZE + 3)]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frames.sqlite"
            with build_store(path) as append:
                for row in rows:
                    append(row)
            chunks = [json.loads(gzip.decompress(block)) for block in compressed_blocks(path)]
            self.assertEqual([len(block) for block in chunks], [BLOCK_SIZE, BLOCK_SIZE, 3])
            self.assertEqual([row for chunk in chunks for row in chunk], rows)
            for start, count in [(0, 1), (2, BLOCK_SIZE), (BLOCK_SIZE - 1, 3),
                                 (BLOCK_SIZE * 2 + 2, 32), (len(rows), 1), (4, 0)]:
                self.assertEqual(json.loads(page(path, start, count)), rows[start:start + count])

    def test_failed_index_build_does_not_publish_partial_blocks(self):
        from kraken_replay.frame_store import BLOCK_SIZE, build_store, page

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frames.sqlite"
            with self.assertRaisesRegex(ValueError, "bad input"):
                with build_store(path) as append:
                    for i in range(BLOCK_SIZE):
                        append({"i": i})
                    raise ValueError("bad input")
            with build_store(path) as append:
                append({"i": 0})
            self.assertEqual(json.loads(page(path, 0, 2)), [{"i": 0}])
