import { SessionReplacedError } from "./api";
import type { ImagingCase } from "./fixture";
import { randomId } from "./randomId";
import type {
  ActionRequest, Camera, CaseView, CommandRequest, MutationResult, ReportEntry,
  ScrubViewApi, Session, ViewAction,
} from "./types";

interface SavedReference {
  entry: ReportEntry;
  view: CaseView;
  series_uid: string;
  frame_of_reference_uid: string;
  revision: number;
  event_id: string;
}

interface MockSession {
  session: Session;
  references: SavedReference[];
  requests: Record<string, ({ hash: string } | { input: string }) & { output: MutationResult }>;
}

const legacyStorageKey = "scrubview-starter-v1";
const commandsPath = "/api/session/commands";
const actionsPath = "/api/session/view-actions";
const noteHint = "Use one ‘with the note’ delimiter followed by the text to save.";
const angleHint = "Choose a rotation between 1 and 180 degrees.";
const stepHint = "Choose a slice count between 1 and 100.";
const entryHint = "Choose a positive, whole report entry number.";
const strayHyphen = /(?<![\p{L}\p{N}_])-|-(?![\p{L}\p{N}_])/u;
const contextualTargets = ["target", "mark", "it"];

function canonicalJson(value: unknown) {
  return JSON.stringify(value, (_, item) => item && typeof item === "object" && !Array.isArray(item)
    ? Object.fromEntries(Object.keys(item).sort().map((key) => [key, item[key]])) : item);
}

async function requestFingerprint(text: string) {
  // SubtleCrypto is unavailable on plain HTTP. Keep the exact canonical request there.
  if (!crypto.subtle) return `json:${text}`;
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

function phrase(text: string) {
  return text.toLowerCase().trim().replace(/[.!?]+$/, "").trim().replace(/\s+/g, " ");
}

function alias(label: string) {
  return phrase(label.replace(/-/g, " "));
}

function targetAlias(label: string) {
  return alias(label).replace(/^the /, "").replace(/^target /, "");
}

const units = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(" ");
const numberWords = new Map(units.map((word, i) => [word, i]));
"twenty thirty forty fifty sixty seventy eighty ninety".split(" ").forEach((word, i) => {
  const tens = (i + 2) * 10;
  numberWords.set(word, tens);
  for (let n = 1; n < 10; n++) numberWords.set(`${word} ${units[n]}`, tens + n);
});
for (const [word, n] of [...numberWords]) if (n) numberWords.set(`one hundred ${word}`, 100 + n);
numberWords.set("one hundred", 100);

function quantity(text: string, limit: number) {
  // Hyphens may join number words (twenty-five); a sign is never a separator.
  const words = text.replace(/(?<=[a-z])-(?=[a-z])/g, " ");
  const n = /^\d+$/.test(text) ? Number(text) : numberWords.get(words);
  return n !== undefined && n >= 1 && n <= limit ? n : undefined;
}

function referenceNumber(text: string) {
  const open = text.match(/^(?:open|restore) (?:saved )?(?:reference|report entry) #?(.+)$/);
  return open ? quantity(open[1], 2 ** 31 - 1) : undefined;
}

function splitNote(transcript: string) {
  // Interpret only the instruction, never the text dictated after the delimiter.
  const delimiter = /(?<!\S)with\s+(?:the\s+)?note\b/i;
  const marker = delimiter.exec(transcript);
  if (!marker) return { instruction: transcript, note: undefined };
  const instruction = transcript.slice(0, marker.index);
  const suffix = transcript.slice(marker.index + marker[0].length);
  const separator = /^(?:[^\S\r\n]*:(?:\r\n|\s)?|\r\n|\s)/.exec(suffix);
  if (!instruction.trim() || !separator) return;
  const note = suffix.slice(separator[0].length);
  if (note.trim() && !delimiter.test(note)) return { instruction, note };
}

function result(data: MockSession, status: MutationResult["status"], message: string): MutationResult {
  return { ...data.session, status, message };
}

function apply(data: MockSession, view: CaseView, message: string) {
  data.session = { ...data.session, revision: data.session.revision + 1, view };
  return result(data, "applied", message);
}

function rotate(camera: Camera, degrees: number): Camera {
  const [tx, , tz] = camera.target;
  const x = camera.position[0] - tx;
  const z = camera.position[2] - tz;
  const angle = degrees * Math.PI / 180;
  return { ...camera, position: [tx + x * Math.cos(angle) + z * Math.sin(angle),
    camera.position[1], tz - x * Math.sin(angle) + z * Math.cos(angle)] };
}

export function createMockApi(imaging: ImagingCase): ScrubViewApi {
  const { manifest, sliceIds } = imaging;
  const storageKey = manifest.case_id === "demo-001" ? legacyStorageKey : `${legacyStorageKey}:${manifest.case_id}`;
  let lastSession: string | undefined;

  function targetHint(label?: string) {
    let choices = manifest.landmarks;
    if (!choices.length) return "This case has no named targets.";
    if (label && !contextualTargets.includes(label)) {
      // A partial name narrows a question; it never selects a target. Prefer actual labels over incidental aliases.
      const mentions = (name: string) => ` ${targetAlias(name)} `.includes(` ${label} `);
      const named = choices.filter((item) => mentions(item.id) || mentions(item.label));
      choices = named.length ? named : choices.filter((item) => item.aliases?.some(mentions));
    }
    return choices.length ? choices.map((item) => item.label).join(" or ") + "?" : "Choose a named target from this case.";
  }

  function reset(): MockSession {
    const data = { session: { session_id: randomId(), revision: 0, view: imaging.initialView() }, references: [], requests: {} };
    sessionStorage.setItem(storageKey, JSON.stringify(data));
    return data;
  }

  function read(expectedSession?: string): MockSession {
    const saved = sessionStorage.getItem(storageKey);
    const data: MockSession = saved ? JSON.parse(saved) : reset();
    // Check ownership before binding, migrating, listing evidence, or replaying a cached receipt.
    const foreign = (view: CaseView) => view?.case_id !== manifest.case_id;
    if (foreign(data.session.view) || data.references.some(({ view }) => foreign(view)) ||
        Object.values(data.requests).some(({ output }) => foreign(output.view))) {
      throw new Error("The stored session contains data from a different case. Start a new demo.");
    }
    if (!data.session.session_id) {
      // Keep existing references (including their published IDs) and replay history on upgrade.
      data.session.session_id = randomId();
      sessionStorage.setItem(storageKey, JSON.stringify(data));
    }
    if (expectedSession !== undefined && data.session.session_id !== expectedSession) {
      throw new SessionReplacedError("This browser switched demo sessions.");
    }
    return data;
  }

  function bind(data: MockSession) {
    lastSession = data.session.session_id;
    return data.session;
  }

  function boundId() {
    return lastSession ?? bind(read()).session_id;
  }

  function assetError(view: CaseView) {
    if (view.case_id !== manifest.case_id) return "This view belongs to a different case.";
    if (view.asset_revision !== manifest.asset_revision) return "This view belongs to a different asset revision.";
  }

  async function mutate<T extends CommandRequest | ActionRequest>(endpoint: string, body: T,
    operation: (data: MockSession, request: T) => MutationResult, expectedSession = boundId()) {
    const request = structuredClone(body);
    const canonical = canonicalJson({ endpoint, ...request });
    const hash = await requestFingerprint(canonical);
    // Read after hashing so another in-flight mutation can't be overwritten with an old snapshot.
    const data = read(expectedSession);
    if (Object.hasOwn(data.requests, request.command_id)) {
      const previous = data.requests[request.command_id];
      if ("hash" in previous) {
        if (previous.hash === hash || (previous.hash.startsWith("json:") && previous.hash.slice(5) === canonical)) {
          return { ...previous.output, session_id: data.session.session_id };
        }
      } else {
        const legacy: CommandRequest | ActionRequest = JSON.parse(previous.input);
        const path = "transcript" in legacy ? commandsPath : actionsPath;
        if (canonicalJson({ endpoint: path, ...legacy }) === canonical) {
          const output = { ...previous.output, session_id: data.session.session_id };
          if (output.status === "applied") {
            if ("transcript" in legacy) {
              const number = referenceNumber(phrase(legacy.transcript));
              if (number) output.restored_evidence_id = data.references[number - 1]?.entry.evidence_id;
            } else if (legacy.action.type === "OPEN_REFERENCE") output.restored_evidence_id = legacy.action.evidence_id;
          }
          data.requests[request.command_id] = { hash, output };
          sessionStorage.setItem(storageKey, JSON.stringify(data));
          return output;
        }
      }
      return result(data, "conflict", "This command ID was used for a different request.");
    }
    if (data.session.revision !== request.expected_revision) {
      return result(data, "conflict", "The view changed. Review the current view and try again.");
    }
    const error = assetError(data.session.view);
    const output = error ? result(data, "unsupported", `${error} Start a new demo session.`) : operation(data, request);
    if (output.status !== "conflict") {
      data.requests = { ...data.requests, [request.command_id]: { hash, output } };
      sessionStorage.setItem(storageKey, JSON.stringify(data));
    }
    return output;
  }

  function restore(data: MockSession, saved?: SavedReference) {
    if (!saved) return result(data, "clarify", "Choose an existing report entry.");
    const error = assetError(saved.view);
    if (error) return result(data, "unsupported", error);
    if (saved.frame_of_reference_uid !== manifest.frame_of_reference_uid) return result(data, "unsupported", "This report entry belongs to a different frame of reference.");
    if (saved.series_uid !== manifest.series_uid) return result(data, "unsupported", "This report entry belongs to a different image series.");
    if (!sliceIds.includes(saved.view.sop_instance_uid)) return result(data, "unsupported", "That slice is unavailable in this case.");
    return { ...apply(data, saved.view, "Saved view restored."), restored_evidence_id: saved.entry.evidence_id };
  }

  function act(data: MockSession, action: ViewAction) {
    const { view } = data.session;
    switch (action.type) {
      case "SET_SLICE":
        return sliceIds.includes(action.sop_instance_uid)
          ? apply(data, { ...view, sop_instance_uid: action.sop_instance_uid }, "Slice selected.")
          : result(data, "unsupported", "That slice is unavailable in this case.");
      case "SELECT_POINT":
        return imaging.contains(action.lps_mm)
          ? apply(data, imaging.focus(view, { id: "picked", lps_mm: action.lps_mm }), "Point selected.")
          : result(data, "unsupported", "Pick a point inside the imaging stack.");
      case "SET_WINDOW": {
        const label = alias(action.preset_id);
        const preset = manifest.window_presets.find((item) => alias(item.id) === label || alias(item.label) === label);
        return preset ? apply(data, { ...view, ct_voi: preset.voi }, "Using " + preset.label + ".")
          : result(data, "clarify", "Choose a display preset from this case.");
      }
      case "SET_CAMERA":
        return apply(data, { ...view, camera: action.camera }, "Camera pose saved.");
      case "OPEN_REFERENCE":
        return restore(data, data.references.find((saved) => saved.entry.evidence_id === action.evidence_id));
    }
  }

  function command(data: MockSession, request: CommandRequest): MutationResult {
    const { transcript } = request;
    const help = "Try showing a named target, rotating right 30 degrees, or saving this view.";
    if (!transcript.trim() || [...transcript].length > 2000 || transcript.includes("\0")) return result(data, "unsupported", help);
    const parts = splitNote(transcript);
    if (!parts) return result(data, "clarify", noteHint);
    const { instruction, note } = parts;
    const text = phrase(instruction);
    if (!text || /[,;:.!?/\\|&+]|\b(?:and|or|then|also|but|instead|except|before|after|while|unless|if|not|no|never|without|rather|neither|nor)\b|n['’]t\b/.test(text)) {
      return result(data, "clarify", "Please give one instruction at a time.");
    }
    const { view, revision } = data.session;
    if (/^(?:add this view to (?:the )?report|save (?:this|the current) view)$/.test(text)) {
      if (request.rendered_revision !== revision) return result(data, "conflict", "Wait for both panels to display the current view before saving.");
      const entry = { evidence_id: randomId(), note: note ?? "", created_at: new Date().toISOString() };
      data.references.push({ entry, view, revision, event_id: request.command_id,
        series_uid: manifest.series_uid, frame_of_reference_uid: manifest.frame_of_reference_uid });
      return { ...apply(data, view, "View saved to the report."), evidence_id: entry.evidence_id };
    }
    if (note !== undefined || /\b(?:notes?|saying|entitled)\b/.test(text)) return result(data, "clarify", noteHint);
    const show = text.match(/^(?:show|find|jump to|select) (.+)$/);
    const rawLabel = show?.[1] ?? text;
    const label = targetAlias(rawLabel);
    const contextual = show && contextualTargets.includes(rawLabel.replace(/^the /, ""));
    const named = strayHyphen.test(rawLabel) ? [] : manifest.landmarks.filter((item) =>
      [item.id, item.label, ...(item.aliases ?? [])].some((name) => targetAlias(name) === label));
    const point = contextual ? (view.marker ? manifest.landmarks.find((item) => item.id === view.marker?.id)
      : manifest.landmarks.length === 1 ? manifest.landmarks[0] : undefined)
      : named.length === 1 ? named[0] : undefined;
    if (show || named.length) {
      return point ? apply(data, imaging.focus(view, { id: point.id, lps_mm: point.lps_mm }), "Showing " + point.label + ".")
        : result(data, "clarify", targetHint(label));
    }
    if (/^rotate\b/.test(text)) {
      const orbit = text.match(/^rotate (?:(left|right) (.+)|(.+) (left|right))$/);
      const degrees = orbit && quantity((orbit[2] ?? orbit[3]).replace(/(?: |(?<=[0-9]))degrees?$/, ""), 180);
      if (!orbit || !degrees) return result(data, "unsupported", angleHint);
      const direction = (orbit[1] ?? orbit[4]) === "left" ? -1 : 1;
      return apply(data, { ...view, camera: rotate(view.camera, degrees * direction) }, "3D view rotated.");
    }
    if (/^(?:go to (?:the )?)?(?:next|previous|back)\b/.test(text)) {
      const step = text.match(/^(?:go to (?:the )?)?(next|previous|back)(?: (.+))? slices?$/);
      const amount = step && quantity(step[2] ?? "one", 100);
      if (!step || !amount) return result(data, "unsupported", stepHint);
      const index = sliceIds.indexOf(view.sop_instance_uid) + (step[1] === "next" ? amount : -amount);
      return act(data, { type: "SET_SLICE", sop_instance_uid: sliceIds[Math.max(0, Math.min(index, sliceIds.length - 1))] });
    }
    const window = text.match(/^use (?:the )?(.+) window$/);
    if (window && !strayHyphen.test(window[1])) return act(data, { type: "SET_WINDOW", preset_id: window[1] });
    if (/^(?:open|restore)\b/.test(text)) {
      const number = referenceNumber(text);
      return number ? restore(data, data.references[number - 1]) : result(data, "unsupported", entryHint);
    }
    if (/^(?:save|add)\b/.test(text)) return result(data, "clarify", noteHint);
    if (/^(?:show|find|jump|select)\b/.test(text)) return result(data, "clarify", targetHint());
    if (/^use\b/.test(text)) return result(data, "clarify", "Choose a display preset from this case.");
    return result(data, "unsupported", help);
  }

  return {
    createSession: async () => bind(reset()),
    getSession: async () => bind(read()),
    sendCommand: (request, sessionId) => mutate(commandsPath, request, command, sessionId),
    sendAction: (request, sessionId) => mutate(actionsPath, request, (data, body) => act(data, body.action), sessionId),
    getReport: async (sessionId = boundId()) => ({ entries: read(sessionId).references.map(({ entry }) => entry) }),
  };
}
