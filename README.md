# Kraken BTC/USD Replay

A Python engine rebuilds a BTC/USD order book from recorded WebSocket messages. In **11,778 of 26,493 simulated omissions**, the next update passed Kraken’s checksum with a price or quantity still wrong deeper in the book.

[Drop a message in the browser](https://dongos-ai.github.io/engineering-portfolio/#kraken) · [Download the offline demos](https://github.com/dongos-ai/kraken-replay/archive/refs/heads/main.zip) · [Replay engine](kraken_replay/core.py) · [Run the checks](#what-can-a-checksum-miss) · [Engineering portfolio](https://github.com/dongos-ai/engineering-portfolio)

## What can a checksum miss?

Run this in the extracted project directory with **Python 3.10+**. It uses only the standard library and the included recordings.

```sh
python scripts/check_replay.py
```

The [check](scripts/check_replay.py) replays 4,853 frames twice, then tests two missing updates from the August recording. A second, intact replay lets us see errors that a live reader could miss.

| Update removed | What the engine publishes |
|---|---|
| [Record 5, best ask](results/fault-drill.json) | The checksum fails at record 6. The engine withholds 4,847 more updates. A fresh snapshot from a later session restores agreement for all 296 frames. |
| [Record 2, deeper bid](results/deep-update.json) | The checksum passes at record 3. Bid 26 shows $78,027.20 instead of $78,026.80. The books match again at record 4. |

Kraken’s checksum covers the best ten levels per side. [Locally numbered recordings](#reconstruction-and-recovery) can also reveal a missing row below that cutoff.

### Would another missing message behave the same way?

Run `python scripts/check_omissions.py` to repeat the [experiment](kraken_replay/omissions.py). Each trial skips **one** update from a clean replay and scores the next book update. The last update of each recording has no successor and is excluded.

| Recording | Levels per side | Trials | Rejected by checksum | Matched clean book | Accepted with stale depth |
|---|---:|---:|---:|---:|---:|
| Aug 30 | 100 | 4,851 | 1,577 | 364 | 2,910 |
| Oct 4 | 10 | 294 | 253 | 41 | 0 |
| Oct 15 | 25 | 21,290 | 10,861 | 1,561 | 8,868 |
| Nov 1 | 10 | 58 | 52 | 6 | 0 |
| **Total** | | **26,493** | **12,743** | **1,972** | **11,778** |

The engine saves the immutable book before each update and feeds the following message into that copy. This takes at most two passes through each message and keeps a constant number of books in memory. A [regression test](tests/test_omissions.py) compares the shortcut with restarting the replay for each omission on short excerpts.

In every accepted mismatch, the first ten levels on each side matched exactly. The [counts](results/omissions.json) describe injected faults in four 2026 recordings with different depths and market conditions. They cannot estimate live packet loss or how long an error would persist.

## Try a forecast

Extract the [demo ZIP](https://github.com/dongos-ai/kraken-replay/archive/refs/heads/main.zip) and open **Forecast.html** in a desktop browser. Enter **2497** in the frame field, press **Go**, then **Reveal outcome at +1s**. The bid and ask start ten cents apart. One second later the gap is a dollar. You can switch models on the same frame without changing the observed outcome.

![Offline viewer at frame 2,497 with the verified bid and ask, a logistic forecast and the wider spread revealed one second later](docs/forecast.png)

## What the tests show

- **Replay accuracy.** Two passes produced the same trace across [4,853 verified frames](results/determinism.json). Dropping one update triggered a mismatch. After a fresh snapshot, all 296 recovered frames matched a clean replay.
- **Performance.** On one Windows desktop, incremental updates reached [32,665 and 33,650 verified updates per second](#profiling-and-benchmarking) in two runs. Neither measurement includes network latency.
- **Forecast limits.** The [three held-out dates](#preliminary-real-market-results) contained 113 widening events in 21,290 overlapping examples. Using non-overlapping windows left just one event in 282 windows. The model ranking changed with the sampling rule.

## Open the demo

All three HTML files run locally without Python, a server or an account. GitHub displays the files as source code. Use the extracted copies to interact with them.

| Open | What you can inspect |
| --- | --- |
| [Replay.html](Replay.html) | 142 seconds of real BTC/USD activity at depth 100. The starting frame removes a bid at $78,049.60 and widens the spread to $3.90. The forecast uses the frequency among outcomes already observable in this session. |
| [Forecast.html](Forecast.html) | Five minutes from October 15, held out of training. Go to **frame 2,497** and select **Reveal outcome at +1s**. The observed spread goes from **$0.10 to $1.00**. Switch models to see what each predicted from the original book. |
| [Synthetic.html](Synthetic.html) | A separately labeled simulation that opens near a 70% logistic forecast on the held-out day. Seek across a recording break to see the book and forecast clear. |

Press **Space** to play or pause. The arrow keys step one atomic book message. Enter a frame number or elapsed time to jump. Between events, the ladder shows the last observable book and the online baseline uses only outcomes matured by the cursor. The optional outcome reveal uses that exact cursor plus one second. Revealing the outcome does not feed it back into the model. Missing coverage clears the book or marks the outcome unavailable.

## Run from source

Use Python 3.10 or later. Run these commands in the extracted project directory. The replay engine, checksum verification, viewer and inference use the Python standard library.

```sh
python -m kraken_replay.verify data/market.ndjson.gz
python -m kraken_replay.demo data/market.ndjson.gz
```

Open the localhost address printed by the viewer, normally http://127.0.0.1:8765. The server indexes the recording and binds to the loopback interface. To inspect the held-out model, run the following command.

```sh
python -m kraken_replay.demo data/research/2026-10-15.ndjson.gz --model results/market-model.json
```

### Record a new session

```sh
python -m pip install ".[live]"
python -m kraken_replay.record captures/day-1.ndjson.gz --seconds 3600
python -m kraken_replay.verify captures/day-1.ndjson.gz
```

The recorder requests a depth-10 BTC/USD snapshot at `wss://ws.kraken.com/v2`. It flushes every inbound text message to disk before verification, including control messages. A new local recording uses a monotonic receipt clock anchored to UTC at startup. Each run creates a new file. Connection errors, a missing initial snapshot, message timeouts and checksum failures trigger a gap marker and a new subscription requesting a fresh snapshot. The recorder retries within the specified duration.

The bundled data came from public archives. The build environment could not resolve the live Kraken hostname. Recorder tests drive the same subscription and reconnect loop with a scripted transport. A successful live handshake from this environment remains unverified.

### Test, fit and export

```sh
python -m pip install ".[ml]"
python -m unittest discover -s tests -v

# Optional. Save new fits and exports separately from the reference files.
python -c "from pathlib import Path; Path('captures').mkdir(exist_ok=True)"
python -m kraken_replay.ml data/research/2026-08-30.ndjson.gz data/research/2026-10-04.ndjson.gz data/research/2026-10-15.ndjson.gz data/research/2026-11-01.ndjson.gz --holdout-days 3 --report captures/market-research.json --model captures/market-model.json
python -m kraken_replay.ml data/receipt-2026-08-01.ndjson.gz data/market.ndjson.gz data/receipt-2026-10-15.ndjson.gz --holdout-days 2 --report captures/market-receipt.json
python -m kraken_replay.ml data/scenario.ndjson.gz --report captures/scenario.json --model captures/scenario-model.json
python -m kraken_replay.export data/market.ndjson.gz captures/Replay.html
python -m kraken_replay.export data/research/2026-10-15.ndjson.gz captures/Forecast.html --model captures/market-model.json
python -m kraken_replay.export data/scenario.ndjson.gz captures/Synthetic.html --model captures/scenario-model.json
```

NumPy is used to fit the logistic and boosted models. Model files are plain JSON. The demo accepts a model only for compatible time and data sources, and offers fitted predictions only on UTC dates strictly later than its last training date. For new research, pass distinct recorded files collected on different days to the same ML command. Each file is its own coverage boundary. The fit materializes feature rows in memory. The browser export is intended for short excerpts.

The [CI workflow](.github/workflows/verify.yml) builds a wheel, imports the installed package from an isolated interpreter, checks the saved trace, exports a real held-out session and runs the tests. The matrix targets Windows and Linux on Python 3.10 and 3.14. An optional Playwright check opens all three HTML files with network requests disabled. With Node, Playwright and Chromium installed, run `node scripts/check_offline_viewer.cjs`.

## Reconstruction and recovery

The reference engine parses JSON fractions as `Decimal`, applies repeated updates in wire order, deletes zero-quantity levels and truncates each side to the subscribed depth. It computes the unsigned CRC32 over the best ten asks followed by the best ten bids. Kraken's formatting rule preserves trailing zeros. CRC agreement covers those top ten levels on each side. At depth 100 the deeper levels still come from the captured updates and have no independent exchange checksum.

The engine publishes an immutable book only after verification. A checksum failure or crossed book clears the state and suppresses deltas until a fresh snapshot passes. New local recordings number every received envelope, including control and gap records. A missing interior ordinal reveals an omission even when a changed level lies below the top ten. This protects saved rows when a later ordinal survives. The archive cannot certify a missing tail or a frame lost before the collector received it.

**Reproduce a missing update.** This drill drops one message from the book-only August capture. It changes the $78,060.00 best ask from 6.49112032 to 6.45914992 BTC. The next update computes **698118805** against Kraken's **2539274884**. The engine withholds the remaining **4,847** updates. The drill then supplies the actual snapshot from a separate October session and verifies that all **296** recovered frames match a clean replay of that session. The separate dates are intentional. [Fault drill output](results/fault-drill.json)

```sh
python -m kraken_replay.drill data/research/2026-08-30.ndjson.gz data/research/2026-10-04.ndjson.gz --drop-record 5
```

Changing `--drop-record` to `2` demonstrates a blind spot in this archived capture. The omitted change never causes a top-ten checksum mismatch, so the individual drill exits nonzero. The `undetected_divergence` field counts subsequent published books that differ in price or quantity and records the first differing level. The dropped message itself is excluded. A separate regression covers the same kind of omission in a numbered recording.

**Determinism.** Two independent passes verified one snapshot and 4,852 updates with zero mismatches. SHA-256 covers every published book, exact quantities, decoded change list, capture timestamp, segment and integrity event. Both passes produced `672ff42cc2f2518c8d0abc141b7637b579d6e7d07b02a124722de223dd3a1a81`. The input and state-trace digests serve different purposes. [Verification output](results/determinism.json)

`verify` reports replay identity and coverage separately. Two passes may reproduce the same broken recording. The command exits nonzero on an integrity failure, missing verified book or unresolved final interruption. A declared connection gap followed by a verified snapshot is accepted and marked as segmented coverage. A seeded integer implementation independently checks reconstruction, ordering, implicit evictions, checksums and changes across 350 generated messages.

## What the forecast measures

One origin is created after each verified two-sided snapshot or update. For an origin at time **t**, the target is **1** when the spread observed as of **t + 1,000,000,000 nanoseconds** is strictly greater than the origin spread. An unchanged or tighter spread is **0**. The target uses the last book at or before the deadline, including the final wire-order update tied at that timestamp. Widening and narrowing again within the second can yield a zero label.

The label queue discards uncovered horizons at a file end, gap, checksum failure, new snapshot or UTC-day boundary. A target needs coverage through its deadline. The online frequency display uses only labels whose deadlines have already passed and resets after a break. A warmup with no resolved labels shows an unavailable forecast.

The fitted baseline is the mean training label. Logistic regression uses training-only standardization and L2 regularization. The small tree ensemble uses up to 32 depth-one trees with Bernoulli loss and a 0.10 learning rate. Features use only the verified book at the decision frame: USD spread, best-level and five-level quantity imbalance, log size at each best quote, and distance to the next bid and ask. Exact decimals are converted to floating-point features only after reconstruction. All model choices are fixed before evaluation.

### Preliminary real-market results

The models trained on **August 30 only**. The [archived model](results/market-model.json) has SHA-256 `6404b251a4eee5a232104b4e1864881998dd6cee883d7eec29b8bf807f09d818`. The first evaluation covered October 4 and November 1. October 15 was subsequently added as a full held-out capture before inspecting its labels. Repeating the fit in the original environment produced the same model bytes. The files retain their original line endings so the recorded hashes can be checked. A refit on a different platform can vary in floating-point rounding. Each UTC date is represented by a short excerpt. All predictions here use Kraken's exchange-event clock.

| UTC date | Role | Eligible predictions | Wider at exactly +1s |
| --- | --- | ---: | ---: |
| Aug 30, 2026 | Train | 4,813 | 1 |
| Oct 4, 2026 | Test | 67 | 0 |
| Oct 15, 2026 | Test | 21,199 | 113 |
| Nov 1, 2026 | Test | 24 | 0 |

| Forecast | Brier per book event ↓ | Mean predicted probability | Brier on non-overlapping windows ↓ |
| --- | ---: | ---: | ---: |
| Constant zero | 0.00530766 | 0% | 0.00354610 |
| Training-day frequency | 0.00530549 | 0.0208% | **0.00354467** |
| Logistic regression | 0.00530236 | 0.0378% | 0.00354538 |
| Boosted trees | **0.00530140** | 0.0601% | 0.00354629 |

The observed event-weighted rate was **0.5308%**. Even the tree model underestimated it by roughly ninefold. Its Brier advantage over training-day frequency was **0.00000409**. Sampling the earliest eligible origin, then waiting at least one second between origins, leaves 282 windows with one widening event. The frequency baseline wins that comparison. The ranking depends on how a burst of correlated updates is counted. The excerpt provides insufficient evidence of a stable forecasting advantage.

Brier is the mean squared difference between forecast probability and the binary outcome. No real holdout forecast fell between 65% and 75%, so **70% market calibration remains unmeasured**. The report records counts, mean forecast, observed rate and Brier by date, along with all reliability bins and input hashes. [Market holdout report](results/market-research.json)

**Clock sensitivity.** The same October 15 payloads yielded **127** widening labels on the collector's receipt clock and **113** on the exchange clock. Network delay shifts which quote is observable at each exact deadline. The independent receipt-time experiment trained on the August 1 excerpt (zero positives), held out August 30 and October 15, and could fit only the frequency baseline. Its Brier was **0.00488236** over 26,012 origins. The two clock views are never pooled. [Receipt-clock report](results/market-receipt.json)

### Calibration exercise on the synthetic fixture

The generator simulates three roughly three-minute sessions on February 10–12, 2025. The first two train the models. February 12 contributes 1,790 holdout origins, including 209 wider outcomes. The generator includes a relationship between quote size and simulated spread changes. These results measure the pipeline on that constructed process.

| Model | Synthetic holdout Brier ↓ | Mean forecast in 70% band | Observed wider | Support |
| --- | ---: | ---: | ---: | ---: |
| Training-day frequency | 0.10313 | — | — | 0 |
| Logistic regression | 0.06934 | 69.8% | 62.1% | 90 / 145 |
| Boosted trees | 0.07585 | — | — | 0 |

In the selected band, logistic regression overpredicted the observed rate by about **7.7 percentage points**. Adjacent one-second outcomes overlap. The 145 predictions are correlated observations from one short simulated session. [Synthetic reliability report](results/scenario.json)

## Profiling and benchmarking

```sh
python -m kraken_replay.bench profile data/market.ndjson.gz --engine full-diff --limit 16
python -m kraken_replay.bench run data/market.ndjson.gz --engine full-diff --expect-report results/benchmark-final.json --warmup 1 --repeats 5
python -m kraken_replay.bench run data/market.ndjson.gz --engine incremental --expect-report results/benchmark-final.json --warmup 1 --repeats 5
```

The fixed input is a 108,701-byte gzip file with SHA-256 `6b5859629a3e43df2ff60bd4a566654dae77b3789f943c5299a9ec9eca00a08f`. The first Python implementation spent 0.453 seconds computing full-book changes during a 0.829-second profiled replay. The incremental version compares only touched and depth-evicted levels. Both implementations are runnable and must produce identical full-state and change hashes. [Original profile](results/profile-before.txt)

| Implementation | Median verified updates/s, two runs | p99 per update, two runs |
| --- | ---: | ---: |
| Full-book diff control | 27,204 / 23,989 | 80.3 / 89.3 µs |
| Incremental diff | **32,665 / 33,650** | **60.7 / 57.6 µs** |

Measurements used a Ryzen 7 9800X3D, Windows 11 and CPython 3.12.14. Four fresh processes ran in full-diff, incremental, incremental, full-diff order. Each used one warmup, five throughput passes, and five separate latency passes. Throughput includes warm-cache reads, gzip, both JSON layers, snapshots, control messages, CRC and diff creation. Latency times `Engine.feed` for accepted updates, excluding disk reads, network, ML and rendering. Each process's nearest-rank p99 uses 24,260 observations. Treat these as local Python measurements on one short archive.

[Runnable reference profile](results/profile-full-diff.txt) · [Incremental profile](results/profile-final.txt) · [Reference timings](results/benchmark-full-diff.json) · [Incremental timings](results/benchmark-final.json) · [Reversed-order runs](results/benchmark-order-check.json)

**Cost of random access.** Storing every viewer row as uncompressed SQLite text took 26,710,016 bytes for the 4,853-frame depth-100 clip. Storing the identical rows in 76 independently compressed blocks took 1,335,296 bytes, a 95.0% reduction. The timestamp index uses binary search. A standard viewer request for up to 32 adjacent frames decompresses at most two 64-frame blocks. The standalone HTML embeds the same blocks, preserving exact decimal strings and avoiding a second compression pass.

## Code and data

| Path | Responsibility |
| --- | --- |
| `kraken_replay/core.py`, `verify.py`, `drill.py` | Reconstruct the book, audit integrity and continuity, reproduce a missing-update failure |
| `kraken_replay/record.py` | Subscribe, capture raw messages, record interruptions and reconnect |
| `kraken_replay/ml.py` | Build labels, fit models, gate forecasts by training date and measure calibration |
| `kraken_replay/demo.py`, `frame_store.py`, `static/`, `export.py` | Index, seek, inspect and package an independently browsable session |
| `kraken_replay/bench.py` | Profile the hot path and measure fixed-input throughput and p99 latency |
| `scripts/make_scenario.py` | Regenerate the labeled synthetic fixture with an independent CRC implementation |

Recordings use newline-delimited JSON envelopes. A receipt-clock message stores `kind="raw"`, integer `recv_ns`, subscription `depth` and verbatim `raw` text. An exchange-clock message stores `clock="exchange"` and integer `event_ns`. A `gap` envelope includes a reason. The engine preserves wire order and rejects clock switches or timestamp regressions.

Archived raw captures, clock conventions, licenses and upstream hashes are documented in [data provenance](data/PROVENANCE.md). Exchange behavior follows the [Kraken Level 2 specification](https://docs.kraken.com/exchange/api-reference/spot-websocket-v2/book) and [checksum guide](https://docs.kraken.com/exchange/guides/websockets/book-checksum-v2).
