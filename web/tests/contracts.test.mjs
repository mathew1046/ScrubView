import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";
import { createServer } from "vite";

const vite = await createServer({ configFile: false, cacheDir: "node_modules/.vite-contracts",
  optimizeDeps: { noDiscovery: true }, server: { middlewareMode: true, ws: false } });
after(() => vite.close());
const { ImagingCase } = await vite.ssrLoadModule("/src/fixture.ts");
const { createMockApi } = await vite.ssrLoadModule("/src/mock.ts");
const { sessionChanged } = await vite.ssrLoadModule("/src/api.ts");
const manifestUrl = new URL("../public/cases/demo-001/manifest.json", import.meta.url);
const manifest = JSON.parse(await readFile(manifestUrl, "utf8"));
const imaging = new ImagingCase(manifest, manifestUrl.href);
const storage = new Map();
Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
  getItem: (key) => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
} });
beforeEach(() => storage.clear());

const uuidV4 = /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/i;
const context = (rev) => ({ command_id: crypto.randomUUID(), expected_revision: rev, rendered_revision: rev });
const request = (rev, transcript) => ({ ...context(rev), transcript });
const action = (rev, action) => ({ ...context(rev), action });

test("plane sorting, midpoint ties, bounds, and LPS/scene round trips use patient geometry", () => {
  const shuffled = structuredClone(manifest);
  shuffled.scene_origin_lps_mm = [7, -12, 2];
  shuffled.slices.reverse().forEach((slice, index) => { slice.url = index + ".dcm"; });
  const c = new ImagingCase(shuffled, manifestUrl.href);
  assert.deepEqual(c.sliceIds, imaging.sliceIds);
  for (const { lps_mm } of manifest.landmarks) {
    const roundTrip = c.toLps(c.toScene(lps_mm));
    roundTrip.forEach((value, i) => assert.ok(Math.abs(value - lps_mm[i]) < 1e-10));
    assert.equal(c.nearest(roundTrip).sop_instance_uid, imaging.nearest(lps_mm).sop_instance_uid);
  }
  assert.equal(c.nearest([0, 0, 11.25]).sop_instance_uid, c.sliceIds[36]);
  assert.deepEqual(c.project([12, 5, 11.24], c.slices[36]), [12, 5, 10]);
  for (const point of [[100, 0, 0], [0, 150, 0], [0, 0, -80.1], [0, 0, 77.6]]) assert.equal(c.contains(point), false);
  const oblique = structuredClone(shuffled);
  oblique.image_orientation_patient = [0, 1, 0, 0, 0, 1];
  oblique.slices.forEach((s) => {
    const [x, y, z] = s.image_position_lps_mm;
    s.image_position_lps_mm = [z, x, y];
  });
  const sagittal = new ImagingCase(oblique, manifestUrl.href);
  assert.deepEqual(sagittal.sliceIds, imaging.sliceIds);
  assert.equal(sagittal.nearest([10.3, 18.4, -50.4]).sop_instance_uid, c.sliceIds[36]);
});

test("mock captures require a rendered revision; retries, conflicts and version mismatches preserve evidence", async () => {
  const api = createMockApi(imaging);
  const { session_id } = await api.createSession();
  const alpha = await api.sendCommand(request(0, "Show target Alpha"));
  const capture = request(1, "Add this view to the report with the note Alpha: Reviewed, twice!  ");
  assert.equal((await api.sendCommand({ ...capture, rendered_revision: 0 })).status, "conflict");
  const saved = await api.sendCommand(capture);
  await api.sendCommand(request(2, "Show target Beta"));
  assert.deepEqual(await api.sendCommand(capture), saved);
  assert.equal((await api.sendCommand({ ...capture, transcript: "Show target Beta" })).status, "conflict");
  assert.equal((await api.sendCommand(request(1, "Add this view to the report"))).status, "conflict");
  assert.equal((await api.getReport()).entries.length, 1);
  assert.equal((await api.getReport()).entries[0].note, "Alpha: Reviewed, twice!  ");
  const restored = await api.sendCommand(request(3, "Open reference 1"));
  assert.deepEqual(restored.view, alpha.view);
  assert.equal(restored.session_id, session_id);
  assert.match(saved.evidence_id, uuidV4);
  assert.equal(restored.restored_evidence_id, saved.evidence_id);
  assert.ok(!restored.evidence_id);
  const next = new ImagingCase({ ...manifest, asset_revision: "new-assets" }, manifestUrl.href);
  const mismatched = await createMockApi(next).sendCommand(request(4, "Open reference 1"));
  assert.equal(mismatched.status, "unsupported");
  assert.equal(mismatched.revision, 4);
  assert.ok(!mismatched.restored_evidence_id);
  const manual = await api.sendAction(action(4, { type: "OPEN_REFERENCE", evidence_id: saved.evidence_id }));
  assert.equal(manual.restored_evidence_id, saved.evidence_id);
  assert.ok(!manual.evidence_id);
  assert.deepEqual(manual.view, restored.view);
  assert.equal((await api.getReport()).entries.length, 1);
});

test("new sessions have distinct public identities and cannot reopen one another's evidence", async () => {
  const api = createMockApi(imaging);
  const first = await api.createSession();
  assert.match(first.session_id, uuidV4);
  const capture = request(0, "Save this view");
  const saved = await api.sendCommand(capture, first.session_id);
  assert.equal(saved.session_id, first.session_id);
  const previousClient = createMockApi(imaging);
  await previousClient.getSession();

  const second = await api.createSession();
  assert.match(second.session_id, uuidV4);
  assert.notEqual(second.session_id, first.session_id);
  assert.equal((await createMockApi(imaging).getSession()).session_id, second.session_id);
  const openOld = action(1, { type: "OPEN_REFERENCE", evidence_id: saved.evidence_id });
  await assert.rejects(previousClient.sendCommand(capture), sessionChanged);
  await assert.rejects(previousClient.getReport(), sessionChanged);
  await assert.rejects(api.getReport(first.session_id), sessionChanged);
  await assert.rejects(api.sendCommand(capture, first.session_id), sessionChanged);
  await assert.rejects(api.sendAction(openOld, first.session_id), sessionChanged);
  const again = await api.sendCommand(capture, second.session_id);
  assert.equal(again.session_id, second.session_id);
  assert.match(again.evidence_id, uuidV4);
  assert.notEqual(again.evidence_id, saved.evidence_id);
  const missing = await api.sendAction(openOld, second.session_id);
  assert.equal(missing.status, "clarify");
  assert.equal(missing.session_id, second.session_id);
  assert.ok(!missing.restored_evidence_id);
  assert.deepEqual((await api.getReport(second.session_id)).entries.map((e) => e.evidence_id), [again.evidence_id]);
});

test("idempotency compares nested JSON by value, keeping array order and exact transcript text significant", async () => {
  const api = createMockApi(imaging);
  const { view, session_id } = await api.createSession();
  const move = action(0, { type: "SET_CAMERA", camera: view.camera });
  const moved = await api.sendAction(move);
  assert.equal(moved.status, "applied");
  const capture = request(1, "Save this view with note: Keep this space. ");
  const saved = await api.sendCommand(capture);
  const reordered = Object.fromEntries(Object.entries(view.camera).reverse());
  assert.deepEqual(await createMockApi(imaging).sendAction({ action: { camera: reordered, type: "SET_CAMERA" },
    rendered_revision: 0, expected_revision: 0, command_id: move.command_id }), moved);
  const conflict = await api.sendAction({ ...move, action: { ...move.action, camera: {
    ...view.camera, position: [...view.camera.position].reverse(),
  } } });
  assert.equal(conflict.status, "conflict");
  assert.equal(conflict.session_id, session_id);
  assert.equal((await api.sendCommand({ ...capture, transcript: capture.transcript.trimEnd() })).status, "conflict");
  assert.deepEqual(await api.sendCommand(capture), saved);
  assert.equal((await api.getSession()).revision, 2);
});

test("asset drift preserves exact receipts within a case; another case cannot replay or list them", async () => {
  const api = createMockApi(imaging);
  const { session_id } = await api.createSession();
  const capture = request(0, "Save this view");
  const saved = await api.sendCommand(capture);
  const original = await api.getSession();
  const next = createMockApi(new ImagingCase({ ...manifest, asset_revision: "other-assets" }, manifestUrl.href));
  assert.deepEqual(await next.sendCommand(capture), saved);
  assert.equal((await next.sendCommand({ ...capture, transcript: "Show Alpha" })).status, "conflict");
  const fresh = request(1, "Save this view");
  const rejected = await next.sendCommand(fresh);
  const manual = await next.sendAction(action(1, { type: "SET_SLICE", sop_instance_uid: imaging.sliceIds[0] }));
  for (const result of [rejected, manual]) {
    assert.equal(result.status, "unsupported");
    assert.equal(result.session_id, session_id);
    assert.deepEqual(result.view, original.view);
    assert.equal(result.revision, 1);
  }
  assert.deepEqual(await api.sendCommand(fresh), rejected, "the outcome of a fresh rejection is idempotent too");

  const other = createMockApi(new ImagingCase({ ...manifest, case_id: "kidney" }, new URL("../kidney/manifest.json", manifestUrl).href));
  assert.deepEqual(await other.getReport(), { entries: [] });
  await assert.rejects(other.getReport(session_id), sessionChanged);
  await assert.rejects(other.sendCommand(capture, session_id), sessionChanged);
  const distinct = await other.sendCommand(capture);
  assert.equal(distinct.status, "applied");
  assert.notEqual(distinct.session_id, session_id);
  assert.notEqual(distinct.evidence_id, saved.evidence_id);
  assert.deepEqual(await api.getSession(), original);
  assert.deepEqual((await api.getReport()).entries.map((e) => e.evidence_id), [saved.evidence_id]);
});

test("spoken arguments retain numeric signs and reject malformed units and label hyphens", async () => {
  const api = createMockApi(imaging);
  const saved = await api.sendCommand(request(0, "Save this view"));
  const unchanged = await api.getSession();
  for (const transcript of ["Rotate right -30 degrees", "Rotate -30 degrees left", "Rotate left", "Rotate 30 degrees",
    "Rotate left right 30", "Rotate threedegrees left", "Rotate ninetydegreesright",
    "Next -3 slices", "Previous -two slices", "Back to slices", "Next 101 slices",
    "Open reference -1", "Restore report entry #0", "Open reference", "Open reference 2147483648"]) {
    assert.equal((await api.sendCommand(request(1, transcript))).status, "unsupported", transcript);
  }
  for (const transcript of ["Rotate right +30 degrees", "Next 1.5 slices", "Open reference 2", "Show -Alpha", "Use wide- window"]) {
    assert.equal((await api.sendCommand(request(1, transcript))).status, "clarify", transcript);
  }
  assert.deepEqual(await api.getSession(), unchanged);
  const turned = await api.sendCommand(request(1, "Rotate twenty-five degrees left"));
  assert.equal(turned.status, "applied");
  assert.ok(turned.view.camera.position[0] < unchanged.view.camera.position[0]);
  const next = await api.sendCommand(request(2, "Next slice"));
  assert.equal(next.view.sop_instance_uid, imaging.sliceIds[imaging.sliceIds.indexOf(unchanged.view.sop_instance_uid) + 1]);
  const back = await api.sendCommand(request(3, "Back one hundred slices"));
  assert.equal(back.view.sop_instance_uid, imaging.sliceIds[0]);
  const restored = await api.sendCommand(request(4, "Restore saved reference one"));
  assert.equal(restored.restored_evidence_id, saved.evidence_id);
  assert.deepEqual(restored.view, unchanged.view);
});

test("only an explicit capture note delimiter admits verbatim multiline dictation", async () => {
  const api = createMockApi(imaging);
  const initial = await api.getSession();
  for (const transcript of ["Save this view note keep this", "Save this view with the note:", "Save this view with note\n  ",
    "Save this view with note: first with the note second", "Save this view with note:with note:two", "Rotate right 30 degrees with note: memo",
    "Save this view and show Alpha with note: memo"]) {
    assert.equal((await api.sendCommand(request(0, transcript))).status, "clarify", transcript);
  }
  assert.deepEqual(await api.getSession(), initial);
  assert.deepEqual(await api.getReport(), { entries: [] });
  const note = "  “Alpha” and β:  Reviewed!\n  Then rotate left -30 degrees.\nDone?  \n";
  const capture = request(0, `Save the current view WITH THE NOTE:\r\n${note}`);
  const saved = await api.sendCommand(capture);
  assert.equal(saved.status, "applied");
  assert.deepEqual(await api.sendCommand(capture), saved);
  assert.deepEqual((await api.getReport()).entries.map((e) => e.note), [note]);
});

test("a v1 session gains a stable public ID without invalidating existing evidence or cached requests", async () => {
  const view = imaging.initialView();
  const capture = request(0, "Save this view with note Legacy!");
  const open = request(1, "Open reference 1");
  const entry = { evidence_id: "reference-1", note: "Legacy!", created_at: "2026-01-01T00:00:00.000Z" };
  const output = { revision: 1, view, status: "applied", message: "View saved to the report.", evidence_id: entry.evidence_id };
  const opened = { revision: 2, view, status: "applied", message: "Saved view restored." };
  storage.set("scrubview-starter-v1", JSON.stringify({ session: { revision: 2, view }, references: [{
    entry, view, series_uid: manifest.series_uid, frame_of_reference_uid: manifest.frame_of_reference_uid,
    revision: 0, event_id: capture.command_id,
  }], requests: { [capture.command_id]: { input: JSON.stringify(capture), output },
    [open.command_id]: { input: JSON.stringify(open), output: opened } } }));
  const api = createMockApi(imaging);
  const { session_id } = await api.getSession();
  assert.match(session_id, uuidV4);
  assert.equal((await createMockApi(imaging).getSession()).session_id, session_id);
  assert.deepEqual(await api.sendCommand(Object.fromEntries(Object.entries(capture).reverse())), { ...output, session_id });
  assert.deepEqual(await api.sendCommand(open), { ...opened, session_id, restored_evidence_id: entry.evidence_id });
  const second = await api.sendCommand(request(2, "Save this view"));
  assert.match(second.evidence_id, uuidV4);
  const { entries } = await api.getReport();
  assert.equal(entries.length, 2);
  assert.deepEqual(entries[0], entry);
});

test("concurrent captures cannot both claim a revision or cross a session replacement", async () => {
  const api = createMockApi(imaging);
  const results = await Promise.all([api.sendCommand(request(0, "Save this view")), api.sendCommand(request(0, "Save this view"))]);
  assert.deepEqual(results.map((r) => r.status).sort(), ["applied", "conflict"]);
  assert.equal((await api.getReport()).entries.length, 1);
  const pending = api.sendCommand(request(1, "Save this view"));
  await api.createSession();
  await assert.rejects(pending, /switched demo sessions/);
  assert.deepEqual(await api.getReport(), { entries: [] });
});
