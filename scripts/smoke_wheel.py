"""Run with an installed wheel: python -I scripts/smoke_wheel.py."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import kraken_replay


def main():
    checkout = Path(__file__).resolve().parents[1]
    if Path(kraken_replay.__file__).resolve().parent == checkout / "kraken_replay":
        raise RuntimeError("Install the wheel and rerun in Python isolated mode (-I).")
    recording = checkout / "data" / "market.ndjson.gz"
    expected = json.loads((checkout / "results" / "determinism.json").read_text(encoding="utf-8-sig"))
    with tempfile.TemporaryDirectory() as destination:
        python = [sys.executable, "-I", "-m"]
        result = subprocess.check_output(
            [*python, "kraken_replay.verify", str(recording)], cwd=destination,
        )
        actual = json.loads(result)
        if not actual["identical"] or actual["verified_book_frames"] != expected["verified_book_frames"]:
            raise RuntimeError("Replayed capture has a different frame count or failed its second pass.")
        if actual["passes"][0]["state_trace_sha256"] != expected["passes"][0]["state_trace_sha256"]:
            raise RuntimeError("Replayed capture differs from the reference trace.")
        held_out = checkout / "data" / "research" / "2026-10-04.ndjson.gz"
        model = checkout / "results" / "market-model.json"
        output = Path(destination) / "Forecast.html"
        subprocess.run([*python, "kraken_replay.export", str(held_out), str(output),
                        "--model", str(model)], cwd=destination, check=True)
        html = output.read_text(encoding="utf-8")
        if held_out.name not in html or model.name not in html:
            raise RuntimeError("Offline viewer is missing the recording or model it should display.")
    print(f"Verified {actual['verified_book_frames']:,} book frames and offline model export from the wheel.")


if __name__ == "__main__":
    main()
