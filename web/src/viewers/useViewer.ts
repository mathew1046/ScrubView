import { useEffect, useLayoutEffect, useRef } from "react";
import type { ImagingCase } from "../fixture";
import type { Camera, CaseView, Session, ViewAction } from "../types";

export interface PanelProps {
  imaging: ImagingCase;
  session: Session;
  interactive: boolean;
  fitOpeningView?: boolean;
  onAction(action: ViewAction): void;
  onGesture(active: boolean): void;
  onReady(session: Session, openingCamera?: Camera): void;
  onError(session: Session, message: string): void;
}

export interface Bindings {
  interactive(): boolean;
  act(action: ViewAction): void;
  gesture(active: boolean): void;
  fail(message: string): void;
}

export interface Viewer {
  display(view: CaseView, signal: AbortSignal): Promise<void> | void;
  fitOpeningCamera?(): Camera | undefined;
  dispose(): void;
}

type CreateViewer = (element: HTMLDivElement, marker: HTMLSpanElement, imaging: ImagingCase,
  bindings: Bindings, signal: AbortSignal) => Promise<Viewer>;

export function placeMarker(marker: HTMLElement, xy?: number[]) {
  marker.hidden = !xy;
  if (xy) {
    marker.style.left = xy[0] + "px";
    marker.style.top = xy[1] + "px";
  }
}

export function useViewer(props: PanelProps, create: CreateViewer) {
  const element = useRef<HTMLDivElement>(null);
  const marker = useRef<HTMLSpanElement>(null);
  const latest = useRef(props);
  const instance = useRef<Promise<Viewer> | null>(null);
  const chain = useRef(Promise.resolve());
  useLayoutEffect(() => { latest.current = props; });

  useEffect(() => {
    const lifetime = new AbortController();
    const bindings: Bindings = {
      interactive: () => latest.current.interactive && !lifetime.signal.aborted,
      act: (action) => latest.current.onAction(action),
      gesture: (active) => latest.current.onGesture(active),
      fail: (message) => latest.current.onError(latest.current.session, message),
    };
    const opening = create(element.current!, marker.current!, props.imaging, bindings, lifetime.signal);
    instance.current = opening;
    return () => {
      lifetime.abort();
      void opening.then((viewer) => viewer.dispose(), () => {});
      instance.current = null;
    };
  }, [create, props.imaging]);

  const session = props.session;
  useEffect(() => {
    const application = new AbortController();
    const opening = instance.current!;
    const timeout = window.setTimeout(() => {
      application.abort();
      latest.current.onError(session, "The imaging assets took too long to render.");
    }, 30000);
    // A superseded image load may still update the library's viewport. Finish it
    // before starting the replacement, and discard its acknowledgement.
    chain.current = chain.current.then(async () => {
      const viewer = await opening;
      application.signal.throwIfAborted();
      await viewer.display(session.view, application.signal);
      application.signal.throwIfAborted();
      const openingCamera = latest.current.fitOpeningView ? viewer.fitOpeningCamera?.() : undefined;
      latest.current.onReady(session, openingCamera);
    }).catch((error: unknown) => {
      if (!application.signal.aborted) {
        latest.current.onError(session, error instanceof Error ? error.message : "The viewer could not render.");
      }
    }).finally(() => clearTimeout(timeout));
    return () => {
      clearTimeout(timeout);
      application.abort();
    };
  }, [session, create, props.imaging]);

  return { element, marker };
}
