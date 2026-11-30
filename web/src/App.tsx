import { useEffect, useRef, useState } from "react";
import type { CSSProperties, FormEvent, KeyboardEvent } from "react";
import { createApi, apiMode, RequestRejectedError, sessionChanged, SessionMissingError } from "./api";
import { loadCase, type ImagingCase } from "./fixture";
import { Icon } from "./Icon";
import { randomId } from "./randomId";
import { ReportPanel, type ReportStatus } from "./ReportPanel";
import { ctThumbnail, useReportPreviews } from "./reportPreviews";
import type {
  ActionRequest,
  Camera,
  CommandRequest,
  MutationResult,
  ReportEntry,
  ScrubViewApi,
  Session,
  ViewAction,
} from "./types";
import { CtPanel } from "./viewers/ct";
import { MeshPanel } from "./viewers/mesh";
import { surfaceAppearance } from "./viewers/presentation";

const viewExamples = ["Rotate right 30 degrees", "Add this view to the report"];
const notePrompt = "Add this view to the report with the note ";
type Pane = "ct" | "mesh";
type Notice = { text: string; kind: "idle" | "success" | "clarify" | "error" };
type Resources = { imaging: ImagingCase; api: ScrubViewApi };
type Operation = { transcript: string } | { action: ViewAction };
type Submission = { source: Session; request: CommandRequest | ActionRequest; draft?: string; restartViewers: boolean };
type OpenMode = "resume" | "new" | "replacement";

function messageFrom(error: unknown) {
  return error instanceof Error ? error.message : "The workspace could not load.";
}

function matchesAssets(session: Session, imaging: ImagingCase) {
  return session.view.asset_revision === imaging.manifest.asset_revision && session.view.case_id === imaging.manifest.case_id;
}

function readManifest() {
  let timeout: number;
  return Promise.race([loadCase(), new Promise<never>((_, reject) => {
    timeout = window.setTimeout(() => reject(new Error("The imaging manifest took too long to load.")), 15000);
  })]).finally(() => clearTimeout(timeout));
}

export function App() {
  const [session, setSession] = useState<Session>();
  const [entries, setEntries] = useState<ReportEntry[]>([]);
  const [reportStatus, setReportStatus] = useState<ReportStatus>("closed");
  const reportRead = useRef(0);
  const { previews, remember, selectSession, clearPreviews } = useReportPreviews(session?.session_id);
  const [restoredId, setRestoredId] = useState<string>();
  const ctFrame = useRef<HTMLDivElement>(null);
  const commandField = useRef<HTMLTextAreaElement>(null);
  const resources = useRef<Resources | null>(null);
  const current = useRef<Session | undefined>(undefined);
  // Keep only the public revision floor while a replaced session's data is cleared.
  const floor = useRef<Pick<Session, "session_id" | "revision"> | undefined>(undefined);
  const generation = useRef(0);
  const panels = useRef({ ct: false, mesh: false });
  const lastPainted = useRef<Session | undefined>(undefined);
  const openingCamera = useRef<Camera | undefined>(undefined);
  const [fitOpening, setFitOpening] = useState(false);
  const locked = useRef(false);
  const gesture = useRef<Pane | null>(null);
  const [gestureOwner, setGestureOwner] = useState<Pane | null>(null);
  const [rendered, setRendered] = useState<Session>();
  const [panelError, setPanelError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [command, setCommand] = useState("");
  const [busy, setBusy] = useState(true);
  const [uncertain, setUncertain] = useState<Submission>();
  const pending = useRef<Submission | undefined>(undefined);
  const [needsSync, setNeedsSync] = useState(false);
  const [notice, setNotice] = useState<Notice>({ text: "Opening the demo case.", kind: "idle" });

  function belowFloor(next: Session) {
    return floor.current?.session_id === next.session_id && floor.current.revision > next.revision;
  }

  function commit(next: Session, restored?: string, opening = false) {
    if (belowFloor(next)) return;
    floor.current = { session_id: next.session_id, revision: next.revision };
    current.current = next;
    panels.current = { ct: false, mesh: false };
    openingCamera.current = undefined;
    setFitOpening(opening);
    gesture.current = null;
    setGestureOwner(null);
    setPanelError("");
    setRendered(undefined);
    setRestoredId(restored);
    setSession(next);
  }

  function acknowledge(pane: Pane, token: Session, camera?: Camera) {
    if (current.current !== token) return;
    if (pane === "mesh") openingCamera.current = camera;
    panels.current[pane] = true;
    if (panels.current.ct && panels.current.mesh) {
      lastPainted.current = token;
      setRendered(token);
    }
  }

  function viewerFailed(pane: Pane, token: Session, message: string) {
    if (current.current !== token) return;
    panels.current[pane] = false;
    setRendered(undefined);
    setPanelError((pane === "ct" ? "CT" : "3D") + " viewer: " + message);
  }

  function setPending(submission?: Submission) {
    pending.current = submission;
    setUncertain(submission);
  }

  function clearWorkspace() {
    resources.current = null;
    current.current = undefined;
    panels.current = { ct: false, mesh: false };
    lastPainted.current = undefined;
    openingCamera.current = undefined;
    gesture.current = null;
    setGestureOwner(null);
    setSession(undefined);
    setRendered(undefined);
    setFitOpening(false);
    setRestoredId(undefined);
    setPanelError("");
    setNeedsSync(false);
    setPending();
    setCommand("");
    setEntries([]);
    setReportStatus("closed");
    clearPreviews();
  }

  function changed(recover: boolean) {
    if (recover) {
      void load("replacement");
    } else {
      // Even a replacement can disappear during recovery. Leave an explicit retry
      // instead of looping on a broken session/report endpoint.
      generation.current++;
      clearWorkspace();
      locked.current = false;
      setBusy(false);
      setNotice({ text: "The demo session changed again. Retry to open the current demo.", kind: "error" });
    }
  }

  async function refreshReport(api: ScrubViewApi, id: string, recover = true) {
    const scope = generation.current;
    const ticket = ++reportRead.current;
    const active = () => scope === generation.current && ticket === reportRead.current && current.current?.session_id === id;
    setReportStatus("loading");
    try {
      const report = await api.getReport(id);
      if (active()) {
        setEntries(report.entries);
        setReportStatus("ready");
      }
    } catch (error) {
      if (!active()) return;
      if (sessionChanged(error)) changed(recover);
      else setReportStatus("unavailable");
    }
  }

  async function load(mode: OpenMode = "resume") {
    if (locked.current && mode !== "replacement") return;
    const scope = ++generation.current;
    locked.current = true;
    setBusy(true);
    if (mode !== "resume") clearWorkspace();
    setNotice({ text: mode === "replacement" ? "Opening the current demo session…" : "Opening the demo case.", kind: "idle" });
    try {
      // Always revalidate the manifest on open/retry, including after a version mismatch.
      const imaging = await readManifest();
      if (scope !== generation.current) return;
      const api = createApi(imaging);
      const next = mode === "new" ? await api.createSession() : await api.getSession().catch((error: unknown) => {
        if (error instanceof SessionMissingError && scope === generation.current) {
          clearWorkspace();
          return api.createSession();
        }
        throw error;
      });
      if (scope !== generation.current) return;
      if (current.current && current.current.session_id !== next.session_id) clearWorkspace();
      if (belowFloor(next)) throw new Error("The API returned an older revision of this demo. Retry to refresh it.");
      resources.current = { imaging, api };
      selectSession(next.session_id, next.view.case_id);
      commit(next, undefined, next.revision === 0);
      setNeedsSync(false);
      setNotice({ text: mode === "replacement" ? "Demo session changed. Review the current view before submitting a command." : "Ready for a command.", kind: "idle" });
      void refreshReport(api, next.session_id, mode !== "replacement");
    } catch (error) {
      if (scope !== generation.current) return;
      if (sessionChanged(error)) changed(mode !== "replacement");
      else {
        setNeedsSync(Boolean(current.current));
        setReportStatus((status) => status === "loading" ? "unavailable" : status);
        setNotice({ text: messageFrom(error), kind: "error" });
      }
    } finally {
      if (scope === generation.current) {
        locked.current = false;
        setBusy(false);
      }
    }
  }

  useEffect(() => {
    void load();
    return () => { generation.current++; locked.current = false; };
  }, []);

  const imaging = resources.current?.imaging;
  const sameAssets = session && imaging && matchesAssets(session, imaging);
  const mismatchKey = session && imaging && !sameAssets
    ? JSON.stringify([session.session_id, session.view.case_id, session.view.asset_revision]) : undefined;
  const rechecked = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (!mismatchKey) { rechecked.current = undefined; return; }
    if (!busy && !uncertain && !needsSync && rechecked.current !== mismatchKey) {
      rechecked.current = mismatchKey;
      void load(); // The manifest may have changed while this tab was open. Try once per mismatch.
    }
  }, [mismatchKey, busy, uncertain, needsSync]);
  const settled = Boolean(sameAssets && session === rendered && !fitOpening && !busy && !panelError && !uncertain && !needsSync);
  const ready = settled && gestureOwner === null;
  const canRecoverView = Boolean(sameAssets && panelError && !busy && !uncertain && !needsSync && !gestureOwner);

  useEffect(() => {
    if (restoredId && rendered && rendered === session && rendered === current.current && imaging) {
      remember(restoredId, rendered, imaging, ctThumbnail(ctFrame.current));
    }
  }, [restoredId, rendered, session, imaging, remember]);

  async function execute(submission: Submission, replay = false) {
    const { source, request, draft } = submission;
    if (!resources.current || locked.current || current.current?.session_id !== source.session_id) return;
    const { api, imaging } = resources.current;
    const scope = generation.current;
    locked.current = true;
    setBusy(true);
    try {
      let response: MutationResult;
      try {
        response = "transcript" in request ? await api.sendCommand(request, source.session_id) : await api.sendAction(request, source.session_id);
      } catch (error) {
        if (scope !== generation.current) return;
        if (sessionChanged(error)) { changed(true); return; }
        // A 4xx rejection is definite. A timeout, 5xx, or unreadable receipt may
        // follow a commit. Keep this exact request and prevent any intervening writes.
        const unknown = !(error instanceof RequestRejectedError);
        setPending(unknown ? submission : undefined);
        commit({ ...current.current! }); // Undo any unconfirmed local camera gesture.
        setNotice({ text: unknown ? "Command outcome unknown. Retry the original command to confirm it." : messageFrom(error), kind: "error" });
        return;
      }
      if (scope !== generation.current) return;
      if (response.session_id !== source.session_id) { changed(true); return; }

      // The mutation is settled. A subsequent read failure must never resubmit it.
      setPending();
      const applied = response.status === "applied";
      if (applied && draft !== undefined) setCommand((value) => value === draft ? "" : value);
      const next = { session_id: response.session_id, revision: response.revision, view: response.view };
      const restored = applied ? response.restored_evidence_id ?? ("action" in request && request.action.type === "OPEN_REFERENCE" ? request.action.evidence_id : undefined) : undefined;
      if (applied && response.evidence_id) {
        const painted = lastPainted.current;
        const thumbnail = panels.current.ct && panels.current.mesh && source.session_id === painted?.session_id &&
          source.revision === painted.revision ? ctThumbnail(ctFrame.current) : undefined;
        remember(response.evidence_id, source, imaging, thumbnail);
      }
      const revisionFloor = current.current!.revision;
      const older = next.revision < revisionFloor;
      const kind = applied ? "success" : response.status === "clarify" ? "clarify" : "error";
      if (response.evidence_id || response.status === "conflict" || (restored && !entries.some((entry) => entry.evidence_id === restored))) {
        void refreshReport(api, source.session_id);
      }
      if (replay || older) {
        // A replay returns the original receipt, even if another tab has since
        // navigated. Never paint a historical receipt while checking the live view.
        const minimum = Math.max(revisionFloor, next.revision);
        floor.current = { session_id: source.session_id, revision: minimum };
        setNotice({ text: "Confirming the current view…", kind: "idle" });
        try {
          const latest = await api.getSession();
          if (scope !== generation.current) return;
          if (latest.session_id !== source.session_id) { changed(true); return; }
          if (latest.revision < minimum) throw new Error("The API returned an older revision.");
          // The original result may describe a different reference than the current view.
          const isReceiptView = latest.revision === next.revision;
          commit(latest, isReceiptView ? restored : undefined);
          setNotice({ text: isReceiptView ? response.message : `${response.message} Showing the latest view.`, kind });
        } catch (error) {
          if (scope !== generation.current) return;
          if (sessionChanged(error)) { changed(true); return; }
          setNeedsSync(true);
          setNotice({ text: `${response.message} Could not refresh the current view.`, kind: "error" });
          return;
        }
      } else {
        commit(next, restored);
        setNotice({ text: response.message, kind });
      }
      // A CT request that timed out may still occupy its old render queue. An
      // absolute recovery reference gets a fresh viewer instead of waiting behind it.
      if (applied && submission.restartViewers) setAttempt((value) => value + 1);
    } finally {
      if (scope === generation.current) {
        locked.current = false;
        setBusy(false);
      }
    }
  }

  function mutate(operation: Operation, draft?: string) {
    const source = current.current;
    if (!source || !resources.current || !matchesAssets(source, resources.current.imaging) || locked.current ||
        pending.current || needsSync || gesture.current) return;
    const painted = panels.current.ct && panels.current.mesh && lastPainted.current === source;
    const recovery = "action" in operation && operation.action.type === "OPEN_REFERENCE" && canRecoverView;
    if (!painted && !recovery) return;
    const request = { ...operation, command_id: randomId(), expected_revision: source.revision,
      rendered_revision: painted ? source.revision : lastPainted.current?.revision ?? 0 };
    void execute({ source, request, draft, restartViewers: recovery });
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const transcript = command;
    if (pending.current) {
      if (pending.current.draft === transcript) void execute(pending.current, true);
      return;
    }
    if (!transcript.trim() || transcript.trim() === notePrompt.trim() || !ready) return;
    mutate({ transcript }, transcript);
  }

  function submitOnEnter(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.currentTarget.form?.requestSubmit();
  }

  function act(action: ViewAction) {
    mutate({ action });
  }

  // Both panes have drawn the untouched starting revision. If its framing needs
  // adjustment, commit the fitted camera through the same API as a manual orbit.
  useEffect(() => {
    if (!fitOpening || busy || panelError || !session || rendered !== session) return;
    setFitOpening(false);
    const camera = openingCamera.current;
    if (camera) act({ type: "SET_CAMERA", camera });
  }, [fitOpening, busy, panelError, session, rendered]);

  function sendText(transcript: string) {
    mutate({ transcript });
  }

  function prepare(text: string) {
    setCommand(text);
    commandField.current?.focus();
    if (text === notePrompt) setNotice({ text: "Dictate your note, then press Enter to save the view.", kind: "idle" });
  }

  function restore(entry: ReportEntry) {
    act({ type: "OPEN_REFERENCE", evidence_id: entry.evidence_id });
  }

  function paneProps(pane: Pane) {
    return {
      imaging: imaging!, session: session!,
      fitOpeningView: pane === "mesh" && fitOpening,
      interactive: settled && (gestureOwner === null || gestureOwner === pane),
      onAction: act,
      onGesture: (active: boolean) => {
        if (gesture.current && gesture.current !== pane) return;
        gesture.current = active ? pane : null;
        setGestureOwner(gesture.current);
      },
      onReady: (token: Session, camera?: Camera) => acknowledge(pane, token, camera),
      onError: (token: Session, message: string) => viewerFailed(pane, token, message),
    };
  }

  const manifest = imaging?.manifest;
  const phantom = manifest?.case_id === "demo-001";
  const primary = manifest?.landmarks[0]?.label;
  const targetExample = primary && (phantom ? `Show target ${primary}` : `Show the ${primary.toLowerCase()}`);
  const examples = targetExample ? [targetExample, ...viewExamples] : viewExamples;
  const marker = session?.view.marker;
  const targetName = manifest?.landmarks.find((landmark) => landmark.id === marker?.id)?.label;
  const targetStyle = manifest && marker && targetName
    ? { "--target-color": surfaceAppearance(manifest, marker.id).color } as CSSProperties : undefined;
  const mismatch = mismatchKey ? `Asset revision mismatch. ${needsSync ? notice.text : "The session and the local imaging files belong to different case versions."}` : "";
  const rendering = session && rendered !== session;
  const statusText = mismatch || panelError || (rendering && !uncertain && !needsSync
    ? (restoredId ? "Restoring saved view…" : "Rendering the linked view…")
    : gestureOwner ? "Adjusting view…" : notice.text);
  const statusKind = mismatch || panelError ? "error" : (rendering && !uncertain && !needsSync) || gestureOwner ? "idle" : notice.kind;

  return (
    <div className="app">
      <header className="app-header">
        <div className="header-content">
          <div className="brand"><span className="brand-icon"><Icon name="scan" /></span>ScrubView</div>
          <div className="header-actions">
            <span className="mode"><span aria-hidden="true" />{apiMode === "mock" ? "Mock API" : "Live API"}</span>
            <button type="button" disabled={busy || gestureOwner !== null} onClick={() => void load("new")}>New demo</button>
          </div>
        </div>
      </header>
      <main className="workspace">
        <div className="workspace-heading">
          <div>
            <p className="eyebrow">{manifest ? (phantom ? "Synthetic case" : "Clinical case") : "Imaging case"}</p>
            <h1>{manifest?.title ?? (!phantom && primary ? primary : "Imaging workspace")}</h1>
          </div>
          {session && (
            <dl className="case-context">
              <div><dt>Case</dt><dd>{session.view.case_id}</dd></div>
              <div><dt>{rendering ? "Pending target" : "Target"}</dt><dd className="context-target" data-target={marker?.id} style={targetStyle}>{targetName ?? (marker ? "Selected point" : "—")}</dd></div>
              {marker && <div><dt>LPS (mm)</dt><dd>{marker.lps_mm.map((n) => n.toFixed(1)).join(", ")}</dd></div>}
              <div><dt>Revision</dt><dd>{session.revision}</dd></div>
            </dl>
          )}
          <a className="jump-command" href="#command-input">Go to voice command <Icon name="arrow" /></a>
        </div>
        {sameAssets && imaging && session ? (
          <div className="viewer-grid" key={attempt} aria-busy={!settled}>
            <CtPanel {...paneProps("ct")} frameRef={ctFrame} />
            <MeshPanel {...paneProps("mesh")} onTarget={(label) => sendText("Show target " + label)} />
          </div>
        ) : (
          <section className="loading-view" aria-label="Imaging status">
            <p>{mismatch || notice.text}</p>
            {!busy && <button type="button" onClick={() => void load()}>Retry</button>}
          </section>
        )}
        <div className="tool-grid">
          <section className="tools command-panel" aria-labelledby="command-title">
            <div className="command-deck-heading">
              <h2 className="section-title" id="command-title"><Icon name="voice" />Voice command</h2>
              <span className="command-key"><Icon name="enter" /> Enter to run</span>
            </div>
            <p className="tool-description" id="command-help">Dictate into this field with Wispr Flow, or type a command.</p>
            <form className="command-form" onSubmit={submit}>
              <textarea
                ref={commandField}
                id="command-input"
                aria-label="Command text"
                aria-describedby="command-help"
                rows={2}
                placeholder={targetExample ?? "Type a command"}
                value={command}
                disabled={!session}
                readOnly={Boolean(uncertain)}
                onChange={(event) => setCommand(event.target.value)}
                onKeyDown={submitOnEnter}
              />
              <button type="submit" className="primary" disabled={!command.trim() || command.trim() === notePrompt.trim() || !ready}>
                {busy ? "Working…" : "Run command"} <Icon name="arrow" />
              </button>
            </form>
            <div className="examples" aria-label="Example commands">
              {examples.map((example) => (
                <button type="button" key={example} disabled={!ready} onClick={() => prepare(example)}>{example}</button>
              ))}
            </div>
            <p className={statusKind === "error" ? "notice notice-error" : "notice"} data-kind={statusKind} role="status" aria-atomic="true">
              {statusText}
            </p>
            {uncertain && <button type="button" disabled={busy} onClick={() => void execute(uncertain, true)}>Retry command</button>}
            {needsSync && sameAssets && <button type="button" disabled={busy} onClick={() => void load()}>Retry current view</button>}
            {panelError && !needsSync && !uncertain && <button type="button" disabled={busy} onClick={() => {
              commit({ ...session! }, restoredId, fitOpening);
              setAttempt((value) => value + 1);
            }}>Retry viewers</button>}
          </section>
          <ReportPanel entries={entries} view={session?.view} previews={previews} status={reportStatus}
            canPrepare={ready} canRestore={ready || canRecoverView} restoredId={ready ? restoredId : undefined}
            onRetry={() => { if (session && resources.current) void refreshReport(resources.current.api, session.session_id); }}
            onRestore={restore} onPrepare={() => prepare(notePrompt)} />
        </div>
        {manifest?.source && (
          <footer className="tool-description">
            <details style={{ overflowWrap: "anywhere" }}>
              <summary>Image source: {manifest.source.collection} · {manifest.source.case_id} · {manifest.source.license}</summary>
              <p style={{ whiteSpace: "pre-line" }}>{manifest.source.attribution}</p>
              <p>{manifest.source.url}</p>
              <p>When sharing these images, retain the dataset credit and DOI. TCIA data-use policy: https://www.cancerimagingarchive.net/data-usage-policies-and-restrictions/</p>
            </details>
          </footer>
        )}
      </main>
    </div>
  );
}
