# ScrubView

ScrubView is a voice-first imaging console for a synthetic operating-room simulation. A report entry saves the exact CT slice, window, patient-space marker and 3D camera alongside the dictated note. `idea.md` describes the imaging coordinates, API contract and work split.

The browser displays a 64-slice synthetic CT series in Cornerstone and the corresponding surfaces in Three.js. Both panels share patient-space coordinates. The generated case ships in `web/public/cases/demo-001/`. The browser mock and the FastAPI service implement the same command and report interface.

## Run the live console

From the repository root, copy `.env.example` to `.env` and set `POSTGRES_PASSWORD` to a generated hex password (for example, `openssl rand -hex 32`). Run `docker compose up --build --wait` and open http://127.0.0.1:8080/ in your browser. Caddy serves the browser and forwards `/api` to FastAPI on the same origin. PostgreSQL keeps sessions, committed commands and saved references across restarts. See `docs/deployment.md` for HTTPS and volume management.

1. Dictate **Show target Alpha** with Wispr Flow into the command field, then press Enter.
2. Submit **Rotate right 30 degrees**.
3. Submit **Add this view to the report with the note Target Alpha reviewed.**
4. Switch to Beta, change the CT window and refresh. Select **Restore view** in the report: Alpha's original slice, marker, window and camera return.

These commands run without an API key. Dictation inserts text; only Enter or **Run command** submits it. **New demo** creates an independent session.

## Browser and imaging development

Use Node.js 22.13 or newer.

```sh
cd web
npm ci
npm run dev
```

Mock mode runs in the browser and keeps references across refreshes in the same tab. To use a running API on port 8000, start Vite with `VITE_API_MODE=live npm run dev`. For a live production bundle, set `VITE_API_MODE=live` at build time. See `web/README.md` for controls, asset regeneration and browser tests.

## API development

Use Python 3.12, uv and a PostgreSQL database owned by the application user. From the repository root:

```sh
cd api
uv sync --frozen --python 3.12
# Set SCRUBVIEW_DATABASE_URL to your postgresql+psycopg:// connection string.
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

API docs: http://127.0.0.1:8000/docs

The API reads the shipped imaging manifest by default. Set `SCRUBVIEW_CASE_DIR` to a directory containing another `manifest.json` to change it. The independent three-plane test case lives in `api/tests/fixtures/demo-001/`.

The parser handles named targets, slice offsets, orbits, window presets, report capture and numbered restore locally. To opt into the server-side Responses API for other phrasing, configure `SCRUBVIEW_MODEL_ENABLED`, `SCRUBVIEW_MODEL` and `OPENAI_API_KEY` as described in `docs/deployment.md`.

### Verify persistence and concurrency

From `api/`, point the suite at a **test** PostgreSQL database on which the test role can create temporary schemas:

```sh
SCRUBVIEW_TEST_DATABASE_URL='postgresql+psycopg://scrubview@127.0.0.1:5432/scrubview_test' uv run pytest -q
```

Each mutation carries a command ID, expected revision and rendered revision. An identical retry receives its original result; a conflicting ID or stale submission returns HTTP 409 with the current view. The browser also sends the public `session_id` as `X-ScrubView-Session` on mutations and report reads: if another tab replaced its cookie, HTTP 412 requires it to reload before submitting. Captures require both panels to have acknowledged the revision. The view, command outcome and reference commit in one database transaction. A restore checks the case asset revision, frame, series and slice UID.

`docs/verification.md` records the labeled browser replay results and commands to reproduce them.
