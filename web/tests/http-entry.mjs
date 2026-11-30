// localhost is a secure context even over HTTP. A judge opening a host's port
// gets ordinary HTTP, with a different set of browser APIs available.
import assert from "node:assert/strict";
import { chromium } from "playwright";

const endpoint = new URL(process.env.SCRUBVIEW_TEST_URL || "http://127.0.0.1:8080/");
const target = new URL("/", endpoint);
target.hostname = "scrubview-judge.test";
assert.equal(target.protocol, "http:");

const browser = await chromium.launch({
  channel: process.env.SCRUBVIEW_BROWSER_CHANNEL || undefined,
  args: ["--no-proxy-server", `--host-resolver-rules=MAP ${target.hostname} ${endpoint.hostname}`],
});
try {
  const page = await browser.newPage();
  // Only the application origin is reachable, including for CT, meshes and workers.
  await page.route(/^https?:/, (route) => new URL(route.request().url()).origin === target.origin
    ? route.continue() : route.abort());
  const ready = () => page.waitForFunction(() => {
    const error = document.querySelector(".notice-error");
    if (error) throw new Error(error.textContent);
    return document.querySelector('.viewer-grid[aria-busy="false"]') &&
      document.querySelector(".ct-viewport canvas") && document.querySelector(".mesh-viewport canvas");
  }, undefined, { timeout: 45000 });

  await page.goto(target.href);
  assert.equal(await page.evaluate(() => window.isSecureContext), false);
  await ready();
  const field = page.getByRole("textbox", { name: "Command text" });
  await field.fill("Show the renal mass");
  const [response] = await Promise.all([
    page.waitForResponse((res) => new URL(res.url()).pathname === "/api/session/commands" && res.request().method() === "POST"),
    field.press("Enter"),
  ]);
  assert.ok(response.ok(), `command HTTP ${response.status()}`);
  const { status, view } = await response.json();
  assert.deepEqual([status, view.case_id, view.marker?.id], ["applied", "kidney", "renal-mass"]);
  await ready();
  console.log("External HTTP entry passed: kidney CT, 3D and a keyless command on the published port.");
} finally {
  await browser.close();
}
