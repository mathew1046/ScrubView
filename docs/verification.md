# Saved-view acceptance replay · 30 November 2026

These measurements are for the synthetic regression case (`?case=demo-001`). The Chromium replay submitted 40 labeled English commands to the real command field: 31 applied, five requested clarification, and four were unsupported. It checked the returned status and complete expected view, then waited for both imaging panels to acknowledge the revision. Timings include submission, parsing, persistence (live mode) and painting; they exclude dictation time.

| Console tested | Expected outcomes | Incorrect writes | Submit-to-render p50 | p95 |
| --- | ---: | ---: | ---: | ---: |
| Production bundle → Caddy → FastAPI (two workers) → PostgreSQL 18.7, deterministic parser | 40/40 | 0 | 193 ms | 320 ms |
| Same-origin Docker Compose stack, PostgreSQL 17 on GitHub Actions | 40/40 | 0 | 163 ms | 305 ms |
| Vite development console, browser mock | 40/40 | 0 | 570 ms | 795 ms |

These are individual runs using the same 64-slice fixture, not performance guarantees. The hosted run also passed 265 API/parser tests and five fixture tests: https://github.com/mathew1046/ScrubView/actions/runs/46420403969

### Model-first replay

A separate Chromium run used the real OpenAI SDK with a loopback Responses API test double, FastAPI and PostgreSQL. All **28/28** submissions had the expected result (25 applied, three clarified; zero incorrect writes). On the default kidney case, **Whereabouts on this scan is the renal mass?** moved both viewers back to the marked mass on slice **22/64**. The eight-paraphrase phantom replay restored the saved note and view, with submit-to-render p50 **362 ms** and p95 **540 ms**.

All eight standard submissions in the model-enabled comparison reached the SDK. A simulated HTTP 503 applied a supported command once through the local parser; a mismatched landmark applied nothing. The test double inspected all 19 requests: input comprised the command portion, a note-present flag and the active case’s name catalog. It received no note text or imaging data. These are checks of the integration, not measurements of OpenAI accuracy, network latency or speech recognition. To measure a real provider, see `docs/model-replay.md`.

The browser also saved Alpha's view, changed the slice and camera, reloaded, and restored the original CT and mesh pixels. A retry after losing the capture response produced exactly one report entry. A second tab replacing the session cookie could not write a stale note. Separate regressions exercised delayed CT paints, a mismatched DICOM SOP UID, a two-finger gesture and a display scale change.

To reproduce with the published Compose stack running, use the following from `web/`:

```sh
npm ci
npx playwright install chromium
SCRUBVIEW_TEST_URL=http://127.0.0.1:8080 npm run test:browser
SCRUBVIEW_TEST_URL=http://127.0.0.1:8080 node tests/http-entry.mjs
```

The browser replay opens the default kidney case, the direct liver and chest URLs, and the phantom. The HTTP entry check opens the published port using an ordinary HTTP hostname, blocks requests to other origins, waits for the CT and 3D panels, and submits **Show the renal mass**. This catches issues that a secure `localhost` browser context can hide.

Use `npm run test:browser -- --dev` without `SCRUBVIEW_TEST_URL` to exercise Vite's default mock console. GitHub Actions starts the real Docker images without `.env` or provider credentials, migrates PostgreSQL up and down, and verifies the committed imaging assets.
