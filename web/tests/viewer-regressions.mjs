import assert from "node:assert/strict";
import { fileURLToPath, pathToFileURL } from "node:url";

const save = "Add this view to the report";

async function rendered(page, revision) {
  await page.waitForFunction((rev) => {
    const error = document.querySelector(".notice-error");
    if (error) throw new Error(error.textContent);
    return document.querySelector('.viewer-grid[aria-busy="false"]') &&
      (rev === undefined || Number(document.querySelector(".case-context div:last-child dd").textContent) === rev);
  }, revision);
}

// Installed before Cornerstone starts. Identify its stable RAF callback by witnessing a real
// axial paint inside it. Hold only that callback, so React, input, and other RAFs still run.
function installPaintProbe() {
  const raf = window.requestAnimationFrame.bind(window);
  let running, lastPaint, armed, held;
  const probe = window.ctPaintProbe = {
    modified: false, held: false, paints: 0,
    arm(voi) {
      if (!lastPaint) throw new Error("No real Cornerstone paint was witnessed");
      if ("imageId" in lastPaint.event.detail) throw new Error("Expected the real ID-less IMAGE_RENDERED detail");
      armed = { ...lastPaint, voi }; // retain this exact event before changing the window
    },
    replay() {
      if (!held || !probe.modified) throw new Error("Expected a pending paint after VOI_MODIFIED");
      const { target, type, detail, cancelable } = armed.event;
      target.dispatchEvent(new CustomEvent(type, { detail, cancelable }));
    },
    release() {
      armed = undefined;
      probe.held = false;
      if (held) raf(held);
      held = undefined;
    },
  };
  window.requestAnimationFrame = (callback) => raf((time) => {
    const run = (t) => {
      running = callback;
      try { callback(t); } finally { running = undefined; }
    };
    if (armed && probe.modified && callback === armed.callback) {
      held = run;
      probe.held = true;
    } else run(time);
  });
  window.addEventListener("CORNERSTONE_IMAGE_RENDERED", (e) => {
    if (!running || !e.target.matches(".ct-viewport .render-surface")) return;
    lastPaint = { event: e, callback: running };
    probe.paints++;
  }, true);
  window.addEventListener("CORNERSTONE_VOI_MODIFIED", (e) => {
    if (armed && e.target === armed.event.target && e.detail.range.lower === armed.voi.lower &&
        e.detail.range.upper === armed.voi.upper) probe.modified = true;
  }, true);
}

async function sameSop({ page, state, change, field, run, manifest }) {
  const select = page.getByLabel("CT window");
  if (await select.inputValue() !== "soft-tissue") await change(() => select.selectOption("soft-tissue"));
  const before = await state();
  const ct = page.locator(".ct-viewport canvas");
  const bitmap = () => ct.evaluate((canvas) => canvas.toDataURL()); // actual backing pixels, no labels
  const soft = await bitmap();
  const wide = manifest.window_presets.find((preset) => preset.id === "wide").voi;
  await field.fill(save);
  assert.ok(await run.isEnabled(), "the save draft was actionable before changing the window");
  const count = await page.locator(".reference-card").count();
  await page.evaluate((voi) => window.ctPaintProbe.arm(voi), wide);
  let paints;
  try {
    await select.selectOption("wide");
    await page.waitForFunction(() => {
      const error = document.querySelector(".notice-error");
      if (error) throw new Error(error.textContent);
      return window.ctPaintProbe.held;
    });
    const requested = await state();
    assert.equal(requested.revision, before.revision + 1);
    assert.equal(requested.view.sop_instance_uid, before.view.sop_instance_uid);
    assert.deepEqual(requested.view.ct_voi, wide);
    assert.ok(await run.isDisabled(), "capture must be locked before replay");
    paints = await page.evaluate(async () => {
      const count = window.ctPaintProbe.paints;
      window.ctPaintProbe.replay();
      // Let acknowledgements and the resulting React commit run while the real paint is held.
      await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
      return count;
    });
    assert.equal(await page.evaluate(() => window.ctPaintProbe.paints), paints);
    assert.ok((await bitmap()) === soft, "the canvas must still contain the soft-tissue pixels");
    assert.ok(await run.isDisabled(), "an earlier same-SOP paint unlocked capture before the wide paint");
    await field.press("Enter");
    assert.equal((await state()).revision, requested.revision, "Enter saved an unpainted view");
    assert.equal(await page.locator(".reference-card").count(), count);
  } finally { await page.evaluate(() => window.ctPaintProbe.release()); }
  await rendered(page, before.revision + 1);
  assert.ok((await page.evaluate(() => window.ctPaintProbe.paints)) > paints);
  assert.ok((await bitmap()) !== soft, "the genuine wide paint must change CT pixels");
  assert.ok(await run.isEnabled(), "the genuine wide paint must unlock capture");
}

const distance = (a, b) => Math.hypot(...a.map((n, i) => n - b[i]));

async function twoTouch({ page, state, change, field, run, cdp }) {
  const mesh = page.locator(".mesh-viewport canvas");
  const original = await state();
  const screenshot = () => mesh.screenshot();
  const note = "Two-touch pose";
  await field.fill(`${save} with the note ${note}`);
  assert.ok(await run.isEnabled());
  await mesh.scrollIntoViewIfNeeded();
  const originalPixels = await screenshot();
  const { x, y, width, height } = await mesh.boundingBox();
  const point = (id, across, down) => ({ id, x: Math.round(x + width * across), y: Math.round(y + height * down) });
  const touch = (type, touchPoints) => cdp.send("Input.dispatchTouchEvent", { type, touchPoints });
  const a = point(1, 0.37, 0.44), b = point(2, 0.58, 0.44);
  const endA = point(1, 0.32, 0.53), endB = point(2, 0.74, 0.55);
  await mesh.evaluate((canvas) => {
    window.gestureTrace = [];
    for (const type of ["pointerup", "pointermove", "pointercancel"]) {
      canvas.addEventListener(type, (e) => {
        if (e.pointerType === "touch") window.gestureTrace.push([type, e.pointerId]);
      }, true);
    }
  });
  await touch("touchStart", [a]);
  await touch("touchStart", [a, b]);
  await touch("touchMove", [endA, endB]);
  const visible = await screenshot(); // oracle is the frame the operator actually saw before releasing
  assert.ok(!visible.equals(originalPixels), "the real two-finger input did not move the visible mesh");
  assert.ok(await run.isDisabled(), "cannot capture mid-pinch");
  // CDP's non-empty touchEnd lists the contact to *release*. Empty ends the remaining contact.
  await touch("touchEnd", [endA]);
  assert.ok(await run.isDisabled(), "one remaining finger must keep capture locked");
  assert.equal((await state()).revision, original.revision, "one remaining finger must not commit the gesture");
  await touch("touchEnd", []);
  const trace = await page.evaluate(() => window.gestureTrace);
  const ups = trace.filter(([type]) => type === "pointerup");
  assert.equal(new Set(ups.map(([, id]) => id)).size, 2);
  assert.deepEqual(trace.slice(-2), ups, "no move or cancel between the two individual lifts");
  // Wait for either legitimate commit + repaint, or the buggy no-op end that re-enables Save.
  await page.waitForFunction(() => !document.querySelector(".command-form button").disabled);
  const committed = await state();
  assert.equal(committed.revision, original.revision + 1, "visible pinch/pan ended without exactly one pose commit");
  const old = original.view.camera, pose = committed.view.camera;
  assert.ok(distance(pose.position, pose.target) < distance(old.position, old.target), "pinch must dolly closer");
  assert.ok(distance(pose.target, old.target) > 1, "two-finger pan must move the orbit target");
  assert.ok((await screenshot()).equals(visible), "committing changed the visible two-finger pose");
  const saved = await change(() => field.press("Enter"));
  assert.deepEqual(saved.view, committed.view);
  const card = page.locator(".reference-card").filter({ hasText: note }).last();
  await card.waitFor();
  const drag = () => change(async () => {
    await mesh.scrollIntoViewIfNeeded();
    const box = await mesh.boundingBox();
    const x = Math.round(box.x + box.width / 2), y = Math.round(box.y + box.height / 2);
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x + 23, y - 11, { steps: 4 });
    await page.mouse.up();
  });
  const moved = await drag();
  const movedPixels = await screenshot();
  assert.ok(!visible.equals(movedPixels), "the first drag must move away from the saved pose");
  assert.notDeepEqual(moved.view.camera.position, pose.position);
  const restored = await change(() => card.getByRole("button", { name: /Restore view/ }).click());
  assert.deepEqual(restored.view, committed.view);
  assert.ok((await screenshot()).equals(visible), "restore must reproduce the pre-release mesh pixels exactly");
  const resumed = (await drag()).view.camera;
  assert.ok(distance(resumed.position, moved.view.camera.position) < 1e-6);
  assert.ok(distance(resumed.target, pose.target) < 1e-6);
  assert.ok((await screenshot()).equals(movedPixels), "identical drag after restore must follow the same orbit");
}

async function dprPick({ page, cdp, state, change, manifest, field }) {
  const select = page.getByLabel("CT window");
  if (await select.inputValue() !== "soft-tissue") await change(() => select.selectOption("soft-tissue"));
  const alpha = await change(() => page.getByRole("button", { name: "Alpha", exact: true }).click());
  const ct = page.locator(".ct-viewport canvas");
  await field.fill(save);
  await ct.scrollIntoViewIfNeeded();
  const rect = await ct.boundingBox();
  const metrics = await page.evaluate(() => ({ width: innerWidth, height: innerHeight, dpr: devicePixelRatio }));
  const deviceScaleFactor = metrics.dpr === 2 ? 1 : 2;
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width: metrics.width, height: metrics.height, deviceScaleFactor, mobile: false,
  });
  await page.waitForFunction((dpr) => devicePixelRatio === dpr, deviceScaleFactor);
  assert.deepEqual(await ct.boundingBox(), rect, "only DPR, not CSS geometry, may change");
  // Find Alpha's unique 800-HU voxel in actual pixels; neither the overlay nor the
  // adapter's worldToCanvas is an independent oracle for canvasToWorld.
  const hit = await (await page.waitForFunction(() => {
    const canvas = document.querySelector(".ct-viewport canvas");
    const { width: w, height: h } = canvas;
    const pixels = canvas.getContext("2d").getImageData(0, 0, w, h).data;
    let n = 0, x = 0, y = 0;
    for (let i = 0; i < w * h; i++) if (pixels[4 * i] > 245) {
      n++; x += i % w + 0.5; y += Math.floor(i / w) + 0.5;
    }
    if (!n) return false; // a DPR resize may have cleared the canvas pending its paint
    const rect = canvas.getBoundingClientRect();
    return { x: rect.x + x / n / w * rect.width, y: rect.y + y / n / h * rect.height };
  })).jsonValue();
  await page.mouse.click(hit.x, hit.y);
  await page.waitForFunction(() => !document.querySelector(".command-form button").disabled);
  const picked = await state();
  assert.equal(picked.revision, alpha.revision + 1, "DPR-only change lost the CT pick");
  assert.equal(picked.view.marker.id, "picked");
  assert.equal(picked.view.sop_instance_uid, alpha.view.sop_instance_uid);
  const expected = manifest.landmarks.find((landmark) => landmark.id === "alpha").lps_mm;
  assert.ok(distance(picked.view.marker.lps_mm, expected) < 1,
    `DPR-only pick at the visible fiducial: got ${picked.view.marker.lps_mm}, expected ${expected} (mm)`);
}

async function wrongSop({ page, state, manifest, field, run }) {
  const before = await state();
  const current = manifest.slices.find((slice) => slice.sop_instance_uid === before.view.sop_instance_uid);
  assert.ok(current, "the displayed SOP belongs to this manifest");
  const base = new URL("cases/demo-001/manifest.json", page.url());
  const other = await page.request.get(new URL(current.url, base).href);
  assert.equal(other.status(), 200);
  await page.route("**/*.dcm", (route) => route.fulfill({ response: other }));
  await field.fill(save);
  assert.ok(await run.isEnabled());
  const count = await page.locator(".reference-card").count();
  const next = page.getByRole("button", { name: "Next", exact: true });
  const step = await next.isEnabled() ? next : page.getByRole("button", { name: "Previous", exact: true });
  const [response] = await Promise.all([page.waitForResponse("**/*.dcm"), step.click()]);
  assert.equal(response.status(), 200);
  assert.notEqual(response.url(), other.url(), "returned bytes must belong to a different SOP than the request");
  await page.waitForFunction((rev) => Number(document.querySelector(".case-context div:last-child dd").textContent) === rev &&
    (document.querySelector(".notice-error") || document.querySelector('.viewer-grid[aria-busy="false"]')), before.revision + 1);
  const error = await page.getByRole("status").innerText();
  assert.match(error, /SOP Instance UID/i, `HTTP 200 with a different valid DICOM should fail identity validation: ${error}`);
  assert.ok(await run.isDisabled(), "wrong SOP cannot be captured");
  await field.press("Enter");
  assert.equal((await state()).revision, before.revision + 1);
  assert.equal(await page.locator(".reference-card").count(), count);
}

async function runCheck(check, page, url) {
  if (check === sameSop) await page.addInitScript(installPaintProbe);
  await page.goto(url);
  await rendered(page);
  const mode = await page.locator(".mode").innerText();
  const json = (path) => page.evaluate(async (path) => {
    const response = await fetch(path, { cache: "no-store" });
    if (!response.ok) throw new Error(`${path} returned HTTP ${response.status}`);
    return response.json();
  }, path);
  const state = mode.includes("Live") ? () => json("/api/session") :
    () => page.evaluate(() => JSON.parse(sessionStorage.getItem("scrubview-starter-v1")).session);
  const change = async (action) => {
    const { revision } = await state();
    await action();
    await rendered(page, revision + 1);
    return state();
  };
  await check({ page, state, change, manifest: await json("cases/demo-001/manifest.json"),
    cdp: check === twoTouch || check === dprPick ? await page.context().newCDPSession(page) : undefined,
    field: page.getByRole("textbox", { name: "Command text" }), run: page.locator(".command-form button[type=submit]"),
  });
  return mode;
}

// Caller supplies an isolated Chromium context with hasTouch: true. Each check owns a page
// (new Cornerstone/Three engines and image caches); none needs to import the application.
export async function verifyViewerRegressions(context, url) {
  let mode;
  const errors = [];
  for (const check of [sameSop, twoTouch, dprPick, wrongSop]) {
    const page = await context.newPage();
    page.setDefaultTimeout(35_000); // includes the viewer's 30 s asset watchdog
    const crash = new Promise((_, reject) => page.once("pageerror", reject));
    try { mode = await Promise.race([runCheck(check, page, url), crash]); }
    catch (cause) { errors.push(new Error(`${check.name}: ${cause.message}`, { cause })); }
    finally { await page.close(); }
  }
  if (errors.length) throw new AggregateError(errors, errors.map((e) => e.message).join("\n"));
  console.log(`${mode} viewer regressions passed: same-SOP paint gate, two-touch restore/drag, DPR pick, wrong SOP.`);
}

// node web/tests/viewer-regressions.mjs [URL]. Without URL, preview the local web build.
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const { chromium } = await import("playwright");
  const { preview } = await import("vite");
  const url = process.argv[2] || process.env.SCRUBVIEW_TEST_URL;
  const root = fileURLToPath(new URL("../", import.meta.url));
  const server = url ? undefined : await preview({ root, preview: { host: "127.0.0.1", port: 0 } });
  try {
    const browser = await chromium.launch({ channel: process.env.SCRUBVIEW_BROWSER_CHANNEL || undefined });
    try {
      const context = await browser.newContext({ hasTouch: true, viewport: { width: 1440, height: 1000 } });
      await verifyViewerRegressions(context, url || server.resolvedUrls.local[0]);
    } finally { await browser.close(); }
  } finally { await server?.close(); }
}
