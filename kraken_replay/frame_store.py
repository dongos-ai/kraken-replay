"""Independently compressed pages of exact viewer rows for SQLite and HTML."""

from contextlib import closing, contextmanager
import gzip
import json
import sqlite3


BLOCK_SIZE = 64


@contextmanager
def build_store(path):
    """Build once, atomically. A failed build can be retried at the same path."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN")
        db.execute("CREATE TABLE blocks (id INTEGER PRIMARY KEY, body BLOB NOT NULL)")
        pending = []
        block_id = 0

        def flush():
            nonlocal block_id
            # json.dumps escapes all literal line feeds inside strings. The delimiter
            # lets a seek slice encoded rows without parsing or rounding their values.
            payload = b"[" + b",\n".join(pending) + b"]"
            blob = gzip.compress(payload, compresslevel=3, mtime=0)
            db.execute("INSERT INTO blocks VALUES (?, ?)", (block_id, blob))
            block_id += 1
            pending.clear()

        def append(row):
            pending.append(json.dumps(row, separators=(",", ":"), allow_nan=False).encode("utf-8"))
            if len(pending) == BLOCK_SIZE:
                flush()

        yield append
        if pending:
            flush()


def compressed_blocks(path):
    """Yield browser-ready gzip arrays in replay order."""
    with closing(sqlite3.connect(path)) as db:
        for (body,) in db.execute("SELECT body FROM blocks ORDER BY id"):
            yield body


def page(path, start, count):
    if start < 0 or count < 0:
        raise ValueError("page start and count must be nonnegative")
    if not count:
        return b"[]"
    stop = start + count
    rows = []
    with closing(sqlite3.connect(path)) as db:
        blocks = db.execute("SELECT id, body FROM blocks WHERE id BETWEEN ? AND ? ORDER BY id",
                            (start // BLOCK_SIZE, (stop - 1) // BLOCK_SIZE))
        for block_id, body in blocks:
            offset = block_id * BLOCK_SIZE
            encoded = gzip.decompress(body)[1:-1].split(b",\n")
            rows.extend(encoded[max(0, start-offset):stop-offset])
    return b"[" + b",".join(rows) + b"]"
