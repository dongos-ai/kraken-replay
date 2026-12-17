"""Replay the bundled trace and check both failure modes against the published records."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from kraken_replay.drill import run_drill
from kraken_replay.verify import verify


def check(name, actual):
    expected = json.loads((ROOT / "results" / name).read_bytes())
    if actual != expected:
        changed = sorted(key for key in expected.keys() | actual.keys()
                         if key not in expected or key not in actual or expected[key] != actual[key])
        raise ValueError(f"{name} differs in {', '.join(changed)}")


def main():
    data = ROOT / "data"
    trace = verify(data / "market.ndjson.gz")
    check("determinism.json", trace)
    print(f"Replay: {trace['verified_book_frames']:,} verified frames. Both passes match the saved trace.")

    august = data / "research" / "2026-08-30.ndjson.gz"
    october = data / "research" / "2026-10-04.ndjson.gz"
    visible = run_drill(august, october, 5)
    check("fault-drill.json", visible)
    print(f"Drop 5: CRC mismatch at record {visible['detected']['record']}. "
          f"Withheld {visible['withheld_updates']:,} updates. "
          f"All {visible['recovery']['verified_frames']} frames after the new snapshot match.")

    deep = run_drill(august, october, 2)
    check("deep-update.json", deep)
    divergence = deep["undetected_divergence"]
    first = divergence["first"]
    print(f"Drop 2: CRC still matches at record {first['record']}. "
          f"{first['side'].title()} {first['rank']} is {first['damaged']['price']} "
          f"instead of {first['clean']['price']}.")
    print(f"Books agree again at record {divergence['first_match_after']}. "
          "Only the best ten levels on each side enter the CRC.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, EOFError, ValueError) as exc:
        sys.exit(f"Replay check failed: {exc}")
