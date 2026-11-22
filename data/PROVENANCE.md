# BTC/USD public capture

`market.ndjson.gz` contains the 4,997 WebSocket messages from the archived opening of a Kraken BTC/USD session recorded by laimax17. Source: [laimax17/l2-orderbook-tca, tests/fixtures/sample.jsonl.gz](https://github.com/laimax17/l2-orderbook-tca/blob/main/tests/fixtures/sample.jsonl.gz). The upstream sample is distributed in an MIT-licensed repository. The license text is reproduced below.

The input gzip SHA-256 is `4ee2ff12b9f3a4256ec8a23cf257a9b8356eed3ec4dc39d6bc29f3ab83a0522d` (Git blob `6e5c63013a0e1e004f17a91395fece2d65c47966`). The JSONL wrapper maps each upstream `msg.payload` verbatim to `raw` and copies `recv_wall_ns` to `recv_ns`. The upstream header supplied the depth of 100. The two control events, connection and subscription at startup, carry no market observations and are omitted. There are no subsequent disconnects in this excerpt. All inbound messages are retained, including the original status, subscription acknowledgment and heartbeats. The packaged gzip SHA-256 is `6b5859629a3e43df2ff60bd4a566654dae77b3789f943c5299a9ec9eca00a08f`.

The first verified book snapshot arrived on 2026-08-30 at 02:24:23.183654 UTC. The last update arrived at 02:26:45.612830 UTC. The 142.429176-second interval contains 4,852 updates. The raw texts carry Kraken's exchange timestamps when provided. The replay timeline uses the upstream collector's UTC receipt clock, preserving its original precision. 

## Additional BTC/USD captures

`receipt-2026-08-01.ndjson.gz` retains all 377 inbound texts of the depth-10 archive from [jdardash/crossbook](https://github.com/jdardash/crossbook/blob/dd601c3de0874516f57b0863eef32026b2c08be1/tests/fixtures/kraken_btcusd_l2.cbcap). Its source SHA-256 is `cfec8332d4d6d5a1d9aab0eecfeacc12c238ab52e68ff139290363028c40f19b`. The book held a $0.10 spread throughout all 301 book observations, spanning 59.854 seconds. The CBCAP header records the UTC session start, and each message provides the collector's monotonic clock. The first arrival is aligned to that header for an approximate UTC origin. All later offsets use the original monotonic differences. The absolute arrival time carries the unknown startup delay; one-second durations are unchanged. Every envelope retains the original `capture_tick_ns`. The first also retains the original `source_start_utc_ns`.

### October 15 depth-25 capture

`receipt-2026-10-15.ndjson.gz` contains the entire five-minute BTC/USD fixture recorded by Moksh Siruvani's TickVault. The receipt view retains all 21,827 inbound messages verbatim and maps the original UTC nanosecond `recv_ts_ns` to `recv_ns`. The upstream archive has 21,829 consecutively numbered envelopes on one connection. Its two collector control records mark the initial connect and a duration-limit disconnect after the final message. There were no intervening disconnects, missing ingest sequence numbers or checksum failures. The largest silence between inbound messages was 1.002091 seconds. [Pinned raw archive](https://github.com/broiisapro/tickvault/blob/a40d79d244acf28c9e548b6880113d5d00f512ab/tests/fixtures/kraken_btc_5m.jsonl.zst) · [Upstream fixture manifest](https://github.com/broiisapro/tickvault/blob/a40d79d244acf28c9e548b6880113d5d00f512ab/tests/fixtures/fixtures.json)

One snapshot and 21,291 updates passed the venue CRC. The receipt view also includes 299 heartbeats, 233 trade messages, two subscription acknowledgments and one status message. Its verified book spans 299.862242 seconds. The matching exchange-clock view spans 299.889745 seconds and contains every original book message in wire order. The two views represent the same session. Its arrival and exchange timestamps provide distinct one-second targets. The source is included under its MIT license. [Upstream license](https://github.com/broiisapro/tickvault/blob/a40d79d244acf28c9e548b6880113d5d00f512ab/LICENSE)

| October 15 file | SHA-256 |
| --- | --- |
| Upstream `kraken_btc_5m.jsonl.zst` | `219e7f5066a52fd7d8ca0153f61f77583f0de9cb4a76cb73453df3a41ef478e9` |
| Packaged `receipt-2026-10-15.ndjson.gz` | `aacacf8f809fa8d2cac6c34e498aeaca91becbbe335bd7b6c5bd5e2b7623bdaa` |
| Packaged `research/2026-10-15.ndjson.gz` | `7f982dee7657472463d7898a8424aa5c4127fe6665129fead636214c21ce9399` |

## Exchange-clock research recordings

The four files in `research/` contain original snapshot/update texts, in wire order, with the UTC timestamp from each Kraken book message converted to integer `event_ns`. Each row carries `clock: "exchange"`. Every stream begins at a snapshot, exchange timestamps are nondecreasing, and every snapshot and update verifies against its recorded CRC. The August 30 and October 15 research files also have receipt-clock views. Each file is a brief excerpt of its UTC date.

| UTC date | Source | Depth | Book messages | Covered seconds | Source SHA-256 |
| --- | --- | ---: | ---: | ---: | --- |
| 2026-08-30 | [laimax17/l2-orderbook-tca](https://github.com/laimax17/l2-orderbook-tca/blob/main/tests/fixtures/sample.jsonl.gz) | 100 | 4,853 | 142.427523 | `4ee2ff12b9f3a4256ec8a23cf257a9b8356eed3ec4dc39d6bc29f3ab83a0522d` |
| 2026-10-04 | [erickb336/order-chaser](https://github.com/erickb336/order-chaser/blob/bac115cfea67f25523ffb50317f6640c7d3f7134/tests/fixtures/kraken-btcusd.jsonl) | 10 | 296 | 5.180737 | `71e752b709a61b6c0c678fca38a85178c96a22f31b48213c1e3acd16fa03ee72` |
| 2026-10-15 | [broiisapro/tickvault](https://github.com/broiisapro/tickvault/blob/a40d79d244acf28c9e548b6880113d5d00f512ab/tests/fixtures/kraken_btc_5m.jsonl.zst) | 25 | 21,292 | 299.889745 | `219e7f5066a52fd7d8ca0153f61f77583f0de9cb4a76cb73453df3a41ef478e9` |
| 2026-11-01 | [avmhdt/crypto-lob-alpha](https://github.com/avmhdt/crypto-lob-alpha/blob/47dec34674acdce8b9e507a5258133e396e659e8/tests/fixtures/kraken.jsonl) | 10 | 60 | 2.144407 | `5ed64c5e1ae38353139e06f9d5d93272297be8b507c1f177c8959d5988a3124b` |

## Upstream license notices

MIT License

Copyright (c) 2026 laimax17

Copyright (c) 2026 Josh Dardashti

Copyright (c) 2026 Erick Benitez-Ramos

Copyright (c) 2026 Moksh Siruvani

Copyright (c) 2026 avmhdt

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
