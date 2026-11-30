import { useState, type Ref } from "react";
import { Icon } from "../Icon";
import type { Session } from "../types";
import { useViewer, type PanelProps } from "./useViewer";
import type { createStack } from "./ctStack";

const openStack: typeof createStack = async (...args) => (await import("./ctStack")).createStack(...args);

export function CtPanel(props: PanelProps & { frameRef: Ref<HTMLDivElement> }) {
  const [painted, setPainted] = useState<Session>();
  const { element, marker } = useViewer({ ...props, onReady(session) {
    setPainted(session);
    props.onReady(session);
  } }, openStack);
  const { imaging, onAction } = props;
  const view = painted === props.session ? painted.view : undefined;
  const interactive = props.interactive && !!view;
  const index = view ? imaging.sliceIds.indexOf(view.sop_instance_uid) : -1;
  const preset = view && imaging.windowPreset(view.ct_voi);
  function step(delta: number) {
    onAction({ type: "SET_SLICE", sop_instance_uid: imaging.sliceIds[index + delta] });
  }
  return (
    <section className="viewer" aria-labelledby="ct-title">
      <div className="viewer-top">
        <h2 id="ct-title"><Icon name="stack" />CT slices</h2>
        <span className="viewport-state">Axial · DICOM</span>
      </div>
      <div className="viewport ct-viewport" ref={props.frameRef}>
        <div ref={element} className="render-surface" aria-label="Axial CT image" />
        <span className="orientation left" aria-hidden="true">R</span>
        <span className="orientation right" aria-hidden="true">L</span>
        <span className="orientation top" aria-hidden="true">A</span>
        <span className="orientation bottom" aria-hidden="true">P</span>
        <span ref={marker} hidden className="reticle ct-marker" aria-label="CT selection" />
      </div>
      <div className="viewer-bottom">
        <span>Slice {view ? index + 1 : "—"} / {imaging.slices.length}</span>
        <div className="slice-actions">
          <button type="button" disabled={!interactive || index < 1} onClick={() => step(-1)}>Previous</button>
          <button type="button" disabled={!interactive || index + 1 >= imaging.slices.length} onClick={() => step(1)}>Next</button>
        </div>
      </div>
      <div className="viewer-bottom viewer-controls">
        <label>Window
          <select aria-label="CT window" value={preset?.id ?? ""} disabled={!interactive}
            onChange={(event) => onAction({ type: "SET_WINDOW", preset_id: event.target.value })}>
            {!preset && <option value="">{view ? "Custom" : "—"}</option>}
            {imaging.manifest.window_presets.map((preset) => <option key={preset.id} value={preset.id}>{preset.label}</option>)}
          </select>
        </label>
        <span>{view ? `${view.ct_voi.lower} to ${view.ct_voi.upper} HU` : "Window not confirmed"}</span>
      </div>
    </section>
  );
}
