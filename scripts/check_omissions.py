"""Check the published single-omission experiment on all four book recordings."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kraken_replay.omissions import summarize


def main():
    captures = sorted((ROOT / "data" / "research").glob("*.ndjson.gz"))
    results = [summarize(path) for path in captures]
    if not results or results != json.loads((ROOT / "results" / "omissions.json").read_bytes()):
        raise ValueError("capture list or outcome counts differ from results/omissions.json")

    print("One simulated omission per trial. Only the next book update is scored.")
    print("Capture      Depth    Omissions   Rejected   Matched   Stale depth")
    for row in results:
        print(f"{row['source'][:10]}   {row['depth']:>4}   {row['omissions']:>10,}   "
              f"{row['rejected']:>8,}   {row['matched']:>7,}   {row['stale_depth']:>11,}")
    total = sum(row["omissions"] for row in results)
    stale = sum(row["stale_depth"] for row in results)
    print(f"{stale:,} of {total:,} trials passed CRC with a difference below level 10.")
    print("These counts describe injected faults in the recordings, not live packet loss.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, EOFError, ValueError) as exc:
        sys.exit(f"Omission check failed: {exc}")
