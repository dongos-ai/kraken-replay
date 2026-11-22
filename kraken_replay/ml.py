"""One-second spread forecasts on a recording's declared UTC clock. NumPy is training-only."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from .core import Frame, iter_frames, read_records, recording_clock

SECOND = 1_000_000_000
DAY = 86_400 * SECOND
MIN_CLASS_SUPPORT = 30
FEATURES = ("spread_usd", "best_imbalance", "top5_imbalance", "log_best_bid_qty",
            "log_best_ask_qty", "next_bid_distance_usd", "next_ask_distance_usd")
BIN_EDGES = (0., .05, .15, .25, .35, .45, .55, .65, .75, .85, .95, 1.)


def valid(frame):
    return frame.kind in ("snapshot", "update") and bool(frame.bids and frame.asks)


def features(frame: Frame) -> tuple[float, ...]:
    """Compute model inputs from the verified decision-time book only."""
    bid, bid_qty = frame.bids[0]
    ask, ask_qty = frame.asks[0]
    bids = sum(q for _, q in frame.bids[:5])
    asks = sum(q for _, q in frame.asks[:5])
    return (
        float(ask - bid), float((bid_qty - ask_qty) / (bid_qty + ask_qty)),
        float((bids - asks) / (bids + asks)), math.log1p(float(bid_qty)),
        math.log1p(float(ask_qty)), float(bid - frame.bids[1][0]) if len(frame.bids) > 1 else 0.,
        float(frame.asks[1][0] - ask) if len(frame.asks) > 1 else 0.,
    )


@dataclass(frozen=True, slots=True)
class Sample:
    ts_ns: int
    x: tuple[float, ...]
    y: int
    online_probability: float | None


@dataclass(frozen=True, slots=True)
class Origin:
    ts_ns: int
    x: tuple[float, ...]
    spread: Decimal
    probability: float | None


class LabelClock:
    """Bounded one-second pending queue, with left-continuous knowledge of labels.

    The market state at a target includes all frames tied at the target timestamp.
    Emit those labels when time next advances, or when the segment ends.
    """

    def __init__(self):
        self.pending: deque[Origin] = deque()
        self.group = None
        self.last_ts = -1
        self.last_spread = Decimal(0)
        self.n = self.wider = 0

    def _resolve_through(self, target_ns):
        completed = []
        while self.pending and self.pending[0].ts_ns + SECOND <= target_ns:
            origin = self.pending.popleft()
            label = int(self.last_spread > origin.spread)
            self.n += 1
            self.wider += label
            completed.append(Sample(origin.ts_ns, origin.x, label, origin.probability))
        return completed

    def finish(self, boundary_ns=None):
        # A gap or fresh snapshot tied with the deadline makes that endpoint ambiguous.
        coverage_end = self.last_ts if boundary_ns is None else min(self.last_ts, boundary_ns - 1)
        completed = self._resolve_through(coverage_end)
        self.pending.clear()
        self.group = None
        self.n = self.wider = 0
        return completed

    def observe(self, frame):
        if frame.ts_ns < self.last_ts:
            raise ValueError("nonmonotonic time within a recording")
        group = (frame.segment, frame.ts_ns // DAY)
        completed = []
        if not valid(frame) or group != self.group:
            completed = self.finish(frame.ts_ns)
        if not valid(frame):
            self.last_ts = frame.ts_ns
            return None, 0, completed
        self.group = group
        # Strict inequality leaves ties open until their final update is known.
        completed.extend(self._resolve_through(frame.ts_ns - 1))
        probability = self.wider / self.n if self.n else None
        self.last_ts = frame.ts_ns
        self.last_spread = frame.asks[0][0] - frame.bids[0][0]
        self.pending.append(Origin(frame.ts_ns, features(frame), self.last_spread, probability))
        return probability, self.n, completed


def iter_online_probabilities(frames):
    """Yield (frame, lagged historical frequency or None, resolved support count)."""
    clock = LabelClock()
    for frame in frames:
        probability, count, _ = clock.observe(frame)
        yield frame, probability, count


def collect(frames):
    """One call per file. Never pad the last verified timestamp or span a gap."""
    clock = LabelClock()
    rows, days = [], set()
    for frame in frames:
        if valid(frame):
            days.add(frame.ts_ns // DAY)
        _, _, completed = clock.observe(frame)
        rows.extend(completed)
    rows.extend(clock.finish())
    return rows, days


def recording_provenance(path):
    first = next(read_records(path), {})
    return "synthetic" if first.get("source") == "synthetic" else "market"


def input_manifest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"filename": path.name, "sha256": digest.hexdigest()}


def sigmoid(value):
    e = math.exp(-abs(value))
    return 1.0 / (1.0 + e) if value >= 0 else e / (1.0 + e)


@dataclass
class ModelBundle:
    provenance: str
    clock: str
    last_training_day: int
    frequency: float
    centers: list
    scales: list
    logistic: list
    tree_bias: float
    stumps: list
    training_support: int | None = None
    training_positives: int | None = None

    def probabilities(self, x):
        result = {"frequency": self.frequency}
        if self.logistic:
            scaled = [(v - c) / s for v, c, s in zip(x, self.centers, self.scales, strict=True)]
            z = self.logistic[0] + sum(w*v for w, v in zip(self.logistic[1:], scaled, strict=True))
            result["logistic"] = sigmoid(z)
            z = self.tree_bias
            for col, threshold, left, right in self.stumps:
                z += left if x[col] <= threshold else right
            result["boosted_tree"] = sigmoid(z)
        return result

    def predict(self, frame, *, clock="receipt"):
        if clock != self.clock or not valid(frame) or frame.ts_ns // DAY <= self.last_training_day:
            return {}
        return self.probabilities(features(frame))

    def save(self, path):
        payload = {"format": 2, "features": FEATURES, **asdict(self)}
        _write_json(path, payload)


def _write_json(path, payload):
    """Commit a complete artifact even when replacing a previous training run."""
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def load_model(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    version = payload.pop("format", None)
    if version not in (1, 2) or payload.pop("features", None) != list(FEATURES):
        raise ValueError("unrecognized model format or feature order")
    if version == 1:
        payload["clock"] = "receipt"
    if payload.get("clock") not in ("receipt", "exchange"):
        raise ValueError("unrecognized model clock")
    return ModelBundle(**payload)


def _logistic_weights(x, y, intercept):
    """Newton's method on mean Bernoulli loss plus 0.001/2 ||w||²."""
    import numpy as np

    design = np.column_stack((np.ones(len(x)), x))
    penalty = np.diag([0.] + [0.001] * x.shape[1])
    weights = np.zeros(design.shape[1])
    weights[0] = intercept

    def loss(w):
        logits = design @ w
        return np.mean(np.logaddexp(0., logits) - y * logits) + w @ penalty @ w / 2

    for _ in range(35):
        logits = design @ weights
        p = np.exp(-np.logaddexp(0., -logits))
        gradient = design.T @ (p - y) / len(y) + penalty @ weights
        if np.max(np.abs(gradient)) < 1e-8:
            break
        hessian = (design.T * (p * (1. - p))) @ design / len(y) + penalty
        step = np.linalg.solve(hessian, gradient)
        scale = 1.
        previous = loss(weights)
        while scale > 1e-6 and loss(weights - scale * step) > previous:
            scale *= 0.5
        weights -= scale * step
    return weights.tolist()


def _boosted_stumps(x, y, intercept):
    """32 deterministic Bernoulli-loss Newton stumps, shrinkage 0.10, L2 leaf cost 1."""
    import numpy as np

    min_leaf = max(2, min(20, len(x) // 20))
    columns = []
    for values in x.T:
        cuts = np.unique(np.quantile(values, np.linspace(0., 1., 33)))
        cuts = cuts[cuts < values.max()]
        buckets = np.searchsorted(cuts, values)
        counts = np.bincount(buckets, minlength=len(cuts) + 1).cumsum()[:-1]
        columns.append((cuts, buckets, (counts >= min_leaf) & (len(y) - counts >= min_leaf)))
    logits = np.full(len(y), intercept)
    stumps = []
    for _ in range(32):
        p = np.exp(-np.logaddexp(0., -logits))
        residual, curvature = y - p, p * (1. - p)
        total_g, total_h = residual.sum(), curvature.sum()
        best, winner = 0., None
        for column, (cuts, buckets, eligible) in enumerate(columns):
            if not eligible.any():
                continue
            g = np.bincount(buckets, weights=residual, minlength=len(cuts) + 1).cumsum()[:-1]
            h = np.bincount(buckets, weights=curvature, minlength=len(cuts) + 1).cumsum()[:-1]
            gain = g*g/(h+1) + (total_g-g)**2/(total_h-h+1) - total_g**2/(total_h+1)
            idx = int(np.argmax(np.where(eligible, gain, -np.inf)))
            if gain[idx] > best:
                best = gain[idx]
                winner = (column, float(cuts[idx]), float(.1*g[idx]/(h[idx]+1)),
                          float(.1*(total_g-g[idx])/(total_h-h[idx]+1)))
        if winner is None:
            break
        column, threshold, left, right = winner
        logits += np.where(x[:, column] <= threshold, left, right)
        stumps.append(winner)
    return stumps


def fit(rows, last_training_day, provenance, clock):
    positives = sum(row.y for row in rows)
    frequency = positives / len(rows)
    model = ModelBundle(provenance, clock, last_training_day, frequency, [], [], [], 0., [],
                        training_support=len(rows), training_positives=positives)
    if frequency in (0., 1.):
        return model
    import numpy as np

    x = np.asarray([row.x for row in rows], dtype=float)
    y = np.asarray([row.y for row in rows], dtype=float)
    centers = x.mean(axis=0)
    scales = x.std(axis=0)
    scales[scales < 1e-10] = 1.
    intercept = math.log(frequency / (1. - frequency))
    model.centers, model.scales = centers.tolist(), scales.tolist()
    model.logistic = _logistic_weights((x - centers) / scales, y, intercept)
    model.tree_bias = intercept
    model.stumps = _boosted_stumps(x, y, intercept)
    return model


@dataclass
class BinTotals:
    n: int = 0
    positives: int = 0
    probability_sum: float = 0.


class Scores:
    """Accumulate Brier and reliability in fixed memory for one set of forecasts."""

    def __init__(self):
        self.bins = [BinTotals() for _ in BIN_EDGES[1:]]
        self.loss = 0.

    def update(self, p, y):
        if not 0 <= p <= 1 or y not in (0, 1):
            raise ValueError("metrics require a finite probability and a binary outcome")
        index = min(bisect_right(BIN_EDGES, p) - 1, len(self.bins) - 1)
        bucket = self.bins[index]
        bucket.n += 1
        bucket.positives += y
        bucket.probability_sum += p
        self.loss += (p - y) ** 2

    def report(self):
        bins = [{
            "low": low, "high": high, "n": b.n, "positives": b.positives,
            "mean_probability": b.probability_sum / b.n if b.n else None,
            "observed_frequency": b.positives / b.n if b.n else None,
        } for low, high, b in zip(BIN_EDGES, BIN_EDGES[1:], self.bins)]
        n = sum(b.n for b in self.bins)
        band = bins[BIN_EDGES.index(.65)]
        return {
            "n": n, "brier": self.loss / n if n else None,
            "mean_probability": math.fsum(b.probability_sum for b in self.bins) / n if n else None,
            "near_70": {**band, "support": "empty" if not band["n"] else
                        "sparse" if band["n"] < 30 else "descriptive"},
            "reliability": bins,
        }


def metrics(pairs):
    scores = Scores()
    for p, y in pairs:
        scores.update(p, y)
    return scores.report()


class ForecastSlice:
    """Score exactly the same selected observations for each fitted model."""

    def __init__(self):
        self.n = self.positives = 0
        self.models = defaultdict(Scores)

    def update(self, predictions, outcome):
        self.n += 1
        self.positives += outcome
        for name, p in predictions.items():
            self.models[name].update(p, outcome)

    def summary(self, model_names):
        models = {}
        for name in model_names:
            scored = self.models[name].report()
            models[name] = {key: scored[key] for key in ("brier", "mean_probability", "near_70")}
        return {
            "examples": self.n, "positives": self.positives,
            "constant_zero_brier": self.positives / self.n if self.n else None,
            "models": models,
        }


def day_name(number):
    return (date(1970, 1, 1) + timedelta(days=number)).isoformat()


def evaluate(rows, days, holdout_days=1, provenance="market", clock="receipt"):
    if holdout_days < 1:
        raise ValueError("holdout-days must be positive")
    if clock not in ("receipt", "exchange"):
        raise ValueError("unknown clock basis")
    ordered = sorted(days)
    train_days, test_days = ordered[:-holdout_days], ordered[-holdout_days:]
    train = [r for r in rows if r.ts_ns // DAY in train_days]
    test = [r for r in rows if r.ts_ns // DAY in test_days]
    online = ((r.online_probability, r.y) for r in rows if r.online_probability is not None)
    test_positives = sum(r.y for r in test)
    report = {
        "provenance": provenance, "clock": clock,
        "time_definition": ("UTC capture receipt time, nanoseconds" if clock == "receipt" else
                            "UTC exchange event time, nanoseconds. Origins use the wire-order prefix. "
                            "Collector receipt times are unavailable."),
        "horizon_ns": SECOND, "examples": len(rows), "positives": sum(r.y for r in rows),
        "days": [day_name(d) for d in ordered], "holdout_days_requested": holdout_days,
        "train_days": [day_name(d) for d in train_days], "test_days": [day_name(d) for d in test_days],
        "train_examples": len(train), "test_examples": len(test),
        "train_positives": sum(r.y for r in train), "test_positives": test_positives,
        "constant_zero_brier": test_positives / len(test) if test else None,
        "weighting": "One observation per eligible verified book message. One-second windows can overlap.",
        "prequential_frequency_all_days": metrics(online), "held_out": {}, "held_out_by_day": {},
    }
    if not train_days:
        report["status"] = "preliminary: insufficient UTC days for a later-day comparison"
        return report, None
    if not train or not test:
        report["status"] = "preliminary: no fully covered examples in one partition"
        return report, None
    model = fit(train, train_days[-1], provenance, clock)
    pooled = ForecastSlice()
    daily = {d: ForecastSlice() for d in test_days}
    spaced = ForecastSlice()
    next_origin_ns = -1
    for row in sorted(test, key=lambda r: r.ts_ns):
        day = row.ts_ns // DAY
        predictions = model.probabilities(row.x)
        pooled.update(predictions, row.y)
        daily[day].update(predictions, row.y)
        if row.ts_ns >= next_origin_ns:
            spaced.update(predictions, row.y)
            next_origin_ns = row.ts_ns + SECOND
    report["held_out"] = {name: scores.report() for name, scores in pooled.models.items()}
    report["held_out_by_day"] = {day_name(d): s.summary(pooled.models) for d, s in daily.items()}
    report["non_overlapping_holdout"] = {
        "selection": "Earliest covered holdout origin, then the earliest origin at or after the "
                     "last selected deadline, preserving input order at ties. Same fitted model.",
        **spaced.summary(pooled.models),
    }
    report["status"] = "later UTC days held out"
    if not model.logistic:
        report["status"] = "preliminary: one training class, fitted frequency only"
    elif provenance == "market":
        train_pos, test_pos = report["train_positives"], report["test_positives"]
        if min(train_pos, len(train) - train_pos, test_pos, len(test) - test_pos) < MIN_CLASS_SUPPORT:
            report["status"] = (f"preliminary: fewer than {MIN_CLASS_SUPPORT} observations of a class "
                                "in training or holdout")
    if provenance == "synthetic":
        report["status"] += " (synthetic pipeline demonstration)"
    return report, model


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path, nargs="+")
    parser.add_argument("--holdout-days", type=int, default=1)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--model", type=Path)
    args = parser.parse_args(argv)
    inputs = {p.resolve() for p in args.recordings}
    if len(inputs) != len(args.recordings):
        parser.error("a recording was supplied more than once")
    paths_in_use = set(inputs)
    for target in (args.report, args.model):
        if target is None:
            continue
        target = target.resolve()
        if target in paths_in_use or (
            target.exists() and any(path.exists() and target.samefile(path) for path in paths_in_use)
        ):
            parser.error("recording, report and model paths must be distinct")
        paths_in_use.add(target)
    manifests = [input_manifest(path) for path in args.recordings]
    if len({item["sha256"] for item in manifests}) != len(manifests):
        parser.error("two input files contain identical recording bytes")
    sources = {recording_provenance(p) for p in args.recordings}
    if len(sources) != 1:
        parser.error("evaluate market and synthetic recordings separately")
    clocks = {recording_clock(p) for p in args.recordings}
    if len(clocks) != 1:
        parser.error("evaluate receipt-clock and exchange-clock recordings separately")
    rows, days = [], set()
    for path, identity in zip(args.recordings, manifests):
        samples, observed = collect(iter_frames(path))
        if input_manifest(path) != identity:
            parser.error(f"recording changed during evaluation: {path}")
        rows.extend(samples)
        days.update(observed)
    report, model = evaluate(rows, days, args.holdout_days, sources.pop(), clocks.pop())
    report["inputs"] = manifests
    if args.model and model is not None:
        model.save(args.model)
        report["model_artifact"] = input_manifest(args.model)
    report["model_written"] = bool(args.model and model is not None)
    if args.report:
        _write_json(args.report, report)
    print(json.dumps(report, indent=2, allow_nan=False))
    if args.model and model is None:
        parser.exit(2, f"No model was written: {report['status']}\n")


if __name__ == "__main__":
    main()
