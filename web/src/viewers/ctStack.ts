import { Enums, RenderingEngine, cache, eventTarget, init, type Types } from "@cornerstonejs/core";
import { init as initDicomLoader } from "@cornerstonejs/dicom-image-loader";
import { metaData } from "@cornerstonejs/metadata";
import type { ImagingCase } from "../fixture";
import { randomId } from "../randomId";
import type { CaseView, Point3 } from "../types";
import { placeMarker, type Bindings, type Viewer } from "./useViewer";

let initialized: Promise<void> | undefined;
function initialize() {
  initialized ??= Promise.resolve().then(async () => {
    await init();
    initDicomLoader({
      maxWebWorkers: 1,
      // Let the actual download settle before useViewer's 30-second render watchdog.
      beforeSend(xhr) { xhr.timeout = 15_000; },
    });
  }).catch((error) => { initialized = undefined; throw error; });
  return initialized;
}

export async function createStack(element: HTMLDivElement, marker: HTMLSpanElement, imaging: ImagingCase,
  bindings: Bindings, lifetime: AbortSignal): Promise<Viewer> {
  await initialize();
  lifetime.throwIfAborted();
  const id = "axial";
  const engine = new RenderingEngine("ct-" + randomId());
  engine.enableElement({ viewportId: id, element, type: Enums.ViewportType.STACK });
  const viewport = engine.getViewport(id) as Types.IStackViewport;
  const imageIds = imaging.slices.map((slice) => "wadouri:" + imaging.assetUrl(slice.url));
  let hasStack = false;
  let displayed: CaseView | null = null;
  let loadError: string | undefined;
  let requestedImage: string | undefined;
  function failed(event: Event) {
    const { imageId, error } = (event as CustomEvent).detail;
    if (imageId === requestedImage) {
      loadError = error?.error?.message ?? error?.message ?? "The DICOM slice could not be downloaded or decoded.";
    }
  }
  eventTarget.addEventListener(Enums.Events.IMAGE_LOAD_ERROR, failed);
  let wheelIndex: number | null = null;
  let wheelTimer: number | undefined;

  let pixelRatio = 0;
  let resolution: MediaQueryList | undefined;
  function resizeViewport() {
    // A monitor change can leave the CSS content box unchanged. Watch each new DPR.
    if (pixelRatio !== window.devicePixelRatio) {
      pixelRatio = window.devicePixelRatio;
      resolution?.removeEventListener("change", resizeViewport);
      resolution = window.matchMedia(`(resolution: ${pixelRatio}dppx)`);
      resolution.addEventListener("change", resizeViewport);
    }
    if (element.clientWidth && element.clientHeight) engine.resize(true, false);
  }
  const resize = new ResizeObserver(resizeViewport);
  resize.observe(element);
  window.addEventListener("resize", resizeViewport, { signal: lifetime });
  resizeViewport();

  function isCurrentPaint(event: Event) {
    const detail = (event as CustomEvent<Types.EventTypes.ImageRenderedEventDetail>).detail;
    if (detail?.viewportId !== id || detail.renderingEngineId !== engine.id) return false;
    if (pixelRatio !== window.devicePixelRatio) resizeViewport();
    // The event detail is assembled before the draw is marked complete and has no image ID.
    // The live status stays NEEDS_RENDER until this engine actually paints the requested VOI.
    return viewport.viewportStatus === Enums.ViewportStatus.RENDERED;
  }

  function drawMarker() {
    if (!displayed?.marker) return placeMarker(marker);
    const point = displayed.marker.lps_mm;
    const slice = imaging.nearest(point);
    if (slice.sop_instance_uid !== displayed.sop_instance_uid) return placeMarker(marker);
    placeMarker(marker, viewport.worldToCanvas(imaging.project(point, slice)));
  }

  element.addEventListener("click", (event) => {
    if (!bindings.interactive() || !displayed) return;
    if (pixelRatio !== window.devicePixelRatio) resizeViewport();
    const rect = element.getBoundingClientRect();
    const point = viewport.canvasToWorld([event.clientX - rect.left, event.clientY - rect.top]) as Point3;
    const slice = imaging.slices[imaging.sliceIds.indexOf(displayed.sop_instance_uid)];
    const lps_mm = imaging.project(point, slice);
    if (imaging.contains(lps_mm)) bindings.act({ type: "SELECT_POINT", lps_mm });
  }, { signal: lifetime });

  element.addEventListener("wheel", (event) => {
    event.preventDefault();
    if ((!bindings.interactive() && wheelIndex === null) || !displayed || !event.deltaY) return;
    const index = wheelIndex ?? imaging.sliceIds.indexOf(displayed.sop_instance_uid);
    wheelIndex = Math.min(imageIds.length - 1, Math.max(0, index + Math.sign(event.deltaY)));
    bindings.gesture(true);
    clearTimeout(wheelTimer);
    wheelTimer = window.setTimeout(() => {
      const destination = imaging.sliceIds[wheelIndex!];
      wheelIndex = null;
      bindings.gesture(false);
      if (destination !== displayed?.sop_instance_uid) bindings.act({ type: "SET_SLICE", sop_instance_uid: destination });
    }, 90);
  }, { passive: false, signal: lifetime });

  element.addEventListener(Enums.Events.IMAGE_RENDERED, (event) => {
    if (isCurrentPaint(event)) drawMarker();
  }, { signal: lifetime });

  async function display(view: CaseView, signal: AbortSignal) {
    const index = imaging.sliceIds.indexOf(view.sop_instance_uid);
    if (index < 0) throw new Error("The requested DICOM slice is missing from this asset revision.");
    const imageId = imageIds[index];
    requestedImage = imageId;
    loadError = undefined;
    displayed = null;
    placeMarker(marker);
    if (!hasStack) {
      await viewport.setStack(imageIds, index);
      hasStack = true;
    } else if (viewport.getCurrentImageId() !== imageId) {
      await viewport.setImageIdIndex(index);
    }
    signal.throwIfAborted();
    const image = viewport.getCornerstoneImage();
    if (loadError || image?.imageId !== imageId) {
      throw new Error(loadError || "Cornerstone could not load the requested DICOM slice.");
    }
    // A WADO-URI identifies the request URL, even if the server returned a different instance.
    if (metaData.getTyped(Enums.MetadataModules.SOP_COMMON, imageId)?.sopInstanceUID !== view.sop_instance_uid) {
      // Retry must refetch the file instead of reusing the wrong pixels or their metadata.
      if (cache.getImageLoadObject(imageId)) cache.removeImageLoadObject(imageId);
      metaData.clearQuery(Enums.MetadataModules.NATURALIZED, imageId);
      throw new Error("The DICOM SOP Instance UID does not match the requested slice.");
    }
    viewport.setProperties({ voiRange: view.ct_voi, interpolationType: Enums.InterpolationType.NEAREST });
    await new Promise<void>((resolve, reject) => {
      const cleanup = () => {
        element.removeEventListener(Enums.Events.IMAGE_RENDERED, rendered);
        signal.removeEventListener("abort", aborted);
      };
      const aborted = () => { cleanup(); reject(signal.reason); };
      function rendered(event: Event) {
        if (!isCurrentPaint(event) || viewport.getCurrentImageId() !== imageId || viewport.getCornerstoneImage() !== image) return;
        const voi = viewport.getProperties().voiRange;
        if (!voi || Math.abs(voi.lower - view.ct_voi.lower) > 0.001 || Math.abs(voi.upper - view.ct_voi.upper) > 0.001) return;
        cleanup();
        displayed = view;
        drawMarker();
        resolve();
      }
      signal.addEventListener("abort", aborted, { once: true });
      element.addEventListener(Enums.Events.IMAGE_RENDERED, rendered);
      viewport.render();
    });
  }

  return { display, dispose() {
    eventTarget.removeEventListener(Enums.Events.IMAGE_LOAD_ERROR, failed);
    clearTimeout(wheelTimer);
    resize.disconnect();
    resolution?.removeEventListener("change", resizeViewport);
    engine.destroy();
  } };
}
