# Run the live console

From the repository root, use Docker Engine with Compose v2.20+ (or Docker Desktop). The host needs no Node or Python installation. On first setup, create the ignored `.env` with a generated database password. This POSIX shell command refuses to overwrite an existing file:

```sh
(umask 077; set -C; pw=$(openssl rand -hex 32) && { cat .env.example && printf 'POSTGRES_PASSWORD=%s\n' "$pw"; } > .env)
docker compose config --quiet
docker compose up --build --wait
```

Open http://127.0.0.1:8080/ and check that the console shows **Live**. Caddy is the only published service. It serves the Vite build, DICOM worker, codecs and case files; `/api` and `/api/*` reach FastAPI with their paths intact. Session cookies stay on that origin. The default bindings are loopback-only.

The web image uses Node 24 and `npm ci` against the existing `web/package-lock.json` so the production build uses the same dependency versions as development. `VITE_API_MODE=live` is set **at build time**. The Python 3.12 image installs runtime dependencies from `api/uv.lock`. Once PostgreSQL is healthy, one API container runs `alembic upgrade head` and then starts two Uvicorn workers. Caddy waits for the API health check.

## Configuration

Edit `.env` and run `docker compose up --build --wait` to apply changes. Use `docker compose config --quiet` to validate it: the non-quiet version prints resolved secrets.

| Variable | Value / use |
| --- | --- |
| `POSTGRES_PASSWORD` | Required for the bundled Postgres 17 database. Use the generated hex password. Role and database are both `scrubview`. The image applies this password when it initializes a new volume; editing `.env` alone does not rotate an existing database password. |
| `SCRUBVIEW_DATABASE_URL` | Leave unset to use the bundled database through libpq's `PGHOST`, `PGDATABASE`, `PGUSER` and `PGPASSWORD`, supplied by Compose. Override with a SQLAlchemy psycopg URL for a different database; percent-encode special characters in URL credentials. Both migrations and workers use the same settings. Compose still starts `db`. |
| `SCRUBVIEW_CASE_DIR` | Host directory containing `manifest.json` and its assets. Defaults to `./web/public/cases/demo-001`. Compose mounts that same directory read-only at `/srv/cases/demo-001` in **both** containers and sets the API's `SCRUBVIEW_CASE_DIR` to the container path. Browser URL: `/cases/demo-001/manifest.json`. |
| `SCRUBVIEW_MODEL_ENABLED` | `false` by default; deterministic commands need no model credentials. Set to `true` to enable the optional parser fallback. |
| `OPENAI_API_KEY`, `SCRUBVIEW_MODEL` | For the fallback, set the server's key and an available model ID supporting Responses API Structured Outputs (for example, `gpt-4.1-mini` if enabled for your account). Keep both on the API service; do not put keys or database URLs in `VITE_*` variables. |
| `SCRUBVIEW_COOKIE_SECURE` | `false` for local HTTP, `true` for public HTTPS. FastAPI issues an HTTP-only session cookie scoped to `/api`. |
| `CADDY_SITE_ADDRESS` | `:80` for local HTTP. A public DNS hostname enables automatic HTTPS (below). |
| `SCRUBVIEW_HTTP_BIND`, `SCRUBVIEW_HTTPS_BIND` | Host IP and port, default `127.0.0.1:8080` and `127.0.0.1:8443`. The default Caddy site uses HTTP only. |

Only the site address is passed to the web container. The root `.env` stays outside both Docker build contexts.

The generator publishes each slice as `./assets/<sha256-of-file>/slices/<name>.dcm` and each mesh as `./assets/<sha256-of-file>/meshes/<name>.json`. Read those URLs from `manifest.json`. After regenerating the mounted case, run `docker compose restart api` to reload its manifest. If the asset revision changed, open a new session (for example, in a private window); earlier references belong to the old revision.

## Verify and restart

These optional smoke checks use `curl` and `jq`. Read asset URLs from the manifest so the check follows the published revision.

```sh
docker compose ps
origin=http://127.0.0.1:8080
case_url="$origin/cases/demo-001"
manifest=$(curl -fsS "$case_url/manifest.json")
slice=$(printf '%s\n' "$manifest" | jq -er '.slices[0].url')
mesh=$(printf '%s\n' "$manifest" | jq -er '.meshes[0].url')
curl -fsSI "$case_url/${slice#./}"
curl -fsSI "$case_url/${mesh#./}"
curl -sS -o /dev/null -w '%{http_code}\n' "$case_url/assets/does-not-exist.dcm"
jar=$(mktemp)
curl -fsS -c "$jar" -X POST "$origin/api/demo-sessions" > /dev/null
curl -fsS -b "$jar" "$origin/api/session/report"
rm "$jar"
```

The slice and mesh return `200` with `Content-Type: application/dicom` and `application/json`, respectively. The missing file returns `404`; the new report returns `{"entries":[]}`. In the console, show Alpha, save its view, and navigate to Beta. Run `docker compose restart api`, wait for the API to be healthy, refresh the same tab and restore Alpha from the report. The PostgreSQL `pgdata` volume keeps entries across worker and container restarts. `docker compose logs api db web` helps diagnose a failed migration, fixture mount or proxy. `docker compose down` stops the stack and retains its named volumes; `down -v` deletes the database and Caddy state.

## Public HTTPS

Point a real DNS A record at the host's public IPv4 address and allow inbound TCP 80 and 443. In `.env`, replace the example hostname below with that record:

```dotenv
CADDY_SITE_ADDRESS=scrubview.example.org
SCRUBVIEW_HTTP_BIND=0.0.0.0:80
SCRUBVIEW_HTTPS_BIND=0.0.0.0:443
SCRUBVIEW_COOKIE_SECURE=true
```

Run `docker compose up --build --wait`. Caddy obtains and renews a certificate and redirects HTTP to HTTPS. Open the HTTPS URL for your hostname. Keep the `caddy_data` volume to preserve certificate and ACME account material across deployments.
