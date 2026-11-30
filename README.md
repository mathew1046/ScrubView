# ScrubView

ScrubView is a voice-first imaging console for surgical training. It opens a de-identified abdominal CT from The Cancer Imaging Archive with a reconstruction of the kidneys and a renal mass. A saved report entry reopens the same CT slice, window, anatomical marker and 3D camera angle. The CT and models ship with the app; the browser does not fetch patient images from an external service.

## Run the live console

From the repository root, with Docker and Docker Compose installed:

```sh
docker compose up --build
```

Open http://localhost:8080/ when the stack is ready. `docker-compose.yml` publishes host port **8080** to the web console. No `.env`, database password, OpenAI key or other account is needed. `.env.example` lists optional overrides. PostgreSQL keeps reports across restarts; see `docs/deployment.md` for HTTPS and volume management.

1. Type or dictate **Show the renal mass** into the command field, then press Enter. The CT crosshair and 3D marker identify the same point.
2. Submit **Rotate right 30 degrees**.
3. Submit **Add this view to the report with the note Renal mass reviewed from this angle.**
4. Submit **Show the right kidney**, change the CT window and refresh. Select **Restore view** in the report: the mass, original slice, window and camera return.

Wispr Flow can dictate into the field; typing exercises the same commands. Enter or **Run command** submits them. **New demo** starts a fresh report for the active case.

![Renal mass on its CT slice and 3D reconstruction, with the saved view in the report](web/docs/workstation.png)

Image: ScrubView reconstruction of **KiTS-00004**, Heller et al., *Data from C4KC-KiTS*, The Cancer Imaging Archive (CC BY 3.0). https://doi.org/10.7937/TCIA.2019.IX49E8NX

### Use OpenAI for submitted commands

If `OPENAI_API_KEY` is already exported in the shell that runs Compose, the live API uses it automatically. Otherwise, to enable OpenAI, set just `OPENAI_API_KEY` in the gitignored `.env` at the repository root. To apply a change to a running stack, recreate the API:

```sh
docker compose up -d --no-deps --force-recreate api
```

In the kidney console at http://localhost:8080/ try **Whereabouts on this scan is the renal mass?** With a key, OpenAI interprets submitted text first. Without a key, or if a request fails due to a connection error, timeout or rate limit, the local parser handles standard forms such as **Show the renal mass** or just **renal mass**. A refusal, clarification, malformed reply or proposal the API cannot verify against the command and case leaves the view and report unchanged.

The default model is `gpt-6-luna`; set `SCRUBVIEW_MODEL` to choose another model your account can use with Structured Outputs. Set `SCRUBVIEW_MODEL_ENABLED=false` to keep commands local even with a key. See `docs/deployment.md` for what the API sends.

### Other teaching cases

The normal URL always opens the kidney case. For a different demonstration, open a direct URL; no case selector appears in the console. Each case has its own report.

- Liver mass and portal vein: http://localhost:8080/?case=liver
- Heart and lungs: http://localhost:8080/?case=chest

Dataset citations, licenses, and source identifiers: `docs/clinical-cases.md`.

## Browser and imaging development

Use Node.js 22.13 or newer.

```sh
cd web
npm ci
npm run dev
```

Mock mode uses the deterministic browser parser and keeps references across refreshes in the same tab. To use a running API on port 8000, start Vite with `VITE_API_MODE=live npm run dev`. For a live production bundle, set `VITE_API_MODE=live` at build time. See `web/README.md` for controls, asset regeneration and browser tests.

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

The API loads manifests from `web/public/cases/`; `SCRUBVIEW_CASES_DIR` overrides that root. The independent three-plane test case lives in `api/tests/fixtures/demo-001/`.

For a standalone API, export `OPENAI_API_KEY` before starting Uvicorn to use OpenAI for submitted commands. The keyless parser supports named targets, slice offsets, orbits, window presets, report capture and numbered restore.

### Verify persistence and concurrency

From `api/`, point the suite at a **test** PostgreSQL database on which the test role can create temporary schemas:

```sh
SCRUBVIEW_TEST_DATABASE_URL='postgresql+psycopg://scrubview@127.0.0.1:5432/scrubview_test' uv run pytest -q
```

Each mutation carries a command ID, expected revision and rendered revision. An identical retry receives its original result; a conflicting ID or stale submission returns HTTP 409 with the current view. The browser also sends the public `session_id` as `X-ScrubView-Session` on mutations and report reads: if another tab replaced its cookie, HTTP 412 requires it to reload before submitting. Captures require both panels to have acknowledged the revision. The view, command outcome and reference commit in one database transaction. A restore checks the case asset revision, frame, series and slice UID.

`docs/verification.md` records the labeled browser replay results and commands to reproduce them.
