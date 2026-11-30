import { createMockApi } from "./mock";
import type { CaseSlug, ImagingCase } from "./fixture";
import type {
  ActionRequest,
  CommandRequest,
  MutationResult,
  ReportEntry,
  ScrubViewApi,
  Session,
} from "./types";

export class SessionMissingError extends Error {}
export class SessionReplacedError extends Error {}
export class RequestRejectedError extends Error {}

export function sessionChanged(error: unknown) {
  return error instanceof SessionMissingError || error instanceof SessionReplacedError;
}

async function request<T>(slug: CaseSlug, path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  headers.set("X-ScrubView-Case", slug);
  const response = await fetch(`/api${path}`, { cache: "no-store", signal: AbortSignal.timeout(15000), ...init, headers });
  if (response.status === 404) throw new SessionMissingError("This demo session is no longer available.");
  if (response.status === 412) throw new SessionReplacedError("This browser switched demo sessions.");
  if (!response.ok && !(response.status === 409 && init?.body)) {
    const message = `The API returned HTTP ${response.status}.`;
    if (response.status >= 400 && response.status < 500 && response.status !== 408) {
      throw new RequestRejectedError(message);
    }
    throw new Error(message);
  }
  if (!response.headers.get("content-type")?.includes("application/json")) {
    throw new Error("The API did not return JSON. Check that FastAPI is running on port 8000.");
  }
  return response.json() as Promise<T>;
}

function createLiveApi(slug: CaseSlug): ScrubViewApi {
  let lastSession: string | undefined;

  async function readSession(path: string, init?: RequestInit) {
    const { session_id, revision, view } = await request<Session>(slug, path, init);
    if (!session_id) throw new Error("The API did not identify the demo session.");
    if (view?.case_id !== slug) throw new Error("The API returned a session for a different case.");
    lastSession = session_id;
    return { session_id, revision, view };
  }

  function sessionHeaders(id = lastSession) {
    if (!id) throw new SessionMissingError("Open the demo session first.");
    return { "X-ScrubView-Session": id };
  }

  async function post(path: string, body: ActionRequest | CommandRequest, id = lastSession) {
    const result = await request<MutationResult>(slug, path, {
      method: "POST", headers: { ...sessionHeaders(id), "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    if (!result.session_id) throw new Error("The API did not identify the command's session.");
    if (result.session_id !== id) throw new SessionReplacedError("This browser switched demo sessions.");
    if (result.view?.case_id !== slug) throw new Error("The API returned a receipt for a different case.");
    return result;
  }

  return {
    createSession: () => readSession("/demo-sessions", { method: "POST" }),
    getSession: () => readSession("/session"),
    sendCommand: (body, id) => post("/session/commands", body, id),
    sendAction: (body, id) => post("/session/view-actions", body, id),
    getReport: (id) => request<{ entries: ReportEntry[] }>(slug, "/session/report", { headers: sessionHeaders(id) }),
  };
}

export const apiMode = import.meta.env.VITE_API_MODE === "live" ? "live" : "mock";
export const createApi = (imaging: ImagingCase) => apiMode === "live" ? createLiveApi(imaging.manifest.case_id) : createMockApi(imaging);
