import assert from "node:assert/strict";
import { chromium } from "playwright";
import { PHANTOM, caseHeaders, caseJson, caseUrl } from "./case-client.mjs";

// Model-first replay of paraphrases on the shipped axial phantom. Even the missing
// reference is a grounded OPEN_REFERENCE proposal; only the reducer rejects it.
const note = "Alpha, reviewed: keep this angle!";
const cases = [
  ["Would you bring Alpha into view?", "target", "alpha"],
  ["Could you scoot forward two slices?", "step", 2],
  ["Would you swing the camera 25 degrees left?", "orbit", -25],
  ["Could we try the wide window?", "window", "wide"],
  [`Could you bookmark the current perspective with the note: ${note}`, "save", note],
  ["Would you bring Beta into view?", "target", "beta"],
  ["Could you recall the first report entry?", "open", 1],
  ["Could you recall the ninth report entry?", "missing", 9],
];

function checkView(actual, before, intent, arg, manifest, saved) {
  const expected = structuredClone(before);
  const c = expected.camera;
  switch (intent) {
    case "target": {
      const { id, lps_mm } = manifest.landmarks.find((p) => p.id === arg);
      const [x, y, z] = lps_mm.map((n, i) => n - manifest.scene_origin_lps_mm[i]);
      const focus = [x, z, -y];
      c.position = focus.map((n, i) => n + (c.position[i] - c.target[i]));
      c.target = focus;
      expected.marker = { id, lps_mm };
      expected.sop_instance_uid = manifest.slices.find((s) => s.image_position_lps_mm[2] === lps_mm[2]).sop_instance_uid;
      break;
    }
    case "step": {
      const i = manifest.slices.findIndex((s) => s.sop_instance_uid === before.sop_instance_uid);
      expected.sop_instance_uid = manifest.slices[i + arg].sop_instance_uid;
      break;
    }
    case "orbit": {
      const [x, , z] = c.position.map((n, i) => n - c.target[i]);
      const r = arg * Math.PI / 180;
      const position = [c.target[0] + x * Math.cos(r) + z * Math.sin(r), c.position[1],
        c.target[2] - x * Math.sin(r) + z * Math.cos(r)];
      assert.equal(actual.camera.position.length, position.length);
      assert.ok(position.every((v, i) => Math.abs(v - actual.camera.position[i]) < 1e-7), "wrong orbit position");
      c.position = actual.camera.position; // Only the trigonometric result needs tolerance.
      break;
    }
    case "window": expected.ct_voi = manifest.window_presets.find((p) => p.id === arg).voi; break;
    case "open": return assert.deepEqual(actual, saved[arg - 1]?.view);
    case "save": break;
    default: assert.fail(`Unexpected applied action for ${intent} ${arg}`);
  }
  assert.deepEqual(actual, expected);
}

async function replay(page, url) {
  await page.goto(caseUrl(url, PHANTOM));
  assert.match(await page.locator(".mode").innerText(), /Live API/, "Replay requires the live API console");
  await page.locator('.viewer-grid[aria-busy="false"]').waitFor({ timeout: 35000 });
  // Timestamp in the page: protocol, report-read and assertion overhead are outside the interval.
  await page.evaluate(() => document.querySelector(".command-form").addEventListener("submit", () => {
    const start = performance.now();
    window.replayPaint = null;
    const grid = document.querySelector(".viewer-grid");
    const observer = new MutationObserver(() => {
      if (grid.getAttribute("aria-busy") !== "false") return;
      window.replayPaint = { ms: performance.now() - start,
        revision: Number(document.querySelector(".case-context div:last-child dd").textContent),
        message: document.querySelector('[role="status"]').textContent };
      observer.disconnect();
    });
    observer.observe(grid, { attributes: true, attributeFilter: ["aria-busy"] });
  }, true));
  const get = (path) => caseJson(page, PHANTOM, path);
  const manifest = await get(`cases/${PHANTOM}/manifest.json`);
  assert.equal(manifest.case_id, PHANTOM);
  const commandUrl = new URL("/api/session/commands", page.url()).href;
  const field = page.getByRole("textbox", { name: "Command text" });
  const times = [], saved = [];
  let before = await get("/api/session");
  assert.equal(before.view.case_id, PHANTOM);
  assert.deepEqual(before.report.entries, [], "expected a fresh browser session");
  const counts = { applied: 0, clarify: 0, unavailable: 0, unsupported: 0 };
  let checked = 0, incorrectWrites = 0;
  try {
    for (const [text, intent, arg] of cases) {
      await field.fill(text);
      const [http] = await Promise.all([
        page.waitForResponse((r) => r.url() === commandUrl && r.request().method() === "POST" &&
          r.request().postDataJSON().transcript === text), field.press("Enter"),
      ]);
      assert.equal(http.status(), 200, text);
      const result = await http.json();
      assert.ok(Object.hasOwn(counts, result.status), `Unexpected command status: ${result.status}`);
      counts[result.status]++;
      const painted = await (await page.waitForFunction(() => window.replayPaint, undefined, { timeout: 35000 })).jsonValue();
      assert.deepEqual([painted.revision, painted.message], [result.revision, result.message], text);
      const after = await get("/api/session");
      checked++;
      try {
        assert.equal(after.session_id, before.session_id);
        if (result.status === "applied") {
          assert.equal(after.revision, before.revision + 1);
          checkView(after.view, before.view, intent, arg, manifest, saved);
          if (intent === "save") {
            const entries = after.report.entries;
            assert.ok(result.evidence_id && !before.report.entries.some((e) => e.evidence_id === result.evidence_id));
            assert.deepEqual(entries.slice(0, -1), before.report.entries);
            assert.deepEqual([entries.at(-1).evidence_id, entries.at(-1).note], [result.evidence_id, arg]);
            saved.push({ id: result.evidence_id, view: before.view });
          } else assert.deepEqual(after.report, before.report);
        } else assert.deepEqual(after, before, "non-applied command changed the session or report");
      } catch (cause) { incorrectWrites++; throw new Error(`Incorrect write: ${text}`, { cause }); }
      assert.deepEqual([result.session_id, result.revision, result.view], [after.session_id, after.revision, after.view], text);
      assert.equal(result.evidence_id, intent === "save" && result.status === "applied" ? saved.at(-1).id : null, text);
      assert.equal(result.restored_evidence_id, intent === "open" && result.status === "applied" ? saved[arg - 1].id : null, text);
      if (result.status === "applied" || (intent === "missing" && result.status === "clarify" && result.message === "Choose an existing report entry.")) times.push(painted.ms);
      else console.log(`${result.status}: ${text} — ${result.message}`);
      before = after;
    }
  } finally {
    times.sort((a, b) => a - b);
    const percentile = (p) => times.length ? `${Math.round(times[Math.ceil(times.length * p) - 1])} ms` : "n/a";
    console.log(`Model replay: ${times.length}/${cases.length} exact outcomes, ${checked} checked, ${incorrectWrites} incorrect writes.`);
    console.log(`API outcomes: ${Object.entries(counts).map(([status, n]) => `${n} ${status}`).join(", ")}.`);
    console.log(`Submit to both panels ready (exact outcomes, n=${times.length}): p50 ${percentile(.5)}, p95 ${percentile(.95)}.`);
  }
  if (times.length !== cases.length) process.exitCode = 1;
}

const url = process.argv[2] || process.env.SCRUBVIEW_TEST_URL;
if (!url) throw new Error("Usage: node web/tests/model-replay.mjs <live-console-url> (or set SCRUBVIEW_TEST_URL)");
const browser = await chromium.launch({ channel: process.env.SCRUBVIEW_BROWSER_CHANNEL || undefined });
try { await replay(await browser.newPage({ viewport: { width: 1440, height: 1000 }, extraHTTPHeaders: caseHeaders(PHANTOM) }), url); }
finally { await browser.close(); }
