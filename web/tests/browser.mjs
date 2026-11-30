import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";
import { createServer, preview } from "vite";
import { PHANTOM, caseHeaders, caseJson, caseUrl, sessionReader } from "./case-client.mjs";
import { verifyClinicalCases } from "./clinical-cases.mjs";
import { checkCommands } from "./commands.mjs";
import { verifyViewerRegressions } from "./viewer-regressions.mjs";
import { verifySessionRecovery } from "./session-recovery.mjs";

function closeTo(actual, expected, tolerance = 1e-6) {
  actual.forEach((n, i) => assert.ok(Math.abs(n - expected[i]) < tolerance, `${actual} differs from ${expected}`));
}

export async function verifyConsole(context, url) {
  const page = await context.newPage();
  const errors = [];
  const workers = [];
  page.on("pageerror", (error) => errors.push(error.message));
  page.on("worker", (worker) => workers.push(worker.url()));
  const ct = page.locator(".ct-viewport canvas");
  const mesh = page.locator(".mesh-viewport canvas");
  const field = page.getByRole("textbox", { name: "Command text" });
  const run = page.getByRole("button", { name: "Run command", exact: true });
  const status = page.getByRole("status");
  const wait = (revision) => page.waitForFunction((rev) => {
    const error = document.querySelector(".notice-error");
    if (error) throw new Error(error.textContent);
    return document.querySelector('.viewer-grid[aria-busy="false"]') &&
      (!Number.isInteger(rev) || Number(document.querySelector(".case-context div:last-child dd").textContent) === rev);
  },
  revision, { timeout: 35000 });
  let releaseMesh;
  const heldMesh = new Promise((resolve) => { releaseMesh = resolve; });
  const bodyUrl = "**/meshes/body.json";
  await page.route(bodyUrl, async (route) => { await heldMesh; await route.fallback(); });
  await page.addInitScript(() => {
    let hasImage = false;
    window.addEventListener("CORNERSTONE_STACK_NEW_IMAGE", () => { hasImage = true; }, true);
    window.addEventListener("CORNERSTONE_IMAGE_RENDERED", () => {
      if (hasImage) window.ctPaintedForTest = true;
    }, true);
  });
  try {
    await page.goto(caseUrl(url, PHANTOM));
    await page.waitForFunction(() => window.ctPaintedForTest, undefined, { timeout: 35000 });
    await field.fill("Add this view to the report");
    await field.press("Enter");
    assert.ok(await run.isDisabled(), "CT alone cannot acknowledge a view");
    assert.equal(await page.locator(".reference-list li").count(), 0);
  } finally { releaseMesh(); }
  await wait();
  await page.unroute(bodyUrl);
  const live = (await page.locator(".mode").innerText()).includes("Live");
  if (live) {
    const jar = await context.cookies(new URL("/api/session", url).href);
    assert.ok(jar.find((cookie) => cookie.name === "scrubview_session")?.value, "phantom uses the legacy unsuffixed cookie");
  }
  const state = await sessionReader(page, PHANTOM, live);
  const manifest = await caseJson(page, PHANTOM, `cases/${PHANTOM}/manifest.json`);
  assert.equal(manifest.case_id, PHANTOM);
  const note = "Alpha reviewed, from this angle!";
  async function submit(command) {
    const rev = (await state()).revision;
    await field.fill(command);
    await field.press("Enter");
    await wait(rev + 1);
    return (await state()).view;
  }
  async function drag(dx, dy, checkLock = false) {
    const rev = (await state()).revision;
    const { x, y, width, height } = await mesh.boundingBox();
    const start = [x + width * 0.5, y + height * 0.6];
    await page.mouse.move(...start);
    await page.mouse.down();
    await page.mouse.move(start[0] + dx, start[1] + dy, { steps: 8 });
    if (checkLock) assert.ok(await run.isDisabled(), "a moving camera cannot be captured");
    await page.mouse.up();
    await wait(rev + 1);
    return (await state()).view.camera;
  }
  try {
    const initial = await state();
    await page.getByRole("button", { name: "Prepare save command" }).click();
    assert.ok(await field.evaluate((el) => el === document.activeElement));
    assert.equal(await field.inputValue(), "Add this view to the report with the note ");
    await field.press("Enter");
    assert.ok(await run.isDisabled());
    assert.deepEqual(await state(), initial, "an unfinished note must remain a draft");
    await page.getByRole("button", { name: "Rotate right 30 degrees", exact: true }).click();
    assert.equal(await field.inputValue(), "Rotate right 30 degrees");
    assert.ok(await field.evaluate((el) => el === document.activeElement));
    assert.deepEqual(await state(), initial, "choosing an example only prepares the command field");
    await field.fill("Show the target");
    assert.deepEqual(await state(), initial);
    await field.dispatchEvent("keydown", { key: "Enter", isComposing: true });
    assert.deepEqual(await state(), initial);
    await field.press("Enter");
    await status.filter({ hasText: /Alpha or Beta/i }).waitFor();
    assert.deepEqual(await state(), initial);

    // Hold a real DICOM response while the requested revision is already committed.
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    const alphaUrl = "**/slices/037.dcm";
    await page.route(alphaUrl, async (route) => { await held; await route.fallback(); });
    const requestStarted = page.waitForRequest(alphaUrl, { timeout: 15000 });
    await field.fill("Show target Alpha");
    await field.press("Enter");
    await requestStarted;
    try {
      assert.ok(await run.isDisabled());
      await page.locator(".ct-viewport .render-surface").dispatchEvent("CORNERSTONE_IMAGE_RENDERED", {
        detail: { viewportId: "axial", imageId: "wadouri:previous-image" },
      });
      await field.fill("Add this view to the report");
      await field.press("Enter");
      assert.ok(await run.isDisabled());
      assert.equal(await page.locator(".reference-list li").count(), 0);
    } finally { release(); }
    await wait(initial.revision + 1);
    await page.unroute(alphaUrl);
    const alpha = (await state()).view;
    assert.equal(alpha.sop_instance_uid, manifest.slices[36].sop_instance_uid);
    assert.deepEqual(alpha.marker, { id: "alpha", lps_mm: [18.4, -50.4, 10] });
    closeTo(alpha.camera.target, [18.4, 10, 50.4]);
    assert.ok(await page.locator(".ct-marker").isVisible() && await page.locator(".mesh-marker").isVisible());
    // Check the overlay against the actual rendered 800-HU pixel.
    const peak = await page.locator(".ct-viewport").evaluate((panel) => {
      const canvas = panel.querySelector("canvas");
      const image = document.createElement("canvas");
      image.width = canvas.width; image.height = canvas.height;
      const ctx = image.getContext("2d");
      ctx.drawImage(canvas, 0, 0);
      const marker = panel.querySelector(".ct-marker").getBoundingClientRect();
      const rect = canvas.getBoundingClientRect();
      const x = Math.round((marker.x + marker.width / 2 - rect.x) * canvas.width / rect.width);
      const y = Math.round((marker.y + marker.height / 2 - rect.y) * canvas.height / rect.height);
      return Math.max(...ctx.getImageData(x - 2, y - 2, 5, 5).data.filter((_, i) => i % 4 === 0));
    });
    assert.ok(peak > 245, "the CT crosshair should cover Alpha's bright fiducial");
    const softPixels = await ct.screenshot();
    await submit("Rotate right 30 degrees");
    assert.equal(await page.getByLabel("Camera azimuth").innerText(), "30°");
    let rev = (await state()).revision;
    await page.getByLabel("CT window").selectOption("wide");
    await wait(rev + 1);
    assert.notDeepEqual(await ct.screenshot(), softPixels);
    await field.fill("Add this view to the report");
    await drag(28, -14, true);
    const saved = (await state()).view;
    const savedAzimuth = await page.getByLabel("Camera azimuth").innerText();
    const snapshots = [await ct.screenshot(), await mesh.screenshot()];
    const [capture] = await Promise.all([
      live ? page.waitForResponse((r) => r.url().endsWith("/api/session/commands")) : undefined,
      submit("Add this view to the report with the note " + note),
    ]);
    assert.equal(await page.locator(".reference-list p").innerText(), note);
    const card = page.locator(".reference-card").first();
    assert.equal(await card.locator("h3").innerText(), "Alpha");
    assert.deepEqual(await card.locator("dd").allTextContents(), [
      "37 / 64", savedAzimuth, manifest.window_presets.find((preset) => preset.id === "wide").label,
    ]);
    const thumbnail = await card.getByRole("img", { name: "Captured CT viewport at slice 37" }).getAttribute("src");
    assert.ok(thumbnail.startsWith("data:image/png;base64,"), "card uses the rendered DICOM image");
    const baselineOrbit = await drag(17, 9);

    const beta = await submit("Show target Beta");
    assert.equal(beta.sop_instance_uid, manifest.slices[23].sop_instance_uid);
    assert.deepEqual(beta.marker, { id: "beta", lps_mm: [-20.8, 22.8, -22.5] });
    await submit("Use the soft-tissue window");
    rev = (await state()).revision;
    await ct.hover();
    await page.mouse.wheel(0, 120);
    await wait(rev + 1);
    assert.equal((await state()).view.sop_instance_uid, manifest.slices[24].sop_instance_uid);
    assert.ok(await page.locator(".ct-marker").isHidden() && await page.locator(".mesh-marker").isVisible());
    if (live) {
      // Replay the actual browser request after navigating away. A lost response
      // must not create a second reference or roll the live view back to Alpha.
      const beforeRetry = await state();
      const headers = { ...caseHeaders(PHANTOM), "X-ScrubView-Session": beforeRetry.session_id };
      const retry = await page.request.post(capture.url(), { headers, data: capture.request().postDataJSON() });
      assert.equal(retry.status(), 200);
      assert.deepEqual(await retry.json(), await capture.json());
      assert.deepEqual(await state(), beforeRetry);

      // Simulate another console moving this session before this tab submits
      // a note. The stale tab must repaint the latest view and keep its draft.
      const other = await page.request.post(capture.url(), { headers, data: {
        ...capture.request().postDataJSON(), command_id: crypto.randomUUID(), transcript: "Next slice",
        expected_revision: beforeRetry.revision, rendered_revision: beforeRetry.revision,
      } });
      assert.equal((await other.json()).status, "applied");
      const draft = "Add this view to the report with the note Stale tab";
      await field.fill(draft);
      const [conflict] = await Promise.all([
        page.waitForResponse((r) => r.url() === capture.url()), field.press("Enter"),
      ]);
      assert.equal(conflict.status(), 409);
      await page.waitForFunction((rev) => document.querySelector('.viewer-grid[aria-busy="false"]') &&
        Number(document.querySelector(".case-context div:last-child dd").textContent) === rev &&
        document.querySelector('[role="status"][data-kind="error"]'), beforeRetry.revision + 1);
      assert.equal(await field.inputValue(), draft);
      assert.deepEqual((await state()).report.entries.map((entry) => entry.note), [note]);
    }
    await page.reload();
    await wait();
    assert.equal(await card.locator("img").getAttribute("src"), thumbnail);
    assert.equal(await card.locator(".reference-restored").count(), 0);
    rev = (await state()).revision;
    await page.getByRole("button", { name: "Restore view" }).click();
    await wait(rev + 1);
    assert.deepEqual((await state()).view, saved);
    await card.getByText("Restored", { exact: true }).waitFor();
    assert.deepEqual(await ct.screenshot(), snapshots[0], "restored CT pixels and marker");
    assert.deepEqual(await mesh.screenshot(), snapshots[1], "restored model and projected marker");
    const fromRestored = await drag(17, 9);
    assert.equal(await card.locator(".reference-restored").count(), 0);
    closeTo(fromRestored.position, baselineOrbit.position);
    closeTo(fromRestored.target, baselineOrbit.target);
    assert.notDeepEqual(fromRestored.position, saved.camera.position);

    rev = (await state()).revision;
    const bounds = await mesh.boundingBox();
    await mesh.click({ position: { x: bounds.width / 2, y: bounds.height / 2 - 5 } });
    await wait(rev + 1);
    const picked = (await state()).view;
    assert.equal(picked.marker.id, "picked");
    const z = picked.marker.lps_mm[2];
    const plane = manifest.slices.reduce((a, b) =>
      Math.abs(a.image_position_lps_mm[2] - z) <= Math.abs(b.image_position_lps_mm[2] - z) ? a : b);
    assert.equal(plane.sop_instance_uid, picked.sop_instance_uid);
    assert.ok(Math.abs(z - plane.image_position_lps_mm[2]) > 0.001, "a surface pick retains its between-slice position");
    assert.ok(await page.locator(".ct-marker").isVisible());
    rev = (await state()).revision;
    const frame = await ct.boundingBox();
    await ct.click({ position: { x: frame.width / 2, y: frame.height / 2 } });
    await wait(rev + 1);
    const [x, y, sliceZ] = (await state()).view.marker.lps_mm;
    assert.equal(sliceZ, plane.image_position_lps_mm[2]);
    closeTo((await state()).view.camera.target, [x, sliceZ, -y]);
    assert.equal(await page.locator(".reference-list li").count(), 1);
    assert.ok(workers.some((url) => url.includes("decodeImageFrameWorker")), "DICOM decode worker started");
    assert.deepEqual(errors, []);
    console.log((live ? "Live" : "Mock") + " browser replay passed: render gate, geometry, window, picks, report, reload and orbit.");
    await checkCommands(page, live, state, manifest);
    await page.setViewportSize({ width: 1366, height: 768 });
    await page.getByRole("button", { name: "New demo" }).click();
    await wait(0);
    await submit("Show target Alpha");
    const at37 = await submit("Rotate right 37 degrees");
    // Browsers may decline CT canvas readback. The report must still be usable.
    await page.evaluate(() => {
      const original = HTMLCanvasElement.prototype.toDataURL;
      HTMLCanvasElement.prototype.toDataURL = function (...args) {
        if (this.width <= 144 && this.height <= 112) {
          HTMLCanvasElement.prototype.toDataURL = original;
          throw new DOMException("Canvas readback is unavailable", "SecurityError");
        }
        return original.apply(this, args);
      };
    });
    await submit("Add this view to the report with the note Keep this angle for review.");
    assert.equal(await card.locator(".reference-note").innerText(), "Keep this angle for review.");
    assert.ok((await card.locator("dd").allTextContents()).includes("37°"));
    assert.ok((await card.locator(".reference-strip").innerText()).includes("37 / 64"));
    assert.ok(await status.evaluate((el) => el.getBoundingClientRect().bottom <= innerHeight),
      "the complete command panel fits a 1366 × 768 laptop screen");
    rev = (await state()).revision;
    await page.getByRole("button", { name: "Beta", exact: true }).click();
    await wait(rev + 1);
    await submit("Use the wide window");
    const cleared = await page.evaluate((id) => {
      for (const key of Object.keys(sessionStorage)) {
        let cache;
        try { cache = JSON.parse(sessionStorage.getItem(key)); } catch { continue; }
        if (cache?.sessionId === id && cache.previews) { sessionStorage.removeItem(key); return true; }
      }
      return false;
    }, (await state()).session_id);
    assert.ok(cleared, "cleared the active phantom report preview cache");
    await page.reload();
    await wait();
    assert.equal(await card.locator(".reference-note").innerText(), "Keep this angle for review.");
    rev = (await state()).revision;
    await card.getByRole("button", { name: /Restore view/ }).click();
    await wait(rev + 1);
    assert.deepEqual((await state()).view, at37, "restore uses the canonical saved view even with an empty preview cache");
    assert.equal(await page.getByLabel("Camera azimuth").innerText(), "37°");
    await card.getByRole("img", { name: "Captured CT viewport at slice 37" }).waitFor();

    // A narrow panel forces a fit on creation. Resizing it afterwards must not change that camera.
    const narrow = await page.addStyleTag({ content: ".mesh-viewport { width: 140px; height: 410px }" });
    await page.getByRole("button", { name: "New demo" }).click();
    await wait(1);
    const fitted = (await state()).view.camera;
    const projected = await page.evaluate(async ({ camera, url, headers }) => {
      const { positions } = await (await fetch(url, { headers })).json();
      const surface = document.querySelector(".mesh-viewport .render-surface");
      const aspect = surface.clientWidth / surface.clientHeight;
      const slope = Math.tan(camera.fov_deg * Math.PI / 360) / camera.zoom;
      let extent = 0;
      for (let i = 0; i < positions.length; i += 3) {
        const depth = camera.position[2] + positions[i + 1];
        const x = (positions[i] - camera.position[0]) / (depth * slope * aspect);
        const y = (positions[i + 2] - camera.position[1]) / (depth * slope);
        extent = Math.max(extent, Math.abs(x), Math.abs(y));
      }
      return extent;
    }, { camera: fitted, url: `cases/${PHANTOM}/` + manifest.meshes.find((m) => m.id === "body").url,
      headers: caseHeaders(PHANTOM) });
    assert.ok(Math.abs(projected - 0.75) < 0.01, `fresh mesh fills ${projected} of the limiting dimension`);
    await narrow.evaluate((node) => node.remove());
    await page.evaluate(() => new Promise(requestAnimationFrame));
    assert.deepEqual((await state()).view.camera, fitted);
    for (const width of [1440, 1150, 1024, 768, 375, 320]) {
      await page.setViewportSize({ width, height: 812 });
      const layout = await page.evaluate(() => {
        const bounds = (selector) => document.querySelector(selector).getBoundingClientRect().toJSON();
        return {
          fits: document.documentElement.scrollWidth <= innerWidth, ct: bounds(".ct-viewport"),
          mesh: bounds(".mesh-viewport"), voice: bounds(".command-panel"), report: bounds(".report-panel"),
        };
      });
      assert.ok(layout.fits, `workspace fits at ${width}px`);
      if (width >= 1150) {
        assert.ok(layout.report.x >= layout.mesh.right && layout.voice.y >= layout.ct.bottom);
      } else if (width <= 760) {
        assert.ok(layout.mesh.y >= layout.ct.bottom && layout.report.y >= layout.voice.bottom);
        await page.getByRole("link", { name: "Go to voice command" }).click();
        assert.ok(await field.evaluate((el) => el === document.activeElement));
      } else {
        assert.ok(layout.ct.right <= layout.mesh.x && layout.report.y >= layout.mesh.bottom);
      }
    }
    console.log("Workstation UI passed: note cards, 37-degree restore, initial model fit and six responsive widths.");
    return live;
  } finally { await page.close(); }
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const suppliedUrl = process.env.SCRUBVIEW_TEST_URL;
  const development = process.argv.includes("--dev");
  const options = { host: "127.0.0.1", port: 0, open: false };
  const server = suppliedUrl ? undefined : development
    ? await createServer({ server: options }) : await preview({ preview: options });
  if (development && server) await server.listen();
  try {
    const browser = await chromium.launch({ channel: process.env.SCRUBVIEW_BROWSER_CHANNEL || undefined });
    try {
      const browserOptions = { viewport: { width: 1440, height: 1000 } };
      const url = suppliedUrl || server.resolvedUrls.local[0];
      const clinical = await browser.newContext({ ...browserOptions, serviceWorkers: "block" });
      await verifyClinicalCases(clinical, url);
      await clinical.close();
      const phantomOptions = { ...browserOptions, extraHTTPHeaders: caseHeaders(PHANTOM) };
      const context = await browser.newContext(phantomOptions);
      const live = await verifyConsole(context, url);
      await context.close();
      const viewers = await browser.newContext({ ...phantomOptions, hasTouch: true });
      await verifyViewerRegressions(viewers, url);
      await viewers.close();
      if (live) {
        const recovery = await browser.newContext(phantomOptions);
        await verifySessionRecovery(recovery, url);
        await recovery.close();
      }
    } finally { await browser.close(); }
  } finally {
    if (development && server) await server.close();
    else server?.httpServer.close();
  }
}
