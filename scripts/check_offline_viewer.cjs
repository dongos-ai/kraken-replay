// Optional portfolio smoke test. With Playwright and Chromium installed, run
// node scripts/check_offline_viewer.cjs [directory-containing-the-three-exports]
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require("playwright");

const root = path.resolve(process.argv[2] || path.join(__dirname, ".."));
const executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH;

async function seekTime(page, seconds) {
  await page.getByLabel("Elapsed", { exact: true }).fill(seconds);
  await page.getByRole("button", { name: "Go to elapsed time" }).click();
  await page.waitForFunction(s => document.querySelector("#timeline")
    .getAttribute("aria-valuetext").startsWith(s + " seconds,"), seconds);
}

async function open(page, filename) {
  await page.goto(pathToFileURL(path.join(root, filename)).href);
  await page.waitForFunction(() => document.querySelector("#count").textContent !== "-"
    && document.querySelector("#bids").rows.length > 0);
}

async function main() {
  const browser = await chromium.launch({ executablePath, headless: true });
  try {
    const context = await browser.newContext({ offline: true });
    const page = await context.newPage();
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", request => {
      if (/^https?:/.test(request.url())) errors.push("External request: " + request.url());
    });
    const reveal = page.getByRole("button", { name: "Reveal outcome at +1s" });
    const next = page.getByRole("button", { name: "Next frame" });
    await open(page, "Replay.html");
    await reveal.click();
    await page.getByText(/Tighter at .*\$3\.9.*\$0\.1/).waitFor();
    await seekTime(page, "1");
    assert.equal(await page.locator("#prob").textContent(), "—");
    await seekTime(page, "1.000000001");
    await page.getByText(/^1 resolved one-second outcome/).waitFor();
    const index = Number(await page.locator("#frame-num").inputValue());
    await page.getByRole("button", { name: "Previous frame" }).click();
    await page.waitForFunction(() => document.querySelector("#elapsed").value !== "1.000000001");
    assert.equal(Number(await page.locator("#frame-num").inputValue()), index);
    // Two steps can be requested before the asynchronous chunk reader resolves.
    await next.evaluate(button => { button.click(); button.click(); });
    await page.waitForFunction(wanted => Number(document.querySelector("#frame-num").value) === wanted, index + 2);
    // Pause 50 ms into the known 209.734 ms interval between frames 2 and 3.
    await seekTime(page, "0.005478");
    await page.clock.install({ time: new Date("2026-01-01T00:00:00Z") });
    await page.clock.pauseAt(new Date("2026-01-01T00:00:01Z"));
    await page.locator("#play").evaluate(button => button.click());
    await page.clock.runFor(50);
    await page.locator("#play").evaluate(button => button.click());
    await page.clock.resume();
    await page.waitForFunction(() => document.querySelector("#timeline")
      .getAttribute("aria-valuetext") === "0.055478 seconds, frame 2");
    assert.equal(await page.locator("#play-state").textContent(), "Paused");

    await open(page, "Forecast.html");
    assert.equal(await page.getByLabel("Model", { exact: true }).inputValue(), "logistic");
    await page.getByText(/Preliminary estimate.*1 wider out of 4,813/).waitFor();
    await page.getByLabel("Model", { exact: true }).selectOption("boosted_tree");
    assert.notEqual(await page.locator("#prob").textContent(), "—");
    // First eligible wider endpoint in the fixed October 15 market recording.
    await page.getByLabel("Frame", { exact: true }).fill("2497");
    await page.getByRole("button", { name: "Go to frame" }).click();
    await page.waitForFunction(() => document.querySelector("#timeline")
      .getAttribute("aria-valuetext").endsWith("frame 2497"));
    await reveal.click();
    await page.getByText(/Wider at .*\$0\.1.*\$1\.0/).waitFor();
    await page.setViewportSize({ width: 375, height: 812 });
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), true);
    const last = (await page.locator("#count").textContent()).replaceAll(",", "");
    await page.getByLabel("Frame", { exact: true }).fill(last);
    await page.getByRole("button", { name: "Go to frame" }).click();
    await page.waitForFunction(() => document.querySelector("#next").disabled);
    await reveal.click();
    await page.getByText("The recording ends before this one-second horizon.").waitFor();

    await open(page, "Synthetic.html");
    assert.equal(await page.locator("#prob").textContent(), "70.0%");
    await seekTime(page, "3600");
    assert.equal(await page.locator("#bids tr").count(), 0);
    assert.equal(await page.locator("#prob").textContent(), "—");
    assert.equal(await reveal.isDisabled(), true);
    await seekTime(page, "0");
    assert.equal(await page.locator("#prob").textContent(), "—");
    assert.deepEqual(errors, []);
    console.log("All three offline exports passed cursor, reveal, stepping, date and coverage checks.");
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
