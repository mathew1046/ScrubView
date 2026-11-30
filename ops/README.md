# Production CI/CD

GitHub Actions `.github/workflows/ci.yml` tests pull requests and pushes to main:
API/database migrations, browser contracts, live clinical and phantom replay,
and imaging geometry. Production uses a user-systemd pull controller every
minute. No public deployment endpoint, SSH private key in GitHub, or PR runner
on the production host is required.

Only the latest `main` SHA with a successful **push** CI run is eligible.
Pending, cancelled and failed runs never deploy. The host uses existing `gh`
authentication to read Actions results. The checkout must remain on main and
have no tracked local modifications. Concurrent deployments are locked out.

For each release the controller backs up PostgreSQL, fast-forwards the checkout,
validates Compose and builds before replacing services. Local-ahead or diverged
checkouts are rejected and the candidate must still be the remote main tip at
cutover. Clinical assets are copied into SHA-specific release directories under
`~/scrubview-releases/`; an ignored `compose.override.yaml` mounts these read-only
into both services. Git updates never mutate the running release's case files.
It retains the existing
`.env`, Compose project, database and credentials volumes. It verifies container
health, public HTTPS, all four case manifests, read-only API behavior and the
exact served SHA at `/deployment.json` before recording success. The latest 10
controller backups are retained in `~/scrubview-backups/` (owner-only files).

## Host installation

Review these files first. On this host, as ubuntu:

```sh
install -d ~/.local/lib/scrubview ~/.config/systemd/user
install -m 700 ops/deploy.py ~/.local/lib/scrubview/deploy.py
install -m 644 ops/scrubview-deploy.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now scrubview-deploy.timer
systemctl --user start scrubview-deploy.service
```

User lingering must be enabled so the timer runs without an interactive login.
The installed controller is separate from the application checkout. Changes to
`ops/deploy.py` require review and reinstall; they are not implicitly activated
by deploying application code.

## Status and manual trigger

```sh
systemctl --user status scrubview-deploy.timer
journalctl --user -u scrubview-deploy.service -n 100 --no-pager
systemctl --user start scrubview-deploy.service
curl -fsS https://scrubview.mathewjoseph.xyz/deployment.json
```

Pause with `systemctl --user stop scrubview-deploy.timer` before manual maintenance.
A build failure leaves running containers untouched. A cutover or verification
failure fails the service and does not advance the deployed marker; inspect the
journal before retrying. There is no automatic database/schema rollback.
Never run `docker compose down -v` on production. Restore backups only during
explicitly approved recovery. Free disk must exceed 3 GiB before a build.
