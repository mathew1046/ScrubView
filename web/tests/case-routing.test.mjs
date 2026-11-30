import assert from "node:assert/strict";
import { randomUUID, webcrypto } from "node:crypto";
import { after, beforeEach, test } from "node:test";
import { createServer } from "vite";

const vite = await createServer({ configFile: false, cacheDir: "node_modules/.vite-case-routing",
  define: { "import.meta.env.VITE_API_MODE": JSON.stringify("live") },
  optimizeDeps: { noDiscovery: true }, server: { middlewareMode: true, ws: false } });
after(() => vite.close());
const { ImagingCase, loadCase } = await vite.ssrLoadModule("/src/fixture.ts");
const { createApi } = await vite.ssrLoadModule("/src/api.ts");
const { createMockApi } = await vite.ssrLoadModule("/src/mock.ts");

const origin = "http://console.test:8080";
const targets = {
  kidney: ["Renal mass", ["mass", "kidney mass", "index finding"]], liver: ["Liver mass", ["mass"]],
  chest: ["Heart", []], "demo-001": ["Alpha", []],
};
function fixture(slug) {
  const [label, aliases] = targets[slug];
  const manifest = {
    case_id: slug, asset_revision: "v1", series_uid: `${slug}-series`, frame_of_reference_uid: `${slug}-frame`,
    ...(slug === "demo-001" ? {} : { source: { collection: "Study", case_id: "sample", url: origin, license: "public", attribution: "Test" } }),
    scene_origin_lps_mm: [0, 0, 0], image_orientation_patient: [0, 1, 0, 0, 0, 1],
    rows: 10, columns: 10, pixel_spacing_mm: [1, 1],
    // The physical sagittal planes are out of file order, and the mark is off-plane.
    slices: [9, 1, 4].map((x) => ({ image_position_lps_mm: [x, 0, 0], sop_instance_uid: `${slug}-sop-${x}`, url: `${x}.dcm` })),
    landmarks: [{ id: label.toLowerCase().replaceAll(" ", "-"), label, aliases, lps_mm: [4.3, 2, 9] },
      ...(slug === "kidney" ? [{ id: "left-kidney", label: "Left kidney", lps_mm: [1, 2, 1] },
        { id: "right-kidney", label: "Right kidney", lps_mm: [9, 8, 1] }] : [])],
    meshes: [], window_presets: [{ id: "wide", label: "Wide", voi: { lower: -100, upper: 300 } }],
  };
  return new ImagingCase(manifest, `${origin}/cases/${slug}/manifest.json`);
}
const request = (revision, transcript) => ({ command_id: randomUUID(), expected_revision: revision, rendered_revision: revision, transcript });
const storage = new Map();
Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
  getItem: (key) => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value),
} });
beforeEach(() => storage.clear());

test("only the selected manifest is requested; ambiguous, empty and unrecognized case selectors never fetch", async (t) => {
  const urls = [];
  let responseCase;
  t.mock.method(globalThis, "fetch", async (url) => {
    urls.push(url.href);
    return Response.json(fixture(responseCase).manifest);
  });
  for (const [search, slug] of [["", "kidney"], ["?utm=demo", "kidney"], ["?case=kidney", "kidney"],
    ["?case=liver", "liver"], ["?case=chest#command-input", "chest"], ["?case=demo-001", "demo-001"]]) {
    responseCase = slug;
    assert.equal((await loadCase(new URL(`/${search}`, origin))).manifest.case_id, slug);
    assert.deepEqual(urls.splice(0), [`${origin}/cases/${slug}/manifest.json`]);
  }
  for (const search of ["?case", "?case=", "?case=Kidney", "?case=liver%20", "?case=unlisted", "?case=__proto__",
    "?case=..%2Fliver", "?case=%2F%2Felsewhere.test", "?case=kidney&case=chest", "?case=kidney&%63ase=kidney"]) {
    await assert.rejects(loadCase(new URL(`/${search}`, origin)), /case/i);
    assert.deepEqual(urls, [], search);
  }
  responseCase = "liver";
  await assert.rejects(loadCase(new URL("/", origin)), /manifest does not match/);
  assert.deepEqual(urls, [`${origin}/cases/kidney/manifest.json`]);
});

test("live calls send an explicit case on every endpoint and retain the public session guard across clients", async (t) => {
  const calls = [];
  let responseCase;
  t.mock.method(globalThis, "fetch", async (path, init) => {
    const caseId = init.headers.get("X-ScrubView-Case");
    assert.ok(Object.hasOwn(targets, caseId), `missing or incorrect case on ${path}`);
    calls.push([init.method ?? "GET", path, caseId, init.headers.get("X-ScrubView-Session")]);
    if (path === "/api/session/report") return Response.json({ entries: [] });
    return Response.json({ session_id: `public:${caseId}`, revision: 0, view: fixture(responseCase ?? caseId).initialView() });
  });
  for (const slug of Object.keys(targets)) {
    const imaging = fixture(slug);
    const a = createApi(imaging), b = createApi(imaging);
    const { session_id: id } = await a.createSession();
    assert.equal((await b.getSession()).session_id, id);
    await b.sendCommand(request(0, "Next slice"));
    await a.sendAction({ command_id: randomUUID(), expected_revision: 0, rendered_revision: 0,
      action: { type: "SET_SLICE", sop_instance_uid: imaging.sliceIds[0] } });
    await b.getReport();
    assert.deepEqual(calls.splice(0), [
      ["POST", "/api/demo-sessions", slug, null], ["GET", "/api/session", slug, null],
      ["POST", "/api/session/commands", slug, id], ["POST", "/api/session/view-actions", slug, id],
      ["GET", "/api/session/report", slug, id],
    ]);
  }
  const api = createApi(fixture("kidney"));
  await api.getSession();
  responseCase = "chest";
  await assert.rejects(api.getSession(), /different case/);
  await assert.rejects(api.sendCommand(request(0, "Next slice")), /different case/);
});

test("a clinical session opens on the exact SOP nearest its primary; only this manifest's names and aliases resolve", async () => {
  for (const [slug, phrases] of [["kidney", ["Show the mass", "Show renal-mass", "Find the index-finding"]],
    ["liver", ["Show the mass", "liver mass"]], ["chest", ["Show the heart"]]]) {
    const imaging = fixture(slug), api = createMockApi(imaging);
    const first = await api.createSession();
    const primary = imaging.manifest.landmarks[0];
    assert.equal(first.view.sop_instance_uid, `${slug}-sop-4`);
    let revision = first.revision;
    for (const transcript of phrases) {
      const result = await api.sendCommand(request(revision, transcript));
      assert.equal(result.status, "applied", transcript);
      assert.deepEqual(result.view.marker, { id: primary.id, lps_mm: primary.lps_mm });
      revision = result.revision;
    }
    for (const transcript of ["Show Alpha", slug === "chest" ? "Show the mass" : "Show the heart"]) {
      const result = await api.sendCommand(request(revision, transcript));
      assert.equal(result.status, "clarify");
      assert.equal(result.revision, revision);
      assert.doesNotMatch(result.message, /alpha|beta|heart|mass/i);
    }
    const prompt = await api.sendCommand(request(revision, slug === "kidney" ? "Show the kidney" : "Show"));
    assert.equal(prompt.status, "clarify");
    assert.equal(prompt.message, slug === "kidney" ? "Left kidney or Right kidney?" : `${primary.label}?`);
    assert.equal(prompt.revision, revision);
  }
});

test("a mock key containing a foreign session, evidence row or receipt never publishes it", async () => {
  const phantom = createMockApi(fixture("demo-001")), kidney = createMockApi(fixture("kidney"));
  const capture = request(0, "Save this view with note: private note");
  await phantom.sendCommand(capture);
  const old = JSON.parse(storage.get("scrubview-starter-v1"));
  const session = await kidney.createSession();
  const [key, clean] = [...storage].find(([, raw]) => JSON.parse(raw).session.session_id === session.session_id);
  for (const foreign of [{ session: old.session }, { references: old.references }, { requests: old.requests }]) {
    storage.set(key, JSON.stringify({ ...JSON.parse(clean), ...foreign }));
    await assert.rejects(kidney.getReport(), /different case/);
    await assert.rejects(kidney.sendCommand(capture), /different case/);
  }
  await kidney.createSession();
  assert.deepEqual(await kidney.getReport(), { entries: [] });
  assert.equal((await phantom.getReport()).entries[0].note, "private note");
});

test("plain HTTP can create and replay an exact capture, retaining note whitespace and conflict detection", async (t) => {
  // Web Crypto's randomUUID and subtle are secure-context-only. getRandomValues remains available.
  const http = t.mock.getter(globalThis, "crypto", () => ({ getRandomValues: webcrypto.getRandomValues.bind(webcrypto) }));
  const imaging = fixture("kidney"), api = createMockApi(imaging);
  const capture = request(0, "Save this view with note: Review  ");
  const saved = await api.sendCommand(capture);
  assert.equal(saved.status, "applied");
  assert.match(saved.evidence_id, /^[\da-f-]{36}$/i);
  assert.deepEqual(await createMockApi(imaging).sendCommand(capture), saved);
  assert.equal((await api.sendCommand({ ...capture, transcript: capture.transcript.trimEnd() })).status, "conflict");
  http.mock.restore();
  assert.deepEqual(await api.sendCommand(capture), saved);
  assert.deepEqual((await api.getReport()).entries.map(({ note }) => note), ["Review  "]);
});
