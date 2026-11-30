import assert from "node:assert/strict";
import { performance } from "node:perf_hooks";
import { PHANTOM, mockSessionKey } from "./case-client.mjs";

// Label each utterance independently of the parser. Compare the entire resulting
// view so an otherwise-correct rotation cannot silently move a slice or a point.
const corpus = [
  ["Show the target", "clarify"], ["Find target Gamma", "clarify"], ["Open reference 3", "clarify"],
  ["Annotate this scan", "unsupported"], ["Use the unknown window", "clarify"],
  ["Show target Alpha", "target", "alpha"], ["Find Beta", "target", "beta"],
  ["Jump to the target Alpha", "target", "alpha"], ["Show the target", "target", "alpha"],
  ["Next slice", "step", 1], ["Go to the next three slices", "step", 3],
  ["Previous two slices", "step", -2], ["Back one slice", "step", -1],
  ["Next 100 slices", "step", 100], ["Next slice", "step", 1],
  ["Previous 100 slices", "step", -100], ["Previous slice", "step", -1],
  ["Go to next five slices", "step", 5], ["Next 0 slices", "unsupported"],
  ["Find target Beta", "target", "beta"], ["Rotate right 30 degrees", "orbit", 30],
  ["Rotate 15 degrees left", "orbit", -15], ["Rotate left 45 degrees", "orbit", -45],
  ["Rotate 90 degrees right", "orbit", 90], ["Rotate right 0 degrees", "unsupported"],
  ["Rotate left 181 degrees", "unsupported"], ["Use the wide window", "window", "wide"],
  ["Use soft-tissue window", "window", "soft-tissue"], ["Use the soft tissue window", "window", "soft-tissue"],
  ["Show Alpha", "target", "alpha"], ["Rotate right 180 degrees", "orbit", 180],
  ["Add this view to the report with the note Alpha, reviewed!", "save", "Alpha, reviewed!"],
  ["Show Beta", "target", "beta"], ["Use wide window", "window", "wide"],
  ["Save this view with the note Beta.", "save", "Beta."], ["Open reference 1", "open", 1],
  ["Restore report entry 2", "open", 2], ["Open saved reference 4", "clarify"],
  ["Previous ten slices", "step", -10], ["Open reference 1", "open", 1],
];

export async function checkCommands(page, live, state, manifest) {
  assert.equal(manifest.case_id, PHANTOM, "the labelled 40-command corpus measures the phantom");
  await page.getByRole("button", { name: "New demo" }).click();
  await page.waitForFunction(() => document.querySelector('.viewer-grid[aria-busy="false"]') &&
    document.querySelector(".case-context div:last-child dd").textContent === "0");
  const field = page.getByRole("textbox", { name: "Command text" });
  const refs = [], times = [];
  const storeKey = !live && await mockSessionKey(page, PHANTOM);
  const submitted = new Set(live ? [] : await page.evaluate((key) =>
    Object.keys(JSON.parse(sessionStorage.getItem(key)).requests), storeKey));
  for (const [transcript, intent, arg] of corpus) {
    const before = await state();
    let expected = structuredClone(before.view);
    const camera = expected.camera;
    const index = manifest.slices.findIndex((s) => s.sop_instance_uid === expected.sop_instance_uid);
    switch (intent) {
      case "step":
        expected.sop_instance_uid = manifest.slices[Math.max(0, Math.min(63, index + arg))].sop_instance_uid;
        break;
      case "window":
        expected.ct_voi = manifest.window_presets.find((p) => p.id === arg).voi;
        break;
      case "target": {
        const { id, lps_mm } = manifest.landmarks.find((p) => p.id === arg);
        const [x, y, z] = lps_mm;
        const focus = [x, z, -y];
        camera.position = focus.map((n, i) => n + camera.position[i] - camera.target[i]);
        camera.target = focus;
        expected.marker = { id, lps_mm };
        expected.sop_instance_uid = manifest.slices[arg === "alpha" ? 36 : 23].sop_instance_uid;
        break;
      }
      case "orbit": {
        const [x, y, z] = camera.position.map((n, i) => n - camera.target[i]);
        const rad = arg * Math.PI / 180;
        camera.position = [x * Math.cos(rad) + z * Math.sin(rad), y, z * Math.cos(rad) - x * Math.sin(rad)]
          .map((n, i) => n + camera.target[i]);
        break;
      }
      case "save": refs.push({ view: expected, note: arg }); break;
      case "open": expected = structuredClone(refs[arg - 1].view); break;
    }
    await field.fill(transcript);
    const pending = live && page.waitForResponse((r) => r.url().endsWith("/api/session/commands") &&
      r.request().postDataJSON()?.transcript === transcript);
    const start = performance.now();
    await field.press("Enter");
    let id, response;
    if (pending) {
      const result = await pending;
      id = result.request().postDataJSON().command_id;
      response = await result.json();
    } else {
      const fresh = await page.waitForFunction(({ previous, storeKey }) => {
        const requests = JSON.parse(sessionStorage.getItem(storeKey)).requests;
        const key = Object.keys(requests).find((k) => !previous.includes(k));
        return key && [key, requests[key].output];
      }, { previous: [...submitted], storeKey });
      [id, response] = await fresh.jsonValue();
      await fresh.dispose();
    }
    assert.ok(id && !submitted.has(id), `Fresh submission for ${transcript}`);
    submitted.add(id);
    const status = ["clarify", "unsupported"].includes(intent) ? intent : "applied";
    assert.equal(response.status, status, transcript);
    assert.equal(response.revision, before.revision + Number(status === "applied"), transcript);
    await page.waitForFunction((message) => document.querySelector('.viewer-grid[aria-busy="false"]') &&
      document.querySelector('[role="status"]').textContent === message, response.message);
    times.push(performance.now() - start);
    const actual = (await state()).view;
    actual.camera.position.forEach((n, i) => assert.ok(Math.abs(n - expected.camera.position[i]) < 1e-7, transcript));
    assert.deepEqual({ ...actual, camera: { ...actual.camera, position: expected.camera.position } }, expected, transcript);
    assert.deepEqual(await page.locator(".reference-list p").allTextContents(), refs.map((r) => r.note), transcript);
  }
  times.sort((a, b) => a - b);
  const percentile = (p) => Math.round(times[Math.ceil(p * times.length) - 1]);
  console.log(`${live ? "Live" : "Mock"} deterministic commands: ${corpus.length}/${corpus.length} expected outcomes, 0 incorrect writes. Submit to rendered p50 ${percentile(.5)} ms, p95 ${percentile(.95)} ms.`);
}
