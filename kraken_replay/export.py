"""Package a short, verified recording into a browser-only offline replay."""

import argparse
import base64
import json
from pathlib import Path
import re
import tempfile

from .demo import Session, STATIC
from .frame_store import BLOCK_SIZE, compressed_blocks


# Decode only the requested chunk when seeking. The source data never leaves the file.
ADAPTER = """
const archive = JSON.parse(document.getElementById("replay-archive").textContent);
const times = archive.times.map(BigInt);
let loadedPage = -1;
let loadedRows;
async function archivedPage(number) {
  if (number !== loadedPage) {
    const bytes = Uint8Array.from(atob(archive.pages[number]), ch => ch.charCodeAt(0));
    const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
    loadedPage = number;
    loadedRows = new Response(stream).json();
  }
  return loadedRows;
}
window.replayData = async function (path) {
  const url = new URL(path, "https://replay.invalid/");
  if (url.pathname === "/api/session") return archive.session;
  if (url.pathname === "/api/seek") {
    const target = BigInt(url.searchParams.get("ns"));
    let low = 0, high = times.length;
    while (low < high) {
      const middle = Math.floor((low + high) / 2);
      if (times[middle] <= target) low = middle + 1;
      else high = middle;
    }
    return {index: Math.max(0, low - 1)};
  }
  if (url.pathname !== "/api/frames") throw Error("Unknown replay resource");
  const start = Number(url.searchParams.get("start"));
  const count = Math.max(1, Math.min(Number(url.searchParams.get("count") || 16), 32));
  const end = Math.min(times.length, start + count);
  const rows = [];
  for (let i = start; i < end;) {
    const page = Math.floor(i / archive.pageSize);
    const chunk = await archivedPage(page);
    const stop = Math.min(end, (page + 1) * archive.pageSize);
    rows.push(...chunk.slice(i % archive.pageSize, i % archive.pageSize + stop - i));
    i = stop;
  }
  return rows;
};
"""


def export(path, output, model=None):
    output = Path(output)
    inputs = [Path(path)] + ([Path(model)] if model is not None else [])
    for source in inputs:
        if output.resolve() == source.resolve() or (output.exists() and output.samefile(source)):
            raise ValueError("choose an HTML output distinct from the input recording and model")
    with tempfile.TemporaryDirectory(prefix="kraken-export-") as directory:
        session = Session(path, Path(directory) / "frames.sqlite", model)
        pages = [base64.b64encode(block).decode("ascii")
                 for block in compressed_blocks(session.index_path)]
        archive = {"session": session.info, "times": list(map(str, session.times)),
                   "pages": pages, "pageSize": BLOCK_SIZE}
    payload = json.dumps(archive, separators=(",", ":")).replace("<", "\\u003c")
    script = (f'<script type="application/json" id="replay-archive">{payload}</script>\n'
              + "<script>" + ADAPTER + "</script>\n"
              + "<script>" + (STATIC / "viewer.js").read_text(encoding="utf-8") + "</script>")
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    style = "<style>" + (STATIC / "style.css").read_text(encoding="utf-8") + "</style>"
    html, styles = re.subn(r'<link\b[^>]*\bhref="(?:/|\./)?style\.css"[^>]*>', lambda _: style, html)
    html, scripts = re.subn(r'<script\b[^>]*\bsrc="(?:/|\./)?viewer\.js"[^>]*></script>',
                            lambda _: "", html)
    if (styles, scripts) != (1, 1) or "</body>" not in html:
        raise ValueError("unexpected viewer asset references")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".replay-export-") as directory:
        pending = Path(directory) / "demo.html"
        pending.write_text(html.replace("</body>", script + "\n</body>"), encoding="utf-8")
        pending.replace(output)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recording", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", type=Path)
    args = parser.parse_args()
    print(export(args.recording, args.output, args.model))


if __name__ == "__main__":
    main()
