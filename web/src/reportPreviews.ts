import { useCallback, useEffect, useState } from "react";
import { apiMode } from "./api";
import { cameraAzimuth, type ImagingCase } from "./fixture";
import type { CaseView, Session } from "./types";

export interface ReportPreview {
  target: string;
  slice: number;
  total: number;
  azimuth: number;
  window: string;
  thumbnail?: string;
}

type Previews = Record<string, ReportPreview>;
interface Cache { caseId: string; sessionId: string; previews: Previews }

function storageKey(caseId: string) {
  const legacy = `scrubview:${apiMode}:report-previews:v1`;
  return caseId === "demo-001" ? legacy : `${legacy}:${caseId}`;
}

// Evidence IDs identify immutable entries within the owning session.
export function previewKey(evidenceId: string, view: CaseView) {
  return JSON.stringify([view.case_id, view.asset_revision, evidenceId]);
}

export function ctThumbnail(frame: HTMLDivElement | null): string | undefined {
  const source = frame?.querySelector<HTMLCanvasElement>("canvas.cornerstone-canvas") ?? frame?.querySelector("canvas");
  if (!source?.width || !source.height || !source.getClientRects().length) return;
  const image = document.createElement("canvas");
  const scale = Math.min(144 / source.width, 112 / source.height, 1);
  image.width = Math.max(1, Math.round(source.width * scale));
  image.height = Math.max(1, Math.round(source.height * scale));
  const ctx = image.getContext("2d");
  if (!ctx) return;
  try {
    ctx.drawImage(source, 0, 0, image.width, image.height);
    const { data } = ctx.getImageData(0, 0, image.width, image.height);
    let minimum = 255;
    let maximum = 0;
    let visible = 0;
    for (let i = 0; i < data.length; i += 4) {
      const value = (data[i] + data[i + 1] + data[i + 2]) / 3 * (data[i + 3] / 255);
      minimum = Math.min(minimum, value);
      maximum = Math.max(maximum, value);
      if (value > 8) visible++;
    }
    if (maximum - minimum < 8 || visible < image.width * image.height * 0.015) return;
    return image.toDataURL("image/png");
  } catch {
    // A browser that restricts canvas readback can still show the slice position.
    return undefined;
  }
}

function readCache(sessionId: string, caseId: string): Cache {
  try {
    const cache = JSON.parse(sessionStorage.getItem(storageKey(caseId)) ?? "null");
    if (cache?.sessionId === sessionId && (cache.caseId === caseId || (caseId === "demo-001" && !cache.caseId)) &&
        cache.previews && typeof cache.previews === "object" && !Array.isArray(cache.previews)) {
      return { caseId, sessionId, previews: cache.previews };
    }
  } catch {
    // The report is still usable without cached previews.
  }
  return { caseId, sessionId, previews: {} };
}

export function useReportPreviews(sessionId?: string) {
  const [cache, setCache] = useState<Cache>();
  useEffect(() => {
    if (!cache) return; // Wait for the server to identify the active case and session.
    try {
      sessionStorage.setItem(storageKey(cache.caseId), JSON.stringify(cache));
    } catch {
      // Report entries and their restorable views are owned by the API.
    }
  }, [cache]);

  const selectSession = useCallback((id: string, caseId: string) => {
    setCache((previous) => previous?.sessionId === id && previous.caseId === caseId ? previous : readCache(id, caseId));
  }, []);
  const clearPreviews = useCallback(() => setCache(undefined), []);
  const remember = useCallback((evidenceId: string, session: Session, imaging: ImagingCase, thumbnail?: string) => {
    const { view } = session;
    const key = previewKey(evidenceId, view);
    const slice = imaging.sliceIds.indexOf(view.sop_instance_uid) + 1;
    if (!slice) return;
    const target = imaging.manifest.landmarks.find((landmark) => landmark.id === view.marker?.id);
    const facts = {
      target: target?.label ?? (view.marker ? "Selected point" : "Saved view"),
      slice, total: imaging.slices.length,
      azimuth: cameraAzimuth(view.camera),
      window: imaging.windowPreset(view.ct_voi)?.label ?? `${view.ct_voi.lower} to ${view.ct_voi.upper} HU`,
    };
    setCache((cache) => {
      if (cache?.sessionId !== session.session_id || cache.caseId !== view.case_id) return cache;
      const previous = cache.previews;
      const next = new Map(Object.entries(previous));
      next.delete(key);
      next.set(key, { ...facts, thumbnail: previous[key]?.thumbnail ?? thumbnail });
      return { ...cache, previews: Object.fromEntries([...next].slice(-32)) };
    });
  }, []);

  return { previews: cache && cache.sessionId === sessionId ? cache.previews : {}, remember, selectSession, clearPreviews };
}
