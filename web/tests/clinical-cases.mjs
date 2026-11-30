import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { caseUrl, sessionReader } from "./case-client.mjs";

const targets = {
  kidney: ["renal-mass", "left-kidney", "right-kidney"],
  liver: ["liver-mass", "liver", "portal-vein"],
  chest: ["left-lung", "right-lung", "heart"],
};

const dot = (a, b) => a.reduce((sum, value, i) => sum + value * b[i], 0);
const subtract = (a, b) => a.map((value, i) => value - b[i]);
function nearestPlane(manifest, point) {
  const [a, b, c, d, e, f] = manifest.image_orientation_patient;
  const normal = [b * f - c * e, c * d - a * f, a * e - b * d];
  const stack = [...manifest.slices].sort((p, q) => dot(subtract(p.image_position_lps_mm, q.image_position_lps_mm), normal));
  const distance = (slice) => Math.abs(dot(subtract(point, slice.image_position_lps_mm), normal));
  const slice = stack.reduce((best, next) => distance(next) < distance(best) ? next : best);
  return { slice, number: stack.indexOf(slice) + 1 };
}

// Read tags from the actual decoded DICOM, then associate them with a paint on the same viewport.
// A matching filename, a successful HTTP response or a changed slice label alone cannot pass.
function observeDicomPaint() {
  const decoded = new WeakMap();
  window.addEventListener("CORNERSTONE_STACK_NEW_IMAGE", ({ target, detail }) => {
    if (!target.closest?.(".ct-viewport")) return;
    const { image, imageId, renderingEngineId, viewportId } = detail;
    const { SOPInstanceUID: sop, StudyInstanceUID: study, SeriesInstanceUID: series, FrameOfReferenceUID: frame } = image.data;
    decoded.set(target, { renderingEngineId, viewportId, imageId, sop, study, series, frame });
  }, true);
  window.addEventListener("CORNERSTONE_IMAGE_RENDERED", ({ target, detail }) => {
    const image = decoded.get(target);
    if (image && image.renderingEngineId === detail.renderingEngineId && image.viewportId === detail.viewportId) {
      window.clinicalDicomPaint = image;
    }
  }, true);
}

async function settled(page, revision) {
  await page.waitForFunction((revision) => {
    const failure = document.querySelector(".notice-error, .loading-view:has(button) p");
    if (failure) throw new Error(failure.textContent);
    const displayed = [...document.querySelectorAll(".case-context dt")].find((dt) => dt.textContent === "Revision");
    return document.querySelector('.viewer-grid[aria-busy="false"]') &&
      (revision === undefined || Number(displayed?.nextElementSibling?.textContent) === revision);
  }, revision, { timeout: 35000 });
}

async function verifyPlane(page, manifest, view, landmark) {
  const { slice, number } = nearestPlane(manifest, landmark.lps_mm);
  assert.equal(view.asset_revision, manifest.asset_revision);
  assert.equal(view.sop_instance_uid, slice.sop_instance_uid, `nearest physical plane for ${landmark.label}`);
  const { sop, study, series, frame, imageId } = await page.evaluate(() => window.clinicalDicomPaint ?? {});
  assert.deepEqual({ sop, study, series, frame }, { sop: slice.sop_instance_uid, study: manifest.study_uid,
    series: manifest.series_uid, frame: manifest.frame_of_reference_uid }, `painted DICOM identity for ${landmark.label}`);
  const base = new URL(`cases/${manifest.case_id}/manifest.json`, page.url());
  assert.equal(imageId, `wadouri:${new URL(slice.url, base).href}`);
  assert.ok(await page.getByText(`Slice ${number} / ${manifest.slices.length}`, { exact: true }).isVisible());
  return number;
}

async function verifyTarget(page, manifest, view, id) {
  const landmark = manifest.landmarks.find((item) => item.id === id);
  assert.deepEqual(view.marker, { id, lps_mm: landmark.lps_mm });
  const [x, y, z] = subtract(landmark.lps_mm, manifest.scene_origin_lps_mm);
  assert.ok(subtract(view.camera.target, [x, z, -y]).every((n) => Math.abs(n) < 1e-6), `camera focused on ${id}`);
  assert.ok(view.camera.visible_mesh_ids.includes(id), `visible ${id} surface`);
  const control = page.getByRole("button", { name: landmark.label, exact: true });
  assert.equal(await control.getAttribute("data-testid"), `landmark.${id}`);
  assert.equal(await control.getAttribute("aria-pressed"), "true");
  for (const pane of ["ct", "mesh"]) {
    const marker = page.locator(`.${pane}-marker`);
    assert.ok(await marker.isVisible(), `visible ${pane} marker for ${id}`);
    const [m, canvas] = await Promise.all([marker.boundingBox(), page.locator(`.${pane}-viewport canvas`).boundingBox()]);
    const dx = (m.x + m.width / 2 - canvas.x) / canvas.width, dy = (m.y + m.height / 2 - canvas.y) / canvas.height;
    assert.ok(dx > 0 && dx < 1 && dy > 0 && dy < 1, `${pane} marker for ${id} is inside the rendered image`);
    if (pane === "mesh") assert.ok(Math.abs(dx - 0.5) * canvas.width < 2 && Math.abs(dy - 0.5) * canvas.height < 2,
      `3D marker for ${id} projects to the camera's focus`);
  }
  return verifyPlane(page, manifest, view, landmark);
}

const pixels = async (page, pane) => createHash("sha256").update(await page.locator(`.${pane}-viewport`).screenshot()).digest("hex");

async function noCaseChooser(page) {
  assert.equal(await page.locator('a[href*="case="]:visible, [name="case"]:visible').count(), 0);
  for (const role of ["button", "combobox", "listbox", "link"]) {
    assert.equal(await page.getByRole(role, { name: /^(?:case|cases)$|(?:choose|select|switch|change|open) (?:a |the )?case\b|case (?:chooser|selector)/i }).count(),
      0, "case selection is by direct URL only");
  }
  assert.equal(await page.locator("select:visible").evaluateAll((selects) => selects.filter((s) =>
    [...s.options].some((o) => ["kidney", "chest", "liver", "demo-001"].includes(o.value.toLowerCase()))).length), 0);
}

export async function verifyClinicalCases(context, base) {
  const origin = new URL(base).origin;
  const forbidden = [], errors = [], wrongHeaders = [], localFiles = new Set(), apiCases = new Set();
  let active, live;
  const page = await context.newPage();
  await page.addInitScript(observeDicomPaint);
  // Keep the local app/API reachable while denying internet access, including worker fetches.
  await context.route(/^https?:\/\//, (route) => {
    if (new URL(route.request().url()).origin === origin) return route.continue();
    forbidden.push(route.request().url());
    return route.abort("internetdisconnected");
  });
  await context.routeWebSocket((url) => url.origin.replace(/^ws/, "http") !== origin, (socket) => {
    forbidden.push(socket.url()); socket.close();
  });
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("response", (response) => { if (response.ok()) localFiles.add(response.url()); });
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.startsWith("/api/")) {
      const id = request.headers()["x-scrubview-case"];
      if (id !== active) wrongHeaders.push({ url: request.url(), expected: active, actual: id });
      apiCases.add(id);
    }
  });
  const sessions = new Map(), cookies = new Map();
  let manifest, read, current;
  async function open(id, reload = false) {
    active = id;
    const url = caseUrl(base, id === "kidney" ? null : id);
    const [response] = await Promise.all([page.waitForResponse((r) => /\/cases\/[^/]+\/manifest\.json$/.test(r.url())),
      reload ? page.reload() : page.goto(url)]);
    assert.equal(page.url(), url);
    assert.equal(response.url(), new URL(`cases/${id}/manifest.json`, url).href);
    assert.ok(response.ok(), `could not open ${response.url()}: ${response.status()}`);
    manifest = await response.json();
    assert.equal(manifest.case_id, id);
    await settled(page);
    live = (await page.locator(".mode").innerText()).includes("Live");
    read = await sessionReader(page, id, live);
    current = await read();
    if (sessions.has(id)) assert.equal(current.session_id, sessions.get(id), `resumed ${id} session`);
    else {
      assert.ok(current.session_id && ![...sessions.values()].includes(current.session_id), `separate session for ${id}`);
      sessions.set(id, current.session_id);
    }
    if (live) {
      const jar = await context.cookies(new URL("/api/session", base).href);
      const name = `scrubview_session_${id}`;
      assert.ok(!jar.some((cookie) => cookie.name === "scrubview_session"), "clinical navigation cannot claim the legacy phantom cookie");
      const value = jar.find((cookie) => cookie.name === name)?.value;
      assert.ok(value, `missing ${name} cookie`);
      if (cookies.has(name)) assert.equal(value, cookies.get(name), `resumed ${name}`);
      else assert.ok(![...cookies.values()].includes(value), `${name} must not reuse a different case's cookie`);
      cookies.set(name, value);
      for (const [key, saved] of cookies) assert.equal(jar.find((cookie) => cookie.name === key)?.value, saved);
    }
    await noCaseChooser(page);
    for (const target of targets[id]) {
      const landmark = manifest.landmarks.find((p) => p.id === target);
      const mesh = manifest.meshes.find((m) => m.id === target);
      assert.ok(landmark && mesh, `manifest is missing the ${target} landmark or surface`);
      assert.ok(await page.getByRole("button", { name: landmark.label, exact: true }).isVisible());
      assert.ok(localFiles.has(new URL(mesh.url, response.url()).href), `browser loaded the bundled ${target} surface`);
    }
  }
  async function change(interaction) {
    const next = current.revision + 1;
    await interaction();
    await settled(page, next);
    current = await read();
    assert.equal(current.revision, next);
    return current.view;
  }
  const field = page.getByRole("textbox", { name: "Command text" });
  const command = (text) => change(async () => { await field.fill(text); await field.press("Enter"); });
  const show = async (id) => verifyTarget(page, manifest, await command(`Show the ${id.replaceAll("-", " ")}`), id);
  async function report(notes) {
    await page.locator(".report-count").filter({ hasText: new RegExp(`^${notes.length} saved$`) }).waitFor();
    assert.deepEqual(await page.locator(".reference-note").allTextContents(), notes);
    assert.deepEqual(current.report.entries.map((r) => r.note), notes);
    for (const entry of current.report.entries) assert.ok(entry.evidence_id);
  }

  try {
    await open("kidney");
    await report([]);
    const mass = manifest.landmarks.find((p) => p.id === "renal-mass");
    await verifyPlane(page, manifest, current.view, mass); // clean root already displays the mass's plane
    const number = await show("renal-mass");
    // Click where the crosshair was painted. The picked point should be on the same DICOM plane
    // and at the mass's in-plane coordinates (within one source pixel for mouse rounding).
    const crosshair = await page.locator(".ct-marker").boundingBox();
    const picked = await change(() => page.mouse.click(crosshair.x + crosshair.width / 2, crosshair.y + crosshair.height / 2));
    assert.equal(picked.marker.id, "picked");
    assert.equal(picked.sop_instance_uid, nearestPlane(manifest, mass.lps_mm).slice.sop_instance_uid);
    const error = subtract(picked.marker.lps_mm, mass.lps_mm), axes = manifest.image_orientation_patient;
    const [rowSpacing, colSpacing] = manifest.pixel_spacing_mm;
    assert.ok(Math.abs(dot(error, axes.slice(0, 3))) <= colSpacing && Math.abs(dot(error, axes.slice(3))) <= rowSpacing,
      `the rendered renal crosshair must identify the mass's LPS coordinates, got ${picked.marker.lps_mm}`);
    await show("renal-mass");
    // Sample the actual CT canvas, excluding text and markers; no pixel value is assumed for an anatomical target.
    const tones = await page.locator(".ct-viewport canvas").evaluate((canvas) => {
      const sample = document.createElement("canvas"); sample.width = 64; sample.height = 64;
      const ctx = sample.getContext("2d"); ctx.drawImage(canvas, 0, 0, 64, 64);
      const data = ctx.getImageData(0, 0, 64, 64).data;
      return new Set(data.filter((_, i) => i % 4 === 0)).size;
    });
    assert.ok(tones > 8, "the kidney CT canvas contains rendered image contrast");
    const faceOn = await pixels(page, "mesh");
    const previousCamera = current.view.camera;
    const saved = await command("Rotate right 30 degrees");
    const yaw = ({ position, target }) => Math.atan2(position[0] - target[0], position[2] - target[2]) * 180 / Math.PI;
    assert.ok(Math.abs(((yaw(saved.camera) - yaw(previousCamera) + 360) % 360) - 30) < 1e-6);
    assert.equal(await page.getByLabel("Camera azimuth").innerText(), `${Math.round(yaw(saved.camera))}°`);
    const ctPixels = await pixels(page, "ct"), meshPixels = await pixels(page, "mesh");
    assert.notEqual(meshPixels, faceOn, "the actual renal meshes rotate");
    const note = "Renal mass reviewed from this angle.";
    await command(`Add this view to the report with the note ${note}`);
    await report([note]);
    const renalEntries = current.report.entries;
    const thumb = page.getByRole("img", { name: `Captured CT viewport at slice ${number}`, exact: true });
    const thumbnail = await thumb.getAttribute("src");
    assert.ok(thumbnail.startsWith("data:image/png;base64,"));

    await show("right-kidney");
    await command("Rotate left 15 degrees");
    const differentWindow = manifest.window_presets.find(({ voi }) => voi.lower !== saved.ct_voi.lower || voi.upper !== saved.ct_voi.upper);
    assert.ok(differentWindow, "the kidney demonstration needs a second CT window");
    const moved = await change(() => page.getByLabel("CT window").selectOption(differentWindow.id));
    assert.deepEqual(moved.ct_voi, differentWindow.voi);
    assert.notEqual(await pixels(page, "ct"), ctPixels, "changing target and window changes the rendered CT");
    await open("kidney", true);
    assert.deepEqual(current.view, moved, "reload resumes the changed view before restore");
    await report([note]);
    const restored = await change(() => page.getByRole("button", { name: "Restore view for reference 1" }).click());
    assert.deepEqual(restored, saved, "restore the entire pose, visible surfaces, marker, VOI and SOP");
    await verifyTarget(page, manifest, restored, "renal-mass");
    assert.equal(await pixels(page, "ct"), ctPixels, "restored CT and projected marker match the captured view");
    assert.equal(await pixels(page, "mesh"), meshPixels, "restored surfaces and camera match the captured view");

    for (const id of ["liver", "chest"]) {
      await open(id);
      await report([]);
      for (const target of targets[id]) await show(target);
      const hiddenNote = `${id} case only.`;
      await command(`Add this view to the report with the note ${hiddenNote}`);
      await report([hiddenNote]);
      assert.notEqual(current.report.entries[0].evidence_id, renalEntries[0].evidence_id);
    }
    await open("kidney"); // no query string, in the same tab after the chest URL
    await report([note]);
    assert.deepEqual(current.report.entries, renalEntries, "bare URL reopens only the original kidney report");
    assert.deepEqual(current.view, saved, "switching cases preserved the kidney view");
    await verifyTarget(page, manifest, current.view, "renal-mass");
    assert.ok(await thumb.isVisible() && await thumb.getAttribute("src") === thumbnail,
      "kidney report still has its own thumbnail after returning from another case");
    if (live) assert.deepEqual([...apiCases].sort(), ["chest", "kidney", "liver"]);
    assert.deepEqual(wrongHeaders, [], "every frontend API request selects the active URL's case");
    assert.deepEqual(forbidden, [], "clinical replay must use only bundled same-origin resources");
    assert.deepEqual(errors, []);
    console.log(`${live ? "Live" : "Mock"} clinical replay passed: kidney DICOM, rotate/save/reload/restore, isolated liver and chest reports, local assets only.`);
  } finally {
    await page.close();
  }
}
