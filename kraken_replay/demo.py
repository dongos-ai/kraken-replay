"""A localhost-only viewer with an on-disk index for exact event and time seeks."""

import argparse
import bisect
import json
import tempfile
from array import array
from datetime import date, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .core import iter_frames, read_records, recording_clock
from . import frame_store
from .ml import LabelClock, MIN_CLASS_SUPPORT, SECOND, load_model, recording_provenance


STATIC = Path(__file__).with_name("static")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/viewer.js": ("viewer.js", "text/javascript; charset=utf-8"),
}


def levels(rows):
    return [[format(price, "f"), format(qty, "f")] for price, qty in rows]


def price_text(value):
    return None if value is None else format(value, "f")


def frame_data(frame, index, probability, support, model, clock):
    scores = model.predict(frame, clock=clock) if model else {}
    return {
        "index": index,
        "ns": str(frame.ts_ns),
        "kind": frame.kind,
        "segment": frame.segment,
        "bids": levels(frame.bids),
        "asks": levels(frame.asks),
        "spread": price_text(frame.asks[0][0] - frame.bids[0][0])
        if frame.bids and frame.asks else None,
        "changes": [
            [change.side, price_text(change.price), price_text(change.before),
             price_text(change.after)] for change in frame.changes
        ],
        "checksum": frame.checksum,
        "reason": frame.reason,
        "probabilities": {**scores, "online": probability},
        "support": support,
    }


def indexed_frames(path, model, clock):
    """Attach the same contiguous label coverage and maturity clock used in research."""
    labeler = LabelClock()
    coverage = 0
    for index, frame in enumerate(iter_frames(path)):
        previous = labeler.group
        probability, support, completed = labeler.observe(frame)
        if labeler.group is not None and previous != labeler.group:
            coverage += 1
        row = frame_data(frame, index, probability, support, model, clock)
        row["coverage"] = coverage if labeler.group is not None else None
        row["wider"] = labeler.wider
        # At a time between successive books, outcomes with deadlines strictly
        # before the cursor have matured. Never carry these through a boundary.
        row["maturities"] = (
            [[str(sample.ts_ns + SECOND), sample.y] for sample in completed]
            if labeler.group is not None and previous == labeler.group else []
        )
        yield index, frame, probability, row


class Session:
    """Materialize verified frames once. Browsing needs only a short page in RAM."""

    def __init__(self, path, index_path, model_path=None):
        self.index_path = index_path
        header = next(read_records(path), {})
        provenance = recording_provenance(path)
        clock = recording_clock(path)
        model = load_model(model_path) if model_path else None
        if model and model.provenance != provenance:
            raise ValueError("Model and recording have different data provenance.")
        if model and model.clock != clock:
            raise ValueError("Model and recording use different time bases.")
        self.times = array("q")
        first_supported = None
        first_move = None
        first_positive_move = None
        model_focus = None
        previous_model_focus = None
        best_distance = float("inf")
        last_spread = None
        last_segment = None
        max_depth = 0
        with frame_store.build_store(index_path) as append:
            for i, frame, probability, data in indexed_frames(path, model, clock):
                append(data)
                self.times.append(frame.ts_ns)
                max_depth = max(max_depth, len(frame.bids), len(frame.asks))
                if frame.kind == "update" and frame.changes and "logistic" in data["probabilities"]:
                    distance = abs(0.70 - data["probabilities"]["logistic"])
                    # Actual markets open at the earliest eligible changed update.
                    # The scenario illustrates the 70% calibration question.
                    if model_focus is None or (provenance == "synthetic" and distance < best_distance):
                        previous_model_focus = model_focus
                        model_focus, best_distance = i, distance
                if probability is not None and frame.kind == "update":
                    if first_supported is None:
                        first_supported = i
                    if frame.segment == last_segment and data["spread"] != last_spread:
                        if first_move is None:
                            first_move = i
                        if probability > 0 and first_positive_move is None:
                            first_positive_move = i
                last_spread, last_segment = data["spread"], frame.segment
            if not self.times:
                raise ValueError("Recording contains no replayable book frames or gap markers.")
        if model_focus == len(self.times) - 1 and previous_model_focus is not None:
            model_focus = previous_model_focus
        start = min(self.times)
        end = max(self.times)
        activity = [0] * 128
        for t in self.times:
            activity[min(127, (t - start) * 128 // max(1, end - start))] += 1
        self.info = {
            "file": Path(path).name, "source": header.get("source") or "User-supplied recording",
            "synthetic": provenance == "synthetic", "count": len(self.times), "clock": clock,
            "depth": max_depth, "start": str(start), "end": str(end),
            "initial": next((i for i in (model_focus, first_positive_move, first_move, first_supported)
                             if i is not None), 0),
            "initialModel": "logistic" if model_focus is not None else "online",
            "activity": activity, "model": Path(model_path).name if model_path else None,
            "modelKeys": (["frequency", "logistic", "boosted_tree"] if model and model.logistic
                          else ["frequency"] if model else []),
            "training": {
                "through": (date(1970, 1, 1) + timedelta(days=model.last_training_day)).isoformat(),
                "samples": getattr(model, "training_support", None),
                "wider": getattr(model, "training_positives", None),
                "minClassSupport": MIN_CLASS_SUPPORT,
            } if model else None,
        }

    def seek(self, ns):
        return max(0, bisect.bisect_right(self.times, ns) - 1)

    def page(self, start, count):
        return frame_store.page(self.index_path, start, count)


class Viewer(BaseHTTPRequestHandler):
    def __init__(self, *args, session, **kwargs):
        self.session = session
        super().__init__(*args, **kwargs)

    def log_message(self, fmt, *args):
        pass  # Scrubbing a timeline generates many successful requests.

    def reply(self, body, content_type="application/json"):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        request = urlsplit(self.path)
        if request.path in ASSETS:
            name, content_type = ASSETS[request.path]
            self.reply((STATIC / name).read_bytes(), content_type)
            return
        query = parse_qs(request.query)
        try:
            if request.path == "/api/session":
                self.reply(json.dumps(self.session.info).encode())
            elif request.path == "/api/frames":
                start = int(query["start"][0])
                if not 0 <= start < len(self.session.times):
                    raise ValueError
                count = max(1, min(int(query.get("count", ["16"])[0]), 32))
                self.reply(self.session.page(start, count))
            elif request.path == "/api/seek":
                ns = int(query["ns"][0])
                if not -(1 << 63) <= ns < (1 << 63):
                    raise ValueError
                self.reply(json.dumps({"index": self.session.seek(ns)}).encode())
            else:
                self.send_error(404)
        except (ValueError, KeyError):
            self.send_error(400, "Invalid timeline position")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--model", type=Path, help="portable model from kraken_replay.ml")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="kraken-view-") as tmp:
        print("Indexing verified book states...", flush=True)
        try:
            session = Session(args.path, Path(tmp) / "index.sqlite", args.model)
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
        handler = partial(Viewer, session=session)
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
            print(f"Open http://127.0.0.1:{server.server_port}/ "
                  f"({len(session.times):,} frames). Press Ctrl+C to stop.", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
