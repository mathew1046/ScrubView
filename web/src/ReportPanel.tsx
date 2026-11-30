import { Icon } from "./Icon";
import { previewKey, type ReportPreview } from "./reportPreviews";
import type { CaseView, ReportEntry } from "./types";

export type ReportStatus = "closed" | "loading" | "ready" | "unavailable";

interface ReportProps {
  entries: ReportEntry[];
  view?: CaseView;
  previews: Record<string, ReportPreview>;
  restoredId?: string;
  status: ReportStatus;
  canPrepare: boolean;
  canRestore: boolean;
  onRetry(): void;
  onRestore(entry: ReportEntry): void;
  onPrepare(): void;
}

function SlicePreview({ preview }: { preview: ReportPreview }) {
  const { thumbnail, slice, total } = preview;
  if (thumbnail) {
    return <img className="reference-preview" src={thumbnail} alt={`Captured CT viewport at slice ${slice}`} />;
  }
  return (
    <div className="reference-strip">
      <span>Axial stack</span><span>{slice} / {total}</span>
      <div className="reference-track" aria-hidden="true">
        <i style={{ left: `${100 * (slice - 0.5) / total}%` }} />
      </div>
    </div>
  );
}

export function ReportPanel({ entries, view, previews, restoredId, status, canPrepare, canRestore, onRetry, onRestore, onPrepare }: ReportProps) {
  return (
    <section className="tools report-panel" aria-labelledby="report-title">
      <div className="report-heading">
        <h2 className="section-title" id="report-title"><Icon name="report" />Case report</h2>
        <span className="report-count">{status === "ready" ? `${entries.length} saved` : entries.length ? `${entries.length} last loaded` : "—"}</span>
      </div>
      {status === "closed" && <p>Open a demo session to see its report.</p>}
      {status === "loading" && <p aria-live="polite">Loading report…</p>}
      {status === "unavailable" && <div className="empty-report" aria-live="polite">
        <h3>Report unavailable</h3>
        <p>{entries.length ? "Showing the last loaded entries." : "The saved entries could not be loaded."}</p>
        <button type="button" onClick={onRetry}>Retry report</button>
      </div>}
      {entries.length ? (
        <ul className="reference-list">
          {entries.map((entry, index) => {
            const preview = view && previews[previewKey(entry.evidence_id, view)];
            const restored = restoredId === entry.evidence_id;
            return (
              <li key={entry.evidence_id} className="reference-card" data-restored={restored}>
                <div className="reference-card-header">
                  <span className="reference-number">Reference {String(index + 1).padStart(2, "0")}</span>
                  {restored && <span className="reference-restored"><Icon name="check" /> Restored</span>}
                </div>
                {preview && <SlicePreview preview={preview} />}
                <h3 className="reference-title">{preview?.target ?? "Saved view"}</h3>
                {entry.note && <p className="reference-note">{entry.note}</p>}
                {preview && (
                  <dl className="reference-facts">
                    <div><dt>Slice</dt><dd>{preview.slice} / {preview.total}</dd></div>
                    <div><dt>Azimuth</dt><dd>{preview.azimuth}°</dd></div>
                    <div><dt>Window</dt><dd>{preview.window}</dd></div>
                  </dl>
                )}
                <button type="button" className="restore-button" disabled={!canRestore}
                  aria-label={`Restore view for reference ${index + 1}`} onClick={() => onRestore(entry)}>
                  <Icon name="restore" />Restore view
                </button>
              </li>
            );
          })}
        </ul>
      ) : status === "ready" && (
        <div className="empty-report">
          <Icon name="bookmark" />
          <h3>No saved views yet</h3>
          <p>Save the current slice and 3D angle with a note so you can return to both.</p>
          <button type="button" disabled={!canPrepare} onClick={onPrepare}>Prepare save command <Icon name="arrow" /></button>
        </div>
      )}
    </section>
  );
}
