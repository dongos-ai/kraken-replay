"""Generate the synthetic BTC/USD replay fixture. No market observations are used.

The generator holds the full simulated book as integers. Therefore its oracle
can hash the desired end state without applying any of the transmitted deltas.
"""

import argparse
import gzip
import hashlib
import json
import random
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path


DEPTH = 10
UPDATES_PER_DAY = 1_800
FIRST_DAY = datetime(2025, 2, 10, 14, 30, tzinfo=timezone.utc)
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "data" / "scenario.ndjson.gz"


def fixed(value, places):
    unit = 10**places
    return f"{value // unit}.{value % unit:0{places}d}"


def wire_levels(changes):
    # Insert fixed numeric tokens without ever converting them to binary floats.
    return "[" + ",".join(
        '{"price":' + fixed(price, 1) + ',"qty":' + fixed(size, 8) + "}"
        for price, size in changes
    ) + "]"


def packet(kind, at, asks, bids, ask_deltas, bid_deltas):
    # Integers in USD tenths and BTC satoshis already have the exchange's
    # checksum representation: no decimal points and no leading zeros.
    tokens = []
    for prices, reverse in ((asks, False), (bids, True)):
        for price, size in sorted(prices.items(), reverse=reverse):
            tokens.extend((str(price), str(size)))
    checksum = zlib.crc32("".join(tokens).encode("ascii"))
    timestamp = (at - timedelta(milliseconds=3)).isoformat(timespec="microseconds")
    return (
        '{"channel":"book","type":"' + kind + '","data":[{"symbol":"BTC/USD",'
        '"timestamp":"' + timestamp.replace("+00:00", "Z") + '",'
        '"asks":' + wire_levels(ask_deltas) + ',"bids":' + wire_levels(bid_deltas)
        + ',"checksum":' + str(checksum) + "}]}"
    )


def envelope(kind, at, **payload):
    return {
        "kind": kind,
        "source": "synthetic",
        "recv_ns": int(at.timestamp()) * 1_000_000_000 + at.microsecond * 1_000,
        **payload,
    }


def levels(rng, touch, step, previous):
    """Retain overlapping levels and invent sizes only for newly exposed depth."""
    result = {}
    for offset in range(DEPTH):
        price = touch + step * offset
        result[price] = previous[price] if price in previous else rng.randint(200_000, 85_000_000)
    return result


def deltas(before, after):
    return [(price, 0) for price in before if price not in after] + [
        (price, size) for price, size in after.items() if before.get(price) != size
    ]


def scenario():
    rng = random.Random(20250210)
    for day in range(3):
        now = FIRST_DAY + timedelta(days=day)
        if day:
            yield envelope("gap", now - timedelta(milliseconds=1), reason="new synthetic session")
        bid = 973_652 + 3_100 * day
        width = 1
        thin = False
        bids = levels(rng, bid, -1, {})
        asks = levels(rng, bid + width, 1, {})
        yield envelope("raw", now, raw=packet(
            "snapshot", now, asks, bids, asks.items(), bids.items()
        ))
        for index in range(UPDATES_PER_DAY):
            now += timedelta(milliseconds=rng.randint(70, 130))
            old_bids, old_asks = bids.copy(), asks.copy()
            if index == 0:
                # This level persists through index 1. Dropping this update
                # deliberately makes the next packet's CRC check fail.
                bids[bid - 4] += 100_001
            elif index == 1:
                asks[bid + width] += 100_001
            else:
                # A persistent liquidity regime changes the displayed touch
                # size and the chance that the spread transitions next.
                if rng.random() < 0.025:
                    thin = not thin
                if width == 1:
                    if rng.random() < (0.15 if thin else 0.007):
                        width = 3
                elif rng.random() < (0.018 if thin else 0.16):
                    width = 1
                if rng.random() < 0.045:
                    bid += rng.choice((-1, 1))
                bids = levels(rng, bid, -1, old_bids)
                asks = levels(rng, bid + width, 1, old_asks)
                size_range = (50_000, 700_000) if thin else (14_000_000, 45_000_000)
                asks[bid + width] = rng.randint(*size_range)
                if rng.random() < 0.45:
                    bids[bid] = rng.randint(10_000_000, 42_000_000)
                if rng.random() < 0.4:
                    offset = rng.randrange(1, DEPTH)
                    side, price = (bids, bid - offset) if rng.randrange(2) else (asks, bid + width + offset)
                    side[price] = rng.randint(100_000, 70_000_000)
            ask_deltas = deltas(old_asks, asks)
            bid_deltas = deltas(old_bids, bids)
            if index > 1 and index % 53 == 0:
                # A single message can update the same price more than once.
                ask_deltas = [(bid + width, asks[bid + width] + 1), *ask_deltas, (bid + width, asks[bid + width])]
            yield envelope("raw", now, raw=packet(
                "update", now, asks, bids, ask_deltas, bid_deltas
            ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=DEFAULT_PATH)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as gz:
            for record in scenario():
                gz.write((json.dumps(record, separators=(",", ":")) + "\n").encode("ascii"))
    print(f"{args.output}  sha256={hashlib.sha256(args.output.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    main()
