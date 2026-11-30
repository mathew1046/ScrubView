import assert from "node:assert/strict";

export const PHANTOM = "demo-001";
export const caseHeaders = (id) => ({ "X-ScrubView-Case": id });

export function caseUrl(base, id) {
  const url = new URL(base);
  url.search = "";
  url.hash = "";
  if (id) url.searchParams.set("case", id);
  return url.href;
}

// Independent reads share the browser's cookies, but do not depend on the UI's current case header.
export async function caseJson(page, id, path) {
  const url = new URL(path, page.url()).href;
  const response = await page.request.get(url, { headers: caseHeaders(id), failOnStatusCode: true });
  return response.json();
}

// Find the case's mock record by identity; the storage key is not a published interface.
export async function mockSessionKey(page, id) {
  const keys = await page.evaluate((id) => Object.keys(sessionStorage).filter((key) => {
    try { return JSON.parse(sessionStorage.getItem(key))?.session?.view?.case_id === id; }
    catch { return false; }
  }), id);
  assert.equal(keys.length, 1, `Expected one stored mock session for ${id}`);
  return keys[0];
}

export async function sessionReader(page, id, live) {
  const key = !live && await mockSessionKey(page, id);
  return async () => {
    const state = live ? await caseJson(page, id, "/api/session") : await page.evaluate((key) => {
      const { session, references } = JSON.parse(sessionStorage.getItem(key));
      return { ...session, report: { entries: references.map(({ entry }) => entry) } };
    }, key);
    assert.equal(state.view.case_id, id, "Observed the session for the selected case");
    return state;
  };
}
