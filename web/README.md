# ScrubView imaging console

From `web/` with Node.js 22.13 or newer:

```sh
npm ci
npm run dev
```

Mock API mode is the development default. The root URL opens the kidney case on the plane of the renal mass. CT slices, meshes and landmarks come from the same de-identified study. Append `?case=liver` or `?case=chest` to the console URL to use another case; kidney is always the default. The mock keeps reports per case across refreshes in the same tab.

## Controls

- Dictate with Wispr Flow into the command field. Press **Enter** or **Run command** to submit. Shift+Enter inserts a line break.
- Select **Renal mass**, **Left kidney** or **Right kidney** to locate that landmark in both panels. Scroll over CT, use **Previous** or **Next**, and change its window using the dropdown.
- Click the CT image or a 3D surface to select a patient-space point. The translucent outer surface allows picking the targets visible through it. Between slices, the CT crosshair shows the projection onto the nearest plane. The report retains the original 3D point.
- Drag the model to orbit, use the wheel to zoom, or right-drag to pan. Release the gesture before saving.
- Try “Show the renal mass”, “Rotate right 37 degrees”, and “Add this view to the report with the note Keep this angle for review.” Navigate to the right kidney, refresh, then select **Restore view**. The card shows **Restored** once both panels display the saved slice and angle.

## Live API

FastAPI and the browser use the same `public/cases/` manifests. Set `VITE_API_MODE=live` before starting Vite or building the bundle. Vite development and preview both proxy `/api` to port 8000. The root README covers the live stack and local setup. The browser reports a revision mismatch if the server loads a different fixture.

## Geometry and assets

The manifest stores DICOM LPS millimetres. The mesh JSON contains flat arrays of LPS positions and triangle indices. Both the meshes and crosshair subtract the manifest's scene origin and map local `(x, y, z)` to Three.js `(x, z, -y)`. See `docs/clinical-cases.md` at the repository root for the three anatomical datasets and credits.

To regenerate the synthetic regression fixture and verify the shipped assets, run from the repository root:

```sh
python -m pip install -r scripts/requirements-imaging.txt pytest
python scripts/make_demo_case.py
python -m pytest -q tests/test_geometry.py tests/test_clinical_cases.py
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
