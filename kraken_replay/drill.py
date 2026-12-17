"""Drop a raw update, observe CRC quarantine, then replay a genuine recovery snapshot."""

import argparse
from dataclasses import asdict, replace
from itertools import zip_longest
import json
from pathlib import Path

from .core import Engine, fingerprint, iter_frames, read_records


def _first_difference(clean, damaged):
    """Compare published levels in price order, including a missing final level."""
    for side, expected, actual in (("bid", clean.bids, damaged.bids), ("ask", clean.asks, damaged.asks)):
        for rank, (left, right) in enumerate(zip_longest(expected, actual), 1):
            if left != right:
                def level(pair):
                    if pair is None:
                        return None
                    return {"price": format(pair[0], "f"), "quantity": format(pair[1], "f")}

                return {"side": side, "rank": rank, "clean": level(left), "damaged": level(right)}
    return None


def run_drill(source: Path, recovery_source: Path, drop_record: int) -> dict:
    """Use two single-session captures with the same clock, in chronological order."""
    if drop_record < 1:
        raise ValueError("drop-record is a one-based recording position")
    clean = Engine()
    damaged = Engine()
    dropped = detection = None
    withheld = 0
    divergence = {"published_frames": 0, "first": None, "first_match_after": None}
    for number, record in enumerate(read_records(source), 1):
        good = clean.feed(record)
        if good and (good.kind not in ("update", "snapshot") or good.segment != 1):
            raise ValueError(f"first input must be one uninterrupted verified session (record {number})")
        if number == drop_record:
            if not good or good.kind != "update":
                raise ValueError("the selected record must be a verified book update")
            dropped = {"record": number, "ts_ns": good.ts_ns, "checksum": good.checksum,
                       "changes": [asdict(change) for change in good.changes]}
            # The report preserves the exact decimal representation as printable JSON.
            for change in dropped["changes"]:
                for key in ("price", "before", "after"):
                    if change[key] is not None:
                        change[key] = format(change[key], "f")
            continue
        got = damaged.feed(record)
        # Only the drill has the clean counterfactual. The live feed sees the CRC alone.
        if dropped and got and got.kind == "update":
            if good.bids != got.bids or good.asks != got.asks:
                divergence["published_frames"] += 1
                if divergence["first"] is None:
                    divergence["first"] = {"record": number, "checksum": got.checksum,
                                           **_first_difference(good, got)}
            elif divergence["first"] and divergence["first_match_after"] is None:
                divergence["first_match_after"] = number
        if got and got.kind == "mismatch":
            if detection is None:
                detection = {"record": number, "ts_ns": got.ts_ns, "reason": got.reason}
        elif detection and good and good.kind == "update":
            if got is not None:
                raise ValueError("damaged engine published a book while awaiting a snapshot")
            withheld += 1
    if dropped is None:
        raise ValueError("the requested record exceeds the recording length")
    report = {"source": Path(source).name, "dropped": dropped, "detected": detection,
              "withheld_updates": withheld, "undetected_divergence": divergence,
              "recovery": None, "ok": False}
    # Some deeper deletions are invisible to Kraken's top-ten checksum over the entire excerpt.
    if detection is None:
        return report

    recovery_count = 0
    first_crc = None
    def recovered_frames():
        nonlocal recovery_count, first_crc
        for record in read_records(recovery_source):
            frame = damaged.feed(record)
            if frame is None:
                continue
            if frame.kind not in ("snapshot", "update") or frame.segment != 2:
                raise ValueError("second input must contain one uninterrupted verified session")
            if recovery_count == 0:
                if frame.kind != "snapshot":
                    raise ValueError("recovery must begin with a snapshot")
                first_crc = frame.checksum
            recovery_count += 1
            # Standalone replay calls this same session segment 1.
            yield replace(frame, segment=1)

    recovered_hash = fingerprint(recovered_frames())
    fresh_hash = fingerprint(iter_frames(recovery_source))
    if recovery_count < 2:
        raise ValueError("recovery recording needs a verified snapshot and an update")
    report["recovery"] = {"source": Path(recovery_source).name, "snapshot_checksum": first_crc,
                          "verified_frames": recovery_count, "recovered_sha256": recovered_hash,
                          "fresh_sha256": fresh_hash}
    report["ok"] = recovered_hash == fresh_hash
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("recovery_source", type=Path, help="a later capture on the same clock")
    parser.add_argument("--drop-record", type=int, required=True, help="one-based source record")
    args = parser.parse_args()
    try:
        report = run_drill(args.source, args.recovery_source, args.drop_record)
    except (OSError, EOFError, ValueError) as error:
        parser.exit(1, f"fault drill failed: {error}\n")
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
