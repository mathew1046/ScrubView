import { Icon } from "../Icon";
import { cameraAzimuth } from "../fixture";
import { surfaceAppearance } from "./presentation";
import { useViewer, type PanelProps } from "./useViewer";
import type { createScene } from "./meshScene";

const openScene: typeof createScene = async (...args) => (await import("./meshScene")).createScene(...args);

export function MeshPanel(props: PanelProps & { onTarget(label: string): void }) {
  const { element, marker } = useViewer(props, openScene);
  const { view } = props.session;
  const { manifest } = props.imaging;
  const selection = manifest.landmarks.find((item) => item.id === view.marker?.id)?.label;
  const yaw = cameraAzimuth(view.camera);
  return (
    <section className="viewer" aria-labelledby="mesh-title">
      <div className="viewer-top">
        <h2 id="mesh-title"><Icon name="cube" />3D model</h2>
        <span className="viewport-state">Surface model</span>
      </div>
      <div className="viewport mesh-viewport">
        <div ref={element} className="render-surface" role="group"
          aria-label={manifest.title ? `Interactive 3D model: ${manifest.title}` : "Interactive 3D model"} />
        <span ref={marker} hidden className="reticle mesh-marker" role="img"
          aria-label={selection ? `3D selection: ${selection}` : "3D selection"} />
      </div>
      <div className="viewer-bottom">
        <span>Drag to orbit · Click to select</span>
        <span className="monospace" aria-label="Camera azimuth">{yaw}°</span>
      </div>
      <div className="viewer-bottom viewer-controls">
        <span>Targets</span>
        <div className="slice-actions">
          {manifest.landmarks.map(({ id, label }) => (
            <button type="button" key={id} className={`landmark ${id}`} data-testid={`landmark.${id}`}
              disabled={!props.interactive} aria-pressed={view.marker?.id === id} onClick={() => props.onTarget(label)}>
              <span aria-hidden="true" className="target-dot dot" data-target={id}
                style={{ backgroundColor: surfaceAppearance(manifest, id).color }} />{label}
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}
