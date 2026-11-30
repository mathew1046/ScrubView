# Run the live console

From the repository root, run this with Docker Engine and Compose v2.20+ (or Docker Desktop):

```sh
docker compose up --build
```

Open http://127.0.0.1:8080/ and check that the console shows **Live** and the kidney CT and mesh. From another machine, use the Docker host's address on port **8080**. Caddy listens on all IPv4 interfaces by default. No `.env`, API keys, TCIA download or asset generation is required. `docker compose up --build --wait` starts the same stack in the background and waits for readiness.

| Console URL | Dataset |
| --- | --- |
| http://127.0.0.1:8080/ | Kidney (default; manifest at `/cases/kidney/manifest.json`) |
| http://127.0.0.1:8080/?case=liver | Liver |
| http://127.0.0.1:8080/?case=chest | Chest |
| http://127.0.0.1:8080/?case=demo-001 | Synthetic phantom used by the 40-command regression replay |

Choose a case by opening its URL. Caddy is the only published service. It serves the Vite build, DICOM worker, codecs and committed case files; `/api` and `/api/*` reach FastAPI on the same origin. The bundled database has no published port.

The web image uses Node 24 and `npm ci` against `web/package-lock.json`; `VITE_API_MODE=live` is set **at build time**. The Python 3.12 image installs runtime dependencies from `api/uv.lock`. Once PostgreSQL is healthy, one API container runs `alembic upgrade head` and starts two Uvicorn workers. Caddy waits for the API and checks for all four manifests.

## Persistent database credentials

On a fresh install, the database container generates a random 256-bit password before running the PostgreSQL entrypoint. The `db_credentials` volume holds the password file, readable by the API through a read-only mount. The Caddy container has no access to it. PostgreSQL stores reports, sessions and events in `pgdata`; keep **both volumes** across restarts, upgrades and backups.

**Upgrading from the single-case deployment:** keep the same Compose project name/directory, `pgdata` volume and original `POSTGRES_PASSWORD` in `.env` for the first start. The stack seeds the new credentials file with that password and reuses the existing database. If `pgdata` exists but neither the file nor the original password is present, startup stops without modifying the database. Once healthy, the saved file is authoritative; remove the optional password from `.env`. Changing `.env` does not rotate a database role password.

## Configuration

For optional settings, copy `.env.example` to `.env`, uncomment the overrides you need and run `docker compose up --build --wait`. Use `docker compose config --quiet` to validate; the non-quiet version prints any secrets set via the environment.

| Variable | Value / use |
| --- | --- |
| `POSTGRES_PASSWORD` | Optional initial seed, primarily for upgrades as above. Role and database are both `scrubview`. |
| `SCRUBVIEW_DATABASE_URL` | Leave unset to use the bundled PostgreSQL 17 database via libpq. The API reads its `PGPASSWORD` from `PGPASSWORD_FILE` at startup. For an external database, use a SQLAlchemy psycopg URL; percent-encode special characters in URL credentials. Migrations and workers use the same settings. Compose still starts `db`. |
| `SCRUBVIEW_CASES_DIR` | Host **parent directory** containing `kidney/`, `liver/`, `chest/` and `demo-001/`, each with its own `manifest.json` and assets. Defaults to `./web/public/cases`. Caddy and FastAPI both mount it read-only at `/srv/cases`; the API sees `SCRUBVIEW_CASES_DIR=/srv/cases`. The singular `SCRUBVIEW_CASE_DIR` is for standalone legacy API fixtures only. |
| `SCRUBVIEW_MODEL_ENABLED` | `false` by default; deterministic commands need no model credentials. Set to `true` to enable the optional parser fallback. |
| `OPENAI_API_KEY`, `SCRUBVIEW_MODEL` | For the fallback, set the server's key and an available model ID supporting Responses API Structured Outputs (for example, `gpt-4.1-mini` if enabled for your account). Keep both on the API service; do not put keys or database URLs in `VITE_*` variables. |
| `SCRUBVIEW_COOKIE_SECURE` | `false` for local HTTP, `true` for public HTTPS. FastAPI issues an HTTP-only session cookie scoped to `/api`. |
| `CADDY_SITE_ADDRESS` | `:80` for local HTTP. A public DNS hostname enables automatic HTTPS (below). |
| `SCRUBVIEW_HTTP_BIND`, `SCRUBVIEW_HTTPS_BIND` | Host IP and port, default `0.0.0.0:8080` and `127.0.0.1:8443`. For local-only HTTP, set `SCRUBVIEW_HTTP_BIND=127.0.0.1:8080`. The default Caddy site uses HTTP only. |

Only the site address is passed to the web container. The root `.env` stays outside both Docker build contexts.

Read slice and mesh URLs from the selected manifest. The manifest is revalidated on each load; files under `assets/<sha256-of-file>/` are immutable and can be cached for a year. After replacing a published case in the mounted directory, run `docker compose restart api` to reload its manifest. If the asset revision changed, start a new session; earlier references belong to the old revision.

## Verify and restart

These smoke checks use `curl` and `jq`. Choose the same case in the manifest URL and in the `X-ScrubView-Case` API header. The example uses the default kidney case; set `id=liver`, `chest` or `demo-001` to check another.

```sh
docker compose ps
origin=http://127.0.0.1:8080
id=kidney
case_url="$origin/cases/$id"
manifest=$(curl -fsS "$case_url/manifest.json")
slice=$(printf '%s\n' "$manifest" | jq -er '.slices[0].url')
mesh=$(printf '%s\n' "$manifest" | jq -er '.meshes[0].url')
curl -fsSI "$case_url/${slice#./}"
curl -fsSI "$case_url/${mesh#./}"
curl -sS -o /dev/null -w '%{http_code}\n' "$case_url/assets/does-not-exist.dcm"
jar=$(mktemp)
session=$(curl -fsS -c "$jar" -H "X-ScrubView-Case: $id" -X POST "$origin/api/demo-sessions")
printf '%s\n' "$session" | jq -e --arg id "$id" '.view.case_id == $id'
sid=$(printf '%s\n' "$session" | jq -er '.session_id')
curl -fsS -b "$jar" -H "X-ScrubView-Case: $id" -H "X-ScrubView-Session: $sid" "$origin/api/session/report"
rm "$jar"
```

The slice and mesh return `200` with `Content-Type: application/dicom` and `application/json`, respectively. The missing file returns `404`; the new report returns `{"entries":[]}`. In the kidney console, submit **Show renal mass**, save its view to the report, then move to another slice. Run `docker compose restart api`, wait for it to become healthy, refresh the same tab and restore the saved view.

`docker compose logs api db web` helps diagnose a failed migration, mount or proxy. `docker compose down` retains the named volumes; `docker compose down -v` deletes the database, its credentials and Caddy state.

## Public HTTPS

Point a real DNS A record at the host's public IPv4 address and allow inbound TCP 80 and 443. In `.env`, replace the example hostname below with that record:

```dotenv
CADDY_SITE_ADDRESS=scrubview.example.org
SCRUBVIEW_HTTP_BIND=0.0.0.0:80
SCRUBVIEW_HTTPS_BIND=0.0.0.0:443
SCRUBVIEW_COOKIE_SECURE=true
```

Run `docker compose up --build --wait`. Caddy obtains and renews a certificate and redirects HTTP to HTTPS. Open the HTTPS URL for your hostname. Keep the `caddy_data` volume to preserve certificate and ACME account material across deployments.
