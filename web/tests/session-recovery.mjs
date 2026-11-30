import assert from "node:assert/strict";
import { PHANTOM, caseJson, caseUrl } from "./case-client.mjs";

const wait = { timeout: 35_000 }; // The viewers themselves allow 30s to render the real assets.
const commands = "**/api/session/commands";
const reports = "**/api/session/report";
const commandField = (page) => page.getByRole("textbox", { name: "Command text" });
const reportPanel = (page) => page.getByRole("region", { name: "Case report" });
const capture = (note) => "Add this view to the report with the note " + note;

async function rendered(page, revision, target) {
  await page.waitForFunction(({ revision, target }) => {
    const startupError = document.querySelector(".loading-view button") && document.querySelector(".loading-view p");
    if (startupError) throw new Error(startupError.textContent);
    const label = [...document.querySelectorAll(".case-context dt")].find((dt) => dt.textContent === "Revision");
    return document.querySelector('.viewer-grid[aria-busy="false"]') && label &&
      (revision === undefined || Number(label.nextElementSibling.textContent) === revision) &&
      (target === undefined || document.querySelector(".context-target").getAttribute("data-target") === target);
  }, { revision, target }, wait);
}

// Independent server observation; APIRequestContext shares the tabs' cookie jar but bypasses page routes.
async function session(page) {
  const current = await caseJson(page, PHANTOM, "/api/session");
  assert.equal(current.view.case_id, PHANTOM);
  return current;
}

async function newDemo(page) {
  const [response] = await Promise.all([
    page.waitForResponse("**/api/demo-sessions", wait),
    page.getByRole("button", { name: "New demo", exact: true }).click(),
  ]);
  assert.equal(response.status(), 200);
  const demo = await response.json();
  assert.ok(demo.session_id, "the new demo has a public session identity");
  await rendered(page, undefined, null); // The initial camera fit can advance the revision.
  await reportPanel(page).getByText("No saved views yet", { exact: true }).waitFor(wait);
  return demo.session_id;
}

async function submit(page, transcript) {
  await commandField(page).fill(transcript);
  const [response] = await Promise.all([
    page.waitForResponse(commands, wait), commandField(page).press("Enter"),
  ]);
  return response;
}

async function apply(page, transcript) {
  const response = await submit(page, transcript);
  assert.equal(response.status(), 200, transcript);
  const result = await response.json();
  assert.equal(result.status, "applied", result.message);
  await rendered(page, result.revision, result.view.marker?.id ?? null);
  return result;
}

async function switchedCookie(a, b, url, lowerRevision) {
  const original = await newDemo(a);
  let alpha = await apply(a, "Show target Alpha");
  if (lowerRevision) alpha = await apply(a, "Rotate right 30 degrees");
  const draft = capture("This note belongs only to the old Alpha view.");
  await commandField(a).fill(draft);

  // B first opens A's real session, then replaces the shared HTTP-only cookie via New demo.
  await b.goto(url);
  await rendered(b, alpha.revision, "alpha");
  const replacement = await newDemo(b);
  assert.notEqual(replacement, original);
  const beta = await apply(b, "Show target Beta");
  if (lowerRevision) assert.ok(beta.revision < alpha.revision, "the replacement has a lower revision");
  else assert.equal(beta.revision, alpha.revision, "both sessions must render the same revision number");
  await rendered(a, alpha.revision, "alpha");
  assert.equal(await commandField(a).inputValue(), draft);

  const [rejected] = await Promise.all([
    a.waitForResponse(commands, wait), commandField(a).press("Enter"),
  ]);
  const stale = rejected.request();
  const request = stale.postDataJSON();
  assert.equal(request.transcript, draft);
  assert.equal(request.expected_revision, alpha.revision);
  assert.equal(request.rendered_revision, alpha.revision);
  assert.equal(await stale.headerValue("X-ScrubView-Session"), original, "the guard names the rendered demo");
  assert.equal(rejected.status(), 412, "a different demo is not a revision conflict or a successful save");

  await rendered(a, beta.revision, "beta");
  assert.equal(await commandField(a).inputValue(), "", "a different demo must drop the old draft");
  await reportPanel(a).getByText("No saved views yet", { exact: true }).waitFor(wait);
  assert.equal(await reportPanel(a).getByRole("listitem").count(), 0);
  const current = await session(a);
  assert.equal(current.session_id, replacement);
  assert.equal(current.revision, beta.revision, "the stale capture did not advance Beta");
  assert.deepEqual(current.view, beta.view);
  assert.deepEqual(current.report.entries, [], "no Alpha evidence was written under Beta's cookie");
}

// A build may reconcile automatically, offer a Retry button, or keep the same draft for Enter.
// Only retry a still-pending UI action: retyping a cleared draft would be an intentional second save.
async function recoverCapture(page, note) {
  const draft = capture(note);
  const state = await page.waitForFunction(({ draft, note }) => {
    const field = document.querySelector("#command-input");
    const ready = document.querySelector('.viewer-grid[aria-busy="false"]');
    const saved = [...document.querySelectorAll(".reference-note")].some((el) => el.textContent === note);
    if (ready && saved && field.value === "") return "done";
    const retry = [...document.querySelectorAll(".command-panel button:enabled, .report-panel button:enabled")]
      .find((el) => el.getClientRects().length && /^retry\b/i.test(el.textContent.trim()));
    if (retry) return retry.textContent.trim();
    if (field.value === draft && document.querySelector('.command-form [type="submit"]:enabled') &&
        (saved || document.querySelector('[role="status"][data-kind="error"]'))) return "enter";
  }, { draft, note }, wait);
  const action = await state.jsonValue();
  if (action === "enter") await commandField(page).press("Enter");
  else if (action !== "done") await page.getByRole("button", { name: action, exact: true }).click();

  await reportPanel(page).getByText(note, { exact: true }).first().waitFor(wait);
  await page.waitForFunction(() => document.querySelector('.viewer-grid[aria-busy="false"]') &&
    document.querySelector("#command-input").value === "", undefined, wait);
  assert.deepEqual(await reportPanel(page).locator(".reference-note").allTextContents(), [note]);
}

async function interruptedCapture(page) {
  await newDemo(page);
  const alpha = await apply(page, "Show target Alpha");
  const note = "Keep this Alpha view despite the lost response.";
  const draft = capture(note);

  // Fetch first: the real service committed and issued an evidence ID, but the browser never sees it.
  const attempts = [];
  let receipt;
  const dropFirstReceipt = async (route) => {
    const body = route.request().postDataJSON();
    if (body.transcript !== draft) return route.fallback();
    attempts.push(body);
    if (attempts.length > 1) return route.fallback();
    try {
      const response = await route.fetch({ headers: { ...await route.request().allHeaders(), "x-scrubview-case": PHANTOM } });
      receipt = { status: response.status(), result: await response.json() };
    } finally {
      await route.abort("connectionreset");
    }
  };
  await page.route(commands, dropFirstReceipt);
  try {
    await commandField(page).fill(draft);
    await Promise.all([
      page.waitForEvent("requestfailed", { ...wait, predicate: (r) => r.url().endsWith("/api/session/commands") &&
        r.method() === "POST" && r.postDataJSON().transcript === draft }), commandField(page).press("Enter"),
    ]);
    assert.equal(receipt?.status, 200, "the interrupted response came from a successful live request");
    assert.equal(receipt.result.status, "applied");
    assert.ok(receipt.result.evidence_id);
    await recoverCapture(page, note);
  } finally { await page.unroute(commands, dropFirstReceipt); }

  for (const replay of attempts.slice(1)) assert.deepEqual(replay, attempts[0], "retry the exact original request");
  const after = await session(page);
  assert.equal(after.revision, alpha.revision + 1, "a retry did not apply a second capture");
  assert.deepEqual(after.report.entries.map(({ evidence_id, note }) => ({ evidence_id, note })),
    [{ evidence_id: receipt.result.evidence_id, note }]);
  const beta = await apply(page, "Show target Beta");
  const card = reportPanel(page).getByRole("listitem").filter({ hasText: note });
  await card.getByRole("button", { name: /Restore view/ }).click();
  await rendered(page, beta.revision + 1, "alpha");
  await card.getByText("Restored", { exact: true }).waitFor(wait);
  const restored = await session(page);
  assert.deepEqual(restored.view, alpha.view, "the recovered reference restores the original CT and camera");
  assert.deepEqual(restored.report, after.report);
}

async function unavailableReport(page) {
  await newDemo(page);
  const note = "A report read failure is not an empty report.";
  // Leave report reads offline long enough to observe the error even on builds that retry on their own.
  const offline = (route) => route.abort("connectionreset");
  let writes = 0;
  const countWrites = (r) => { if (r.method() === "POST" && r.url().endsWith("/api/session/commands")) writes++; };
  page.on("request", countWrites);
  await page.route(reports, offline);
  let result;
  try {
    const [response] = await Promise.all([
      submit(page, capture(note)),
      page.waitForEvent("requestfailed", { ...wait, predicate: (r) => r.method() === "GET" &&
        r.url().endsWith("/api/session/report") }),
    ]);
    assert.equal(response.status(), 200);
    result = await response.json();
    assert.equal(result.status, "applied");
    assert.deepEqual((await session(page)).report.entries.map((entry) => entry.note), [note]);

    const panel = reportPanel(page);
    await panel.getByRole("heading", { name: "Report unavailable" }).waitFor(wait);
    assert.equal(await panel.getByText("No saved views yet", { exact: true }).isVisible(), false,
      "report fetch failure must not appear as a known-empty report");
    assert.equal(await panel.getByText("0 saved", { exact: true }).isVisible(), false);
    await page.waitForFunction(() => document.querySelector("#command-input").value === "", undefined, wait);
  } finally { await page.unroute(reports, offline); }

  await recoverCapture(page, note);
  page.off("request", countWrites);
  assert.equal(writes, 1, "refresh the report without resubmitting the acknowledged command");
  const recovered = await session(page);
  assert.equal(recovered.revision, result.revision, "retrying a report read must not save the command again");
  assert.deepEqual(recovered.report.entries.map((entry) => entry.evidence_id), [result.evidence_id]);
}

export async function verifySessionRecovery(context, url) {
  const phantomUrl = caseUrl(url, PHANTOM);
  const a = await context.newPage();
  let b;
  try {
    await a.goto(phantomUrl);
    assert.equal((await a.locator(".mode").innerText()).trim(), "Live API", "session recovery needs a live console");
    await rendered(a);
    b = await context.newPage();
    await switchedCookie(a, b, phantomUrl, false);
    await switchedCookie(a, b, phantomUrl, true);
    await interruptedCapture(a);
    await unavailableReport(a);
    console.log("Live session recovery passed: shared-cookie guards, interrupted capture, restore and report retry.");
  } finally { await Promise.all([a.close(), b?.close()]); }
}
