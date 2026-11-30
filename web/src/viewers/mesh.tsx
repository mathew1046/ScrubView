import { Icon } from "../Icon";
import { cameraAzimuth } from "../fixture";
import { useViewer, type PanelProps } from "./useViewer";
import type { createScene } from "./meshScene";

const openScene: typeof createScene = async (...args) => (await import("./meshScene")).createScene(...args);

export function MeshPanel(props: PanelProps & { onTarget(label: string): void }) {
  const { element, marker } = useViewer(props, openScene);
  const { view } = props.session;
  const yaw = cameraAzimuth(view.camera);
  return (
    <section className="viewer" aria-labelledby="mesh-title">
      <div className="viewer-top">
        <h2 id="mesh-title"><Icon name="cube" />3D model</h2>
        <span className="viewport-state">Surface model</span>
      </div>
      <div className="viewport mesh-viewport">
        <div ref={element} className="render-surface" aria-label="Interactive 3D phantom" />
        <span ref={marker} hidden className="reticle mesh-marker" aria-label="3D selection" />
      </div>
      <div className="viewer-bottom">
        <span>Drag to orbit · Click to select</span>
        <span className="monospace" aria-label="Camera azimuth">{yaw}°</span>
      </div>
      <div className="viewer-bottom viewer-controls">
        <span>Targets</span>
        <div className="slice-actions">
          {props.imaging.manifest.landmarks.map(({ id, label }) => (
            <button type="button" key={id} disabled={!props.interactive} aria-pressed={view.marker?.id === id}
              onClick={() => props.onTarget(label)}><span aria-hidden="true" className="target-dot" data-target={id} />{label}</button>
          ))}
        </div>
      </div>
    </section>
  );
}
