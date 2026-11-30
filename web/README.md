# ScrubView imaging console

From `web/` with Node.js 22.13 or newer:

```sh
npm ci
npm run dev
```

Mock API mode is the default. All 64 DICOM slices, the three surface meshes and their manifest ship in `public/cases/demo-001/`. A new mock session opens on a random interior slice away from the named fiducials. The report persists when the same tab refreshes. **New demo** starts a fresh session.

![ScrubView showing Alpha on CT slice 37, its corresponding 3D marker, and a report card saved at 37 degrees](docs/workstation.png)

## Controls

- Dictate with Wispr Flow into the command field. Press **Enter** or **Run command** to submit. Shift+Enter inserts a line break.
- Select **Alpha** or **Beta** to locate its fiducial in both panels. Scroll over CT, use **Previous** or **Next**, and change its window using the dropdown.
- Click the CT image or a 3D surface to select a patient-space point. The translucent outer surface allows picking the targets visible through it. Between slices, the CT crosshair shows the projection onto the nearest plane. The report retains the original 3D point.
- Drag the model to orbit, use the wheel to zoom, or right-drag to pan. Release the gesture before saving.
- Try "Show target Alpha", "Rotate right 37 degrees", and "Add this view to the report with the note Keep this angle for review." The report card shows the saved slice, window and camera azimuth. Navigate to Beta, refresh, then select **Restore view**. The card shows **Restored** once both panels display the saved view, and the next orbit starts at that angle.

## Live API

FastAPI defaults to this same `public/cases/demo-001` directory. Set `VITE_API_MODE=live` before starting Vite or building the bundle. Vite development and preview both proxy `/api` to port 8000. The root README covers the live stack and local setup. The browser reports a revision mismatch if the server loads a different fixture.

## Geometry and assets

The manifest stores DICOM LPS millimetres. The mesh JSON contains flat arrays of LPS positions and triangle indices. Both the meshes and crosshair subtract the manifest's scene origin and map local `(x, y, z)` to Three.js `(x, z, -y)`. Alpha is on slice 37 at `[18.4, -50.4, 10]`. Beta is on slice 24 at `[-20.8, 22.8, -22.5]` (one-based).

To reproduce the assets and verify the complete voxel array, metadata, mesh boundaries and digest, run from the repository root:

```sh
python -m pip install -r scripts/requirements-imaging.txt pytest
python scripts/make_demo_case.py
python -m pytest -q tests/test_geometry.py
```

## Browser verification

From `web/`:

```sh
npm test
npm run build
npx playwright install chromium
npm run test:browser
npm run test:browser -- --dev
```

With Google Chrome already installed, set `SCRUBVIEW_BROWSER_CHANNEL=chrome` to use it. The browser tests start their own local server and create an isolated browser session. Set `SCRUBVIEW_TEST_URL` to exercise an existing mock or live console. The replay checks the DICOM worker, a delayed image response, CT fiducial alignment, cross-panel picking, scroll, windowing, pixel-for-pixel restore after refresh, and the first drag from the restored pose. It also checks 40 labeled commands against their expected views and reports submission-to-render p50 and p95 times.
