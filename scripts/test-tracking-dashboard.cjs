#!/usr/bin/env node
// Offline smoke at the public, CLI-generated file:// HTML seam.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require(process.env.PRAJNATRADE_PLAYWRIGHT_MODULE || "playwright");

async function main() {
  const [overviewPath, singlePath, flowOverviewPath, flowSinglePath] = process.argv.slice(2);
  assert(overviewPath && singlePath, "Supply CLI-generated overview.html and single.html");
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({
    offline: true, deviceScaleFactor: 2, viewport: { width: 1440, height: 1000 },
  });
  const requests = [], errors = [], dialogs = [], consoleErrors = [];
  context.on("request", r => requests.push(r.url()));
  await context.route(/^https?:/, route => route.abort());
  const page = await context.newPage();
  page.on("pageerror", e => errors.push(e.message));
  page.on("console", m => { if (m.type() === "error") consoleErrors.push(m.text()); });
  page.on("dialog", async d => { dialogs.push(d.message()); await d.dismiss(); });
  try {
    await page.goto(pathToFileURL(path.resolve(overviewPath)).href);
    await page.waitForFunction(() => document.getElementById("metric-body").rows.length === 2);
    const data = await page.locator("#tracking-data").evaluate(e => JSON.parse(e.textContent));
    const interval = await page.locator("#locked-interval").textContent();
    const dates = data.releases[0].curve.map(p => p.date);
    assert.equal(dates.length, 4, "Fixture must have 4 common sessions and unequal full coverage");
    const document = JSON.parse(fs.readFileSync(path.join(path.dirname(overviewPath), "overview.json")));
    assert.deepEqual(data.common_interval, document.common_interval);
    assert.equal(await page.locator("#benchmark").inputValue(), document.benchmark_release_id);
    const strips = () => page.locator("canvas").evaluateAll(nodes => nodes.map(n => n.dataset.crosshairDate));
    const sessionCounts = () => page.locator("canvas").evaluateAll(nodes => nodes.map(n => Number(n.dataset.sessions)));
    const initialCells = await page.locator("#metric-body tr").evaluateAll(
      nodes => nodes.map(n => [...n.cells].map(c => c.textContent)),
    );
    for (let i = 0; i < data.releases.length; i++) {
      const expected = document.shadow_comparison.per_version[data.releases[i].id].excess_return_pp;
      assert(Math.abs(Number(initialCells[i][2].replace(/,/g, "").split(" ")[0]) - expected) < 0.00006);
    }
    const hidpi = await page.locator("canvas").evaluateAll(nodes => nodes.every(
      n => n.width === Math.round(n.getBoundingClientRect().width * 2),
    ));
    assert(hidpi, "All three canvas backing stores must be HiDPI");
    for (const id of ["nav-chart", "excess-chart", "underwater-chart"]) {
      await page.locator("#" + id).scrollIntoViewIfNeeded();
      await page.locator("#" + id).focus();
      await page.keyboard.press("End");
      const pixelsBefore = await page.locator("canvas").evaluateAll(nodes => nodes.map(n => n.toDataURL()));
      const box = await page.locator("#" + id).boundingBox();
      await page.mouse.move(box.x + 65, box.y + 70);
      assert.deepEqual(await strips(), Array(3).fill(dates[0]));
      assert((await page.locator("#crosshair-tooltip").textContent()).includes(dates[0]));
      const pixelsAfter = await page.locator("canvas").evaluateAll(nodes => nodes.map(n => n.toDataURL()));
      assert(pixelsBefore.every((pixels, i) => pixels !== pixelsAfter[i]), "All charts actually repaint crosshairs");
    }
    const other = data.releases.find(r => r.id !== data.benchmark_release_id);
    await page.selectOption("#benchmark", other.id);
    const switched = await page.locator("#metric-body tr").evaluateAll(
      nodes => nodes.map(n => [...n.cells].map(c => c.textContent)),
    );
    const chosen = data.releases.findIndex(r => r.id === other.id);
    const previous = 1 - chosen;
    assert.equal(switched[chosen][2], "0 pp", "New benchmark excess is exactly zero");
    assert(Math.abs(Number(switched[previous][2].split(" ")[0])
      + Number(initialCells[chosen][2].split(" ")[0])) < 0.00006);
    assert.notEqual(switched[chosen][2], initialCells[chosen][2], "Switch actually recalculates");
    assert.equal(await page.locator("#locked-interval").textContent(), interval);
    assert.deepEqual(await sessionCounts(), [4, 4, 4]);
    const horizons = {};
    for (const [horizon, count] of [["1M", 2], ["3M", 3], ["1Y", 4], ["All", 4]]) {
      await page.locator(`[data-horizon="${horizon}"]`).click();
      assert.deepEqual(await sessionCounts(), [count, count, count]);
      assert.equal(await page.locator("#locked-interval").textContent(), interval);
      horizons[horizon] = count;
    }
    await page.locator("#nav-chart").focus();
    await page.keyboard.press("Home");
    assert.deepEqual(await strips(), Array(3).fill(dates[0]));
    await page.keyboard.press("End");
    assert.deepEqual(await strips(), Array(3).fill(dates.at(-1)));
    await page.keyboard.press("ArrowLeft");
    assert.deepEqual(await strips(), Array(3).fill(dates.at(-2)));
    await page.keyboard.press("ArrowRight");
    assert.deepEqual(await strips(), Array(3).fill(dates.at(-1)));
    await page.locator("[data-series]").first().uncheck();
    assert(!(await page.locator("#nav-live").textContent()).includes(data.releases[0].label));
    await page.locator("[data-series]").first().check();
    await page.locator("#relative").check();
    assert((await page.locator("#underwater-live").textContent()).includes("relative"));
    await page.selectOption("#curve-mode", "nav");
    assert((await page.locator("#nav-live").textContent()).includes("CNY"));
    await page.locator("#theme").click();
    assert.equal(await page.locator("html").getAttribute("data-theme"), "dark");
    await page.locator("#theme").click();
    assert.equal(await page.locator("html").getAttribute("data-theme"), "light");
    await page.goto(pathToFileURL(path.resolve(singlePath)).href);
    await page.waitForFunction(() => document.getElementById("nav-chart").dataset.sessions === "5");
    await page.locator("#nav-chart").focus();
    await page.keyboard.press("Home");
    assert.deepEqual(await strips(), Array(3).fill(dates[0]));
    const flowAdjustedPages = [];
    for (const flowPath of [flowOverviewPath, flowSinglePath].filter(Boolean)) {
      await page.goto(pathToFileURL(path.resolve(flowPath)).href);
      await page.waitForFunction(() => document.getElementById("nav-chart").dataset.sessions === "3");
      const flowData = await page.locator("#tracking-data").evaluate(e => JSON.parse(e.textContent));
      for (const release of flowData.releases) {
        assert.deepEqual(release.curve.map(p => p.wealth_index), [1, 1, 1]);
        assert.deepEqual(release.curve.map(p => p.nav), [100000, 200000, 150000]);
      }
      const cells = await page.locator("#metric-body tr").evaluateAll(
        rows => rows.map(row => [...row.cells].map(cell => cell.textContent)),
      );
      assert(cells.every(row => row[1] === "0%" && row[3] === "0%" && row[4] === "0"),
        "Deposits and withdrawals create neither investment returns nor drawdowns");
      await page.locator("#nav-chart").focus();
      await page.keyboard.press("End");
      assert((await page.locator("#nav-live").textContent()).includes("0%"));
      assert((await page.locator("#underwater-live").textContent()).includes("0%"));
      await page.selectOption("#curve-mode", "nav");
      assert((await page.locator("#nav-live").textContent()).includes("150,000"));
      flowAdjustedPages.push({ page: path.basename(flowPath), sessions: 3, return: 0, drawdown: 0,
        raw_nav: [100000, 200000, 150000] });
    }
    const outbound = requests.filter(url => !url.startsWith("file:") && !url.startsWith("data:"));
    assert.deepEqual(outbound, [], "Zero outbound requests, including blocked attempts");
    assert.deepEqual(errors, [], "No JavaScript runtime errors");
    assert.deepEqual(consoleErrors, [], "No failed assets or CSP/network attempts");
    assert.deepEqual(dialogs, [], "Escaped review text never executes");
    console.log(JSON.stringify({
      status: "passed", evidence_scope: "synthetic mechanism verification only",
      browser: await browser.version(), transport: "file://", offline: true,
      invented_sparse_calendar: true,
      canvases: 3, device_scale_factor: 2, crosshairs: "synchronized on all charts",
      benchmark: { default: data.benchmark_release_id, switched_release_id: other.id,
        initialCells, switchedCells: switched },
      locked_interval: data.common_interval, horizons,
      keyboard: ["Home", "End", "ArrowLeft", "ArrowRight"],
      theme: ["Porcelain", "Slate Obsidian"], series_toggles: true,
      relative_drawdown: true, single_release_sessions: 5,
      flow_adjusted_pages: flowAdjustedPages,
      outbound_requests: outbound, javascript_errors: errors, console_errors: consoleErrors,
    }, null, 2));
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
