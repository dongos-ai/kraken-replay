"use strict";

const $ = id => document.getElementById(id);
const node = (tag, text, cls) => {
  const el = document.createElement(tag);
  if (text != null) el.textContent = text;
  if (cls) el.className = cls;
  return el;
};
const names = {frequency: "Train-day frequency", logistic: "Logistic regression", boosted_tree: "Boosted trees"};
const pageSize = 16;
const pages = new Map();
const oneSecond = 1000000000n;
const oneDay = 86400n * oneSecond;
let session, current, cursorNs, startNs, durationNs, timer;
let generation = 0, playing = false, anchorNs, anchorWall, playbackSpeed;
let requestedIndex = null;

async function getJSON(path) {
  if (window.replayData) return window.replayData(path);
  const response = await fetch(path);
  if (!response.ok) throw new Error("Unable to read the requested frame (" + response.status + ").");
  return response.json();
}

function error(message) {
  $("error").textContent = message;
  $("error").hidden = false;
}

async function frameAt(index) {
  const base = Math.floor(index / pageSize) * pageSize;
  if (!pages.has(base)) {
    if (pages.size >= 5) pages.delete(pages.keys().next().value);
    pages.set(base, getJSON("/api/frames?start=" + base + "&count=" + pageSize)
      .catch(e => { pages.delete(base); throw e; }));
  }
  return (await pages.get(base))[index - base];
}

function decimalText(raw) {
  if (raw == null) return "—";
  const [whole, fraction] = raw.split(".");
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",") + (fraction == null ? "" : "." + fraction);
}

function exactSeconds(ns) {
  const fraction = (ns % 1000000000n).toString().padStart(9, "0").replace(/0+$/, "");
  return (ns / 1000000000n).toString() + (fraction ? "." + fraction : "");
}

function captureTime(ns) {
  const d = new Date(Number(ns / 1000000n)).toISOString();
  const fraction = (ns % 1000000000n).toString().padStart(9, "0");
  return [d.slice(0, 10), d.slice(11, 19) + "." + fraction];
}

function ladder(side, rows, changes, maxQty) {
  const tbody = $(side === "bid" ? "bids" : "asks");
  const changed = new Set(changes.filter(c => c[0] === side).map(c => c[1]));
  const fragment = document.createDocumentFragment();
  for (const [price, qty] of rows.slice(0, Number($("depth").value))) {
    const tr = node("tr", null, changed.has(price) ? "changed" : "");
    tr.style.setProperty("--bar", (100 * Number(qty) / (maxQty || 1)) + "%");
    tr.append(node("td", decimalText(price)), node("td", qty));
    fragment.append(tr);
  }
  tbody.replaceChildren(fragment);
}

function book(frame) {
  $("best-bid").textContent = decimalText(frame.bids[0]?.[0]);
  $("best-ask").textContent = decimalText(frame.asks[0]?.[0]);
  $("spread").textContent = decimalText(frame.spread);
  const depth = Number($("depth").value);
  const maxQty = Math.max(0, ...[...frame.bids.slice(0, depth), ...frame.asks.slice(0, depth)].map(row => Number(row[1])));
  ladder("bid", frame.bids, frame.changes, maxQty);
  ladder("ask", frame.asks, frame.changes, maxQty);
  const verified = frame.kind === "snapshot" || frame.kind === "update";
  $("book-warning").hidden = verified;
  $("book-warning").textContent = verified ? "" : (frame.reason || "Awaiting a fresh verified snapshot.");
  $("crc-state").textContent = verified ? "CRC32 verified" : "Book unavailable";
  $("checksum-led").className = verified ? "ok" : "bad";
  $("checksum").textContent = frame.checksum == null ? "—" : String(frame.checksum);
}

function probabilityText(p) {
  if (p == null) return "—";
  const percent = p * 100;
  if (percent > 0 && percent < 0.001) return percent.toExponential(1) + "%";
  if (percent > 0 && percent < 1) return Number(percent.toPrecision(2)) + "%";
  if (percent > 99.9 && percent < 100) return ">99.9%";
  return percent.toFixed(1) + "%";
}

function forecast(frame) {
  const key = $("model").value;
  const p = frame.probabilities[key];
  $("prob").textContent = probabilityText(p);
  $("meter-value").style.width = (p == null ? 0 : p * 100) + "%";
  if (frame.kind !== "snapshot" && frame.kind !== "update") {
    $("support").textContent = "Waiting for a verified book.";
  } else if (frame.spread == null) {
    $("support").textContent = "A spread forecast needs both sides of the book.";
  } else if (frame.coverage == null) {
    $("support").textContent = "No continuous forecast coverage at this cursor.";
  } else if (key === "online") {
    $("support").textContent = p == null ? "Waiting for the first one-second outcome to mature."
      : frame.support.toLocaleString("en-US") + " resolved one-second outcomes in this segment and UTC day.";
  } else {
    const fit = session.training;
    const hasCounts = Number.isInteger(fit.samples) && Number.isInteger(fit.wider);
    const sparse = hasCounts && Math.min(fit.wider, fit.samples - fit.wider) < fit.minClassSupport;
    const prefix = !session.synthetic && sparse ? "Preliminary estimate. " : "";
    const counts = hasCounts ? " · " + fit.wider.toLocaleString("en-US") + " wider out of " +
      fit.samples.toLocaleString("en-US") + " training outcomes." : ".";
    $("support").textContent = p == null ? "Available after the final training day, " + fit.through + " UTC."
      : prefix + "Trained through " + fit.through + " UTC" + counts;
  }
}

function changes(frame) {
  const fragment = document.createDocumentFragment();
  for (const [side, price, before, after] of frame.changes) {
    const tr = node("tr");
    tr.append(node("td", side === "bid" ? "Bid" : "Ask", side), node("td", decimalText(price)),
      node("td", before ?? "—"), node("td", after ?? "Removed", after == null ? "ask" : ""));
    fragment.append(tr);
  }
  $("changes").replaceChildren(fragment);
  $("change-count").textContent = frame.changes.length;
  $("empty-diff").hidden = frame.changes.length > 0;
  $("empty-diff").textContent = frame.kind === "snapshot" ? "Fresh snapshot establishes the book."
    : frame.kind === "update" ? "No net level changes in this update." : "Awaiting a fresh snapshot.";
  $("event-kind").textContent = cursorNs > BigInt(frame.ns) && !boundary(frame) ? "Last " + frame.kind : frame.kind;
  $("segment").textContent = "Segment " + frame.segment;
}

function boundary(frame) {
  return ["gap", "mismatch", "waiting"].includes(frame.kind);
}

function activity() {
  if (!session) return;
  const canvas = $("activity");
  const ratio = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = Math.round(w * ratio);
  canvas.height = Math.round(h * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  const values = session.activity;
  const peak = Math.log1p(Math.max(1, ...values));
  const progress = Number($("timeline").value) / Number($("timeline").max);
  const pitch = w / values.length;
  values.forEach((n, i) => {
    const height = 3 + (h - 5) * Math.log1p(n) / peak;
    ctx.fillStyle = (i + 0.5) / values.length <= progress ? "#87aec4" : "#39434b";
    ctx.fillRect(i * pitch, h - height, Math.max(1, pitch - 2), height);
  });
}

function render(frame, displayNs = BigInt(frame.ns)) {
  current = frame;
  cursorNs = displayNs;
  const [date, clock] = captureTime(displayNs);
  $("clock").textContent = clock;
  $("date").textContent = date + (session.clock === "exchange" ? " UTC · exchange event time" : " UTC · captured arrival time");
  if (document.activeElement !== $("frame-num")) $("frame-num").value = frame.index + 1;
  if (document.activeElement !== $("elapsed")) $("elapsed").value = exactSeconds(displayNs - startNs);
  $("timeline").value = String(durationNs ? (displayNs - startNs) * 1000000n / durationNs : 0n);
  $("timeline").setAttribute("aria-valuetext", exactSeconds(displayNs - startNs) + " seconds, frame " + (frame.index + 1));
  $("prev").disabled = frame.index === 0 && displayNs === BigInt(frame.ns);
  $("next").disabled = frame.index === session.count - 1;
  book(frame);
  forecast(frame);
  $("reveal").setAttribute("aria-expanded", "false");
  $("reveal").disabled = frame.coverage == null;
  $("outcome").hidden = true;
  changes(frame);
  activity();
  if (!playing) {
    const probability = $("prob").textContent;
    $("replay-announcement").textContent = "Frame " + (frame.index + 1) + ", " + frame.kind +
      ", " + frame.changes.length + " changed levels. " +
      (probability === "—" ? "Forecast unavailable." : "Forecast " + probability + ".");
  }
}

function pause() {
  playing = false;
  requestedIndex = null;
  clearTimeout(timer);
  generation += 1;
  $("play-state").textContent = "Paused";
  $("play-state").classList.remove("playing");
  $("play-label").textContent = "Play";
  $("play").firstElementChild.className = "play-icon";
}

async function jump(index) {
  if (!session) return;
  pause();
  const token = generation;
  requestedIndex = Math.max(0, Math.min(session.count - 1, index));
  try {
    const f = await frameAt(requestedIndex);
    if (token === generation) { requestedIndex = null; render(f); }
  } catch (e) {
    if (token === generation) { requestedIndex = null; error(e.message); }
  }
}

function step(direction) {
  if (!current) return;
  // When the cursor is between messages, its preceding event is the current book.
  const offset = requestedIndex == null && direction < 0 && cursorNs > BigInt(current.ns) ? 0 : direction;
  return jump((requestedIndex ?? current.index) + offset);
}

async function asOf(ns) {
  const answer = await getJSON("/api/seek?ns=" + ns);
  const f = await frameAt(answer.index);
  if (ns === BigInt(f.ns) || boundary(f) || f.index === session.count - 1) return f;
  const next = await frameAt(f.index + 1);
  if (boundary(next) || next.segment !== f.segment) {
    return {...f, kind: "gap", coverage: null, checksum: null, bids: [], asks: [], changes: [], spread: null,
      probabilities: {}, support: 0, reason: "No verified coverage between this frame and the recorded interruption."};
  }
  if (f.coverage == null || next.coverage !== f.coverage) {
    return {...f, coverage: null, probabilities: {}, support: 0};
  }
  let support = f.support, wider = f.wider;
  for (const [deadline, outcome] of next.maturities) {
    if (BigInt(deadline) >= ns) break;
    support++;
    wider += outcome;
  }
  return {...f, support, wider, probabilities: {...f.probabilities, online: support ? wider / support : null}};
}

async function seek(ns) {
  pause();
  const token = generation;
  const clipped = ns < startNs ? startNs : ns > startNs + durationNs ? startNs + durationNs : ns;
  try {
    const f = await asOf(clipped);
    if (token === generation) render(f, clipped);
  } catch (e) { error(e.message); }
}

function spreadDirection(start, end) {
  const [a, af = ""] = start.split("."), [b, bf = ""] = end.split(".");
  const precision = Math.max(af.length, bf.length);
  const oldTicks = BigInt(a + af.padEnd(precision, "0"));
  const newTicks = BigInt(b + bf.padEnd(precision, "0"));
  if (newTicks > oldTicks) return "Wider";
  return newTicks < oldTicks ? "Tighter" : "Unchanged";
}

async function revealOutcome() {
  if (!current || current.coverage == null) return;
  if (playing) pause();
  const origin = current, from = cursorNs, target = from + oneSecond;
  const result = $("outcome");
  if (!result.hidden) {
    result.hidden = true;
    $("reveal").setAttribute("aria-expanded", "false");
    return;
  }
  let message = "The recording ends before this one-second horizon.";
  try {
    if (from / oneDay !== target / oneDay) {
      message = "This horizon crosses a UTC day boundary.";
    } else if (target <= startNs + durationNs) {
      const future = await asOf(target);
      message = future.coverage !== origin.coverage ? "The recording does not cover this one-second horizon continuously."
        : spreadDirection(origin.spread, future.spread) + " at " + captureTime(target)[1] + " UTC. Spread $" +
          decimalText(origin.spread) + " → $" + decimalText(future.spread) + ".";
    }
    if (current !== origin || from !== cursorNs) return;
    result.textContent = message;
    result.hidden = false;
    $("reveal").setAttribute("aria-expanded", "true");
  } catch (e) { error(e.message); }
}

async function scheduleNext(token) {
  if (token !== generation || !playing) return;
  if (current.index === session.count - 1) { pause(); return; }
  try {
    const f = await frameAt(current.index + 1);
    if (token !== generation || !playing) return;
    const crossing = boundary(f) || boundary(current) || f.segment !== current.segment;
    const due = crossing ? performance.now()
      : anchorWall + Number(BigInt(f.ns) - anchorNs) / 1e6 / playbackSpeed;
    timer = setTimeout(() => {
      if (token !== generation || !playing) return;
      render(f);
      if (boundary(f)) pause();
      else {
        if (crossing) { anchorWall = performance.now(); anchorNs = BigInt(f.ns); }
        scheduleNext(token);
      }
    }, Math.max(0, due - performance.now()));
  } catch (e) { pause(); error(e.message); }
}

async function toggle() {
  if (!current) return;
  if (playing) return seek(runningTime());
  if (current.index === session.count - 1) await jump(0);
  playing = true;
  $("play-state").textContent = "Playing";
  $("play-state").classList.add("playing");
  $("play-label").textContent = "Pause";
  $("play").firstElementChild.className = "playing-icon";
  anchorNs = cursorNs;
  anchorWall = performance.now();
  playbackSpeed = Number($("speed").value);
  scheduleNext(++generation);
}

function runningTime() {
  return anchorNs + BigInt(Math.floor((performance.now() - anchorWall) * playbackSpeed * 1e6));
}

$("play").onclick = toggle;
$("prev").onclick = () => step(-1);
$("next").onclick = () => step(1);
$("reveal").onclick = revealOutcome;
$("depth").onchange = () => current && book(current);
$("model").onchange = () => current && forecast(current);
$("speed").onchange = () => {
  if (!playing) return;
  anchorNs = runningTime();
  anchorWall = performance.now();
  playbackSpeed = Number($("speed").value);
  clearTimeout(timer);
  scheduleNext(++generation);
};
$("timeline").max = "1000000";
$("timeline").oninput = () => session && seek(startNs + durationNs * BigInt($("timeline").value) / 1000000n);
$("timeline").onkeydown = e => {
  if (!current) return;
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    e.preventDefault();
    step(e.key === "ArrowLeft" ? -1 : 1);
  }
};
$("jump-index").onsubmit = async e => {
  e.preventDefault();
  const index = Number($("frame-num").value) - 1;
  await jump(index);
  if (current) $("frame-num").value = current.index + 1;
};
$("jump-time").onsubmit = async e => {
  e.preventDefault();
  if (!session) return;
  const [whole, fraction = ""] = $("elapsed").value.split(".");
  const value = BigInt(whole) * 1000000000n + BigInt(fraction.padEnd(9, "0"));
  await seek(startNs + value);
  if (current) $("elapsed").value = exactSeconds(cursorNs - startNs);
};
document.addEventListener("keydown", e => {
  if (!current || e.altKey || e.ctrlKey || e.metaKey || /INPUT|SELECT|TEXTAREA/.test(e.target.tagName)) return;
  if (e.code === "Space" && e.target.tagName !== "BUTTON") { e.preventDefault(); toggle(); }
  if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
    e.preventDefault(); step(e.key === "ArrowLeft" ? -1 : 1);
  }
});
window.addEventListener("resize", activity);

async function initialize() {
  session = await getJSON("/api/session");
  startNs = BigInt(session.start);
  durationNs = BigInt(session.end) - startNs;
  $("source").textContent = session.synthetic ? "Synthetic scenario · simulated prices" : session.source;
  $("file").textContent = session.file;
  $("count").textContent = session.count.toLocaleString("en-US");
  $("frame-num").max = session.count;
  $("depth-tag").textContent = "L2 · " + session.depth;
  if (session.model) {
    for (const value of session.modelKeys) $("model").add(new Option(names[value], value));
    $("model").value = session.initialModel || "online";
  }
  await jump(session.initial);
}
initialize().catch(e => error(e.message));
