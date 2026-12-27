# Deploying the invoice bot

`deploy/deploy.sh` switches the app image with a database backup, migrations and a
health check, rolls back to the previous image when the new one does not become
healthy, and installs config-only changes with a `SIGHUP` (R-9.13, D46).

## Cleanup after a deploy

A successful deploy frees disk space. A failed or rolled back deploy removes
nothing, and a cleanup that fails only logs a warning: the deploy still succeeds.

- **Images:** the running image and the 4 newest others of `APP_IMAGE_REPO` stay;
  older tags of that repository are removed. Other repositories are never touched,
  and an image a container still uses is kept (`rmi` without `-f`).
- **Dumps:** the 10 newest `pre-<tag>.sql.gz` files in `BACKUP_DIR` stay, by
  modification time; older ones are deleted. No other file there is touched. To
  keep a dump, rename it so it does not start with `pre-`, or move it elsewhere.

The engine's build cache and untagged images are not cleaned up here.

Day-to-day procedures on the live host (re-auth, portals, secrets, gaps, restore,
outages, the padrón) are in the [manual](../docs/manual/README.md).

Everything works the same with Podman and Docker. The script picks the engine from
`CONTAINER_ENGINE`; when it is unset it uses `podman` if present, else `docker`.

## Prerequisites

- Bash, `curl` and `gzip`; `jq` for `deploy/tunnel.sh`.
- Podman with `podman-compose` installed (the `podman compose` provider), or
  Docker with the `compose` plugin.
- The image tag being deployed must exist locally or be pullable: build it first
  or let CI push it.
- The Compose stack (`deploy/docker-compose.yml`) must be usable by the same user
  that runs the script.

## OCR engine (D81)

The bot reads every photo with Tesseract 5 and its Spanish model. The image
installs the Debian packages `tesseract-ocr` and `tesseract-ocr-spa`; CI installs
the same packages before pytest. On a development machine:

```sh
sudo apt install --no-install-recommends tesseract-ocr tesseract-ocr-spa
tesseract --version                      # 5.x
tesseract --list-langs | grep -x spa     # the Spanish model is present
```

## Browser for portals (D82)

Portal fetchers drive Chromium's headless shell through Playwright, in a helper
process started per fetch. The image installs it into `/opt/ms-playwright` with its
system libraries; CI installs it before pytest. On a development machine:

```sh
uv run playwright install --only-shell --with-deps chromium
uv run python -c "import playwright.async_api"   # the Python package loads
```

## Environment variables

| Variable           | Default                              | Purpose                                     |
| ------------------ | ------------------------------------ | ------------------------------------------- |
| `CONTAINER_ENGINE` | `podman` if on `PATH`, else `docker` | Container engine for every call             |
| `APP_IMAGE_REPO`   | `localhost/invoicebot-app`           | Image repository; the tag is appended       |
| `BACKUP_DIR`       | `/data/backups`                      | `pg_dump` output, `pre-<tag>.sql.gz`        |
| `STATE_DIR`        | `/data/deploy`                       | Holds `current_tag`, the last healthy tag   |
| `CONFIG_DIR`       | `<repo>/config`                      | Runtime config directory mounted into `app` |
| `HEALTH_URL`       | `http://localhost:8080/health`       | Endpoint polled after deploy                |
| `HEALTH_TIMEOUT_S` | `60`                                 | Health wait for postgres and the app        |

Exit codes: `0` success, `1` deploy or validation failure, `2` usage error.

## Local run

Build the tag first (the deploy script never builds):

```sh
podman build -f deploy/Dockerfile -t localhost/invoicebot-app:v1 .
```

Then deploy it. The defaults write to `/data`, so point the state and backup
directories at a local path:

```sh
BACKUP_DIR="$PWD/data/backups" STATE_DIR="$PWD/data/deploy" \
    ./deploy/deploy.sh v1
```

Check it:

```sh
curl -s localhost:8080/health
cat data/deploy/current_tag
```

With Docker, same commands; only the engine changes:

```sh
docker build -f deploy/Dockerfile -t localhost/invoicebot-app:v1 .
CONTAINER_ENGINE=docker BACKUP_DIR="$PWD/data/backups" STATE_DIR="$PWD/data/deploy" \
    ./deploy/deploy.sh v1
```

The script itself always calls `"$CONTAINER_ENGINE" compose -f deploy/docker-compose.yml`,
so there is no separate Compose command to remember.

### Local checks

```sh
bash tests/deploy/test_deploy.sh     # good deploy, rollback, invalid and valid config
bash tests/deploy/test_deploy_prune.sh  # cleanup after a deploy, with a stub engine
```

The test builds throwaway tags from the same Dockerfile and leaves postgres and
its volume running.

`test_deploy.sh` publishes loopback port 8080, so it fails with `address already in use` on a host where the live app
is running (rehearsed 2026-12-15: every deploy case exited 1 and the live app was untouched). Run it on a host or in a
session where nothing else holds 8080; do not stop the live app for it.

## VPS run

Run from a checkout of the repository so `deploy/docker-compose.yml`,
`deploy/deploy.sh` and `config/` are present. Keep state outside the checkout:

```sh
CONFIG_DIR=/srv/invoicebot/config \
BACKUP_DIR=/srv/invoicebot/backups \
STATE_DIR=/srv/invoicebot/deploy \
    ./deploy/deploy.sh <image_tag>
```

`<image_tag>` is normally the commit SHA pushed by CI. The user running the
script needs access to the engine socket (or rootless Podman) and to
`CONFIG_DIR`, `BACKUP_DIR` and `STATE_DIR`. Rootless Podman on an SELinux host
(see below) needs the SELinux labels fixed before the app can read its config.

## Local MVP host (D141, D146–D148)

The MVP runs on the owner's Ubuntu machine as a second Compose project,
`invoicebot-live`, reached through Tailscale Funnel. `deploy/deploy-live.sh`
wraps `deploy/deploy.sh`: it resolves the live directories, exports them and
passes the arguments through unchanged.

### 1. Layout

Everything lives under `LIVE_ROOT`, `$HOME/.local/share/invoicebot` by default
(mode `700`). Each variable keeps a value already set in the environment:

| Directory        | Default              | Holds                                            |
| ---------------- | -------------------- | ------------------------------------------------ |
| `CONFIG_DIR`     | `$LIVE_ROOT/config`  | `config.yaml`, `secrets.age`, `age-identity.txt` |
| `BACKUP_DIR`     | `$LIVE_ROOT/backups` | the 10 newest `pre-<tag>.sql.gz` dumps           |
| `STATE_DIR`      | `$LIVE_ROOT/deploy`  | `current_tag`, the last healthy tag              |
| `DB_SECRETS_DIR` | `$LIVE_ROOT/db`      | `postgres-password` and `pgpass`                 |

Live runtime config goes in `$LIVE_ROOT/config`, not in the repo's `config/`.
`DB_SECRETS_DIR` is created by the first `deploy-live.sh` run, which generates
the database password once into `postgres-password` and `pgpass` (both mode
`600`, `pgpass` owned by uid `10001`). Never commit these files or copy them
into the repo.

The age identity file must be readable by the container's `bot` user (uid
`10001`):

```sh
podman unshare chown 10001:10001 "$HOME/.local/share/invoicebot/config/age-identity.txt"
```

### 2. Deploy

Build the tag from the checkout, then deploy it. `deploy-live.sh <tag>` backs up,
migrates, switches the image and health-checks; with `--config` it validates and
installs a config file and sends `SIGHUP`:

```sh
podman build -f deploy/Dockerfile -t localhost/invoicebot-app:$(git rev-parse --short=12 HEAD) .
./deploy/deploy-live.sh <tag>
./deploy/deploy-live.sh --config <candidate>
```

A deploy copies no `stores/`, `portals/` or `sunat_sol.yaml`: the live ones are
beside the live `config.yaml` and may hold your edits. Until the ops repo clone
exists (below), the live copy of `stores/` and `portals/` is the one the bot
uses; after it, only `sunat_sol.yaml` is read from there. After a `git pull`, list
what the repo has and they lack, and add it by hand. It only reads, and prints
file and key names, never a value. Keys inside list entries are not compared:

```sh
uv run python scripts/check_config_drift.py <live CONFIG_DIR>/config.yaml
```

### 3. Start on boot

Let the user manager start without a login session, and enable the Podman
restart unit. That unit starts only containers with `restart: always`, so
`compose.live.yml` sets it on the live app and Postgres; `unless-stopped`
containers stay down after a reboot:

```sh
loginctl enable-linger "$USER"
systemctl --user enable --now podman-restart.service
```

### 4. Helper sandbox (D147)

The sandbox is on by default in the image (`HELPER_SANDBOX=1`). Each helper runs
in `unshare` namespaces:

- the extract (OCR) helper runs without network, with an empty `/proc` and the
  runtime config and secrets directories hidden;
- the browser helpers (portal, SUNAT SOL) keep the network, and get a `$TMPDIR`
  capped at `HELPER_TMP_MB` (default 256), the config and secrets directories
  hidden and Chromium's own sandbox.

Both set `oom_score_adj` to 1000, run the helper without the privileges to
unmount a mask, and kill every process it started when the job ends. The app refuses to start if the namespaces are
unavailable. Docker's default seccomp profile blocks `unshare`, so the image
needs Podman, or Docker with a profile that allows it. The check is:

```sh
bash tests/deploy/test_helper_sandbox.sh
```

### 5. Public tunnel (D146, D201, D237)

Telegram and WhatsApp reach their webhooks through one of two tunnels, and the
watch below swaps them when one fails:

- `funnel`: Tailscale Funnel, a fixed `https://<machine>.<tailnet>.ts.net`
  URL, exposing only `/health`, `/webhook/telegram`, `/webhook/whatsapp` and `/google/callback` (the chat
  Google sign-in's redirect).
- `cloudflare`: a Cloudflare quick tunnel in the user unit
  `invoicebot-cftunnel`. Its `https://<words>.trycloudflare.com` URL changes on
  every start, and it forwards every path of the app's port.

Install Tailscale from tailscale.com, sign in and make your user its operator,
once, so the tunnel and the watch need no sudo:

```sh
sudo tailscale up
sudo tailscale set --operator=$USER
```

Link the units and start a tunnel. `tunnel.sh up <name>` stops the other one,
records the name in `~/.local/state/invoicebot/tunnel` and prints the public
base URL. The first Funnel start asks to allow Funnel in the tailnet policy.

```sh
mkdir -p ~/.config/systemd/user
ln -sf "$PWD"/deploy/systemd/invoicebot-*.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
deploy/tunnel.sh up cloudflare     # or: deploy/tunnel.sh up funnel
deploy/tunnel.sh url               # the current tunnel's public URL
```

#### Webhook watch (D201, D237, D240)

A timer runs `deploy/webhook-watch.sh` every 5 minutes. It starts the tunnel
when it is down and re-points the Telegram webhook when its URL is not the
tunnel's. When Telegram holds updates for 60 seconds it restarts the tunnel,
then switches to the other one, re-pointing the webhook each time; if both
fail it sends a desktop notification and tells the owner on Telegram
(`invoicebot telegram alert stuck`, BR-O11). Re-pointing keeps Telegram's
pending updates. It also alerts on both when the run dies on a failed command,
except when the app container is missing, as during a deploy. A missing app
container or database sends no Telegram message.

Then, when the config has a WhatsApp channel, it compares the Meta app's callback
with the current tunnel's `/webhook/whatsapp` and re-points it when they differ
(`invoicebot whatsapp webhook`). One callback serves every number and account of
the app. A WhatsApp failure is logged and alerted on both the desktop and
Telegram, and never changes the Telegram repair. Without the channel the step is
silent. Deploy an app image
that has both `invoicebot whatsapp webhook` and `invoicebot telegram alert`
before the checkout gets this script, or every run notifies (with an older
image every Telegram alert only logs "telegram alert failed"). A new WhatsApp
Business Account also needs `subscribed_apps` once
([manual §23](../docs/manual/channels.md#23-whatsapp-the-webhook-and-a-new-business-account-d237)).

```sh
systemctl --user enable --now invoicebot-webhook-watch.timer
loginctl enable-linger $USER       # run it without a login
systemctl --user start invoicebot-webhook-watch    # run it now
journalctl --user -u invoicebot-webhook-watch      # what it did
```

Never delete or drop the webhook to unstick it: that loses the pending
updates. Run the watch instead. The service finds the checkout through
`INVOICEBOT_REPO` in `invoicebot-webhook-watch.service`; edit that one line for
another path.

### 6. Dev and live side by side

Both stacks publish the app on `127.0.0.1:8080`, so only one app runs at a time.
The dev stack (project `invoicebot`, port `5432`, dev password) stays for its
Postgres and the tests. The live Postgres publishes no port. Never point
`TEST_DATABASE_URL` at the live project.

### 7. SUNAT check through apiperu (R-4.4)

Capture can ask SUNAT, through apiperu, whether each receipt issued to the company exists. It is off by default and
does nothing while the validez API is on. The plan has 100 calls a month, and asking again about a receipt that was
not found uses one too.

There is no limit of ours: each edit of one of the six values asks again, so one sender can use up the month. A used-up
quota or a refused token alerts the admins, at most once a day (BR-O12).

The token is already in the live secret store as `apiperu_token`. Turn the check on only after the new image has been
running well, because an older image refuses the `sunat.apiperu` key:

1. Copy the live `config.yaml` and add this under `sunat:`:

   ```yaml
   apiperu: { enabled: true }
   ```

2. Run `./deploy/deploy-live.sh --config <candidate>`. The script cannot see secrets, so it installs the file even
   without the token. The app then refuses the reload and says so in the admin chat (BR-O05): put the old config back
   before any restart, or the app will not start.

To turn it off, remove the `apiperu` line and install the config the same way. The line must be out of the config
before any deploy whose previous image predates this check, or the script's automatic rollback cannot start that
image. See [Rollback](#rollback-r-913) for receipts SUNAT has already confirmed.

## Windows through WSL2 (D141, D163)

There is no native Windows port. On Windows the same Linux stack runs inside a
WSL2 Ubuntu 24.04 distro with rootless Podman, so every section above applies
unchanged once you are inside the distro. Docker Desktop is not supported:
Docker's default seccomp profile blocks `unshare`, so the app refuses to start
(see [Helper sandbox](#4-helper-sandbox-d147)).

### Install WSL2

From an administrator PowerShell, then reboot and create the Linux user when
the distro first opens:

```powershell
wsl --install -d Ubuntu-24.04
```

Turn on systemd inside the distro, which Podman's restart unit and Tailscale
need. Add this to `/etc/wsl.conf`:

```ini
[boot]
systemd=true
```

Then run `wsl --shutdown` from PowerShell and open the distro again.
`systemctl is-system-running` should print `running` or `degraded`.

### Inside the distro

```sh
sudo apt update
sudo apt install podman pipx git curl jq
pipx install podman-compose==1.6.0
pipx ensurepath && exec bash -l
podman-compose --version          # 1.6.0
```

Do not use the apt `podman-compose` (1.0.6 on Ubuntu 24.04): it cannot read the
`!reset` tags in `compose.live.yml`, and the live deploy fails.

Install `uv` from its documentation (https://docs.astral.sh/uv/). Clone the
repository into your Linux home (`~/`), never under `/mnt/c`: Linux git keeps
LF line endings and file modes there, and the Windows file system is much
slower. From here, steps 1 to 6 of
[Local MVP host](#local-mvp-host-d141-d146d148) apply unchanged, Tailscale
included: install the Linux Tailscale inside the distro, not the Windows app.

`curl -s localhost:8080/health` also answers from Windows PowerShell, because
WSL2 forwards `localhost` to the distro.

### Start on boot

Windows starts the WSL VM only when something asks for it, and stops the
distro once no Windows process is attached to it. Keep linger and
`podman-restart.service` from step 3, and add a batch file to your Startup
folder that starts the distro at log-on and stays attached. It needs no admin
rights (a log-on scheduled task does). From PowerShell:

```powershell
$bat = "$env:LOCALAPPDATA\invoicebot-wsl.cmd"
@'
@echo off
timeout /t 30 /nobreak >nul
wsl.exe -d Ubuntu-24.04 --exec sleep infinity
'@ | Set-Content -Encoding ascii $bat
$lnk = (New-Object -ComObject WScript.Shell).CreateShortcut(
    "$([Environment]::GetFolderPath('Startup'))\invoicebot WSL.lnk")
$lnk.TargetPath = $bat
$lnk.WindowStyle = 7
$lnk.Save()
```

The 30 s wait lets the WSL service come up first. At log-on a blank
"invoicebot WSL" window opens (Windows Terminal ignores "minimized"): leave it
open, since closing it stops the bot. On a busy log-on Windows may run Startup
programs several minutes late; in the 9f trial the bot answered about 7
minutes after boot (`specs/spikes/windows.md`).

### Memory

The stack's limits (app `900m`, Postgres `300m`) fit inside WSL2's default of
half the host's RAM. Only on a machine with less than 4 GB, raise the VM's
share in `%UserProfile%\.wslconfig`:

```ini
[wsl2]
memory=2GB
```

## What the deploy does

1. Starts `postgres` and waits until it is healthy.
2. `pg_dump --exclude-table-data=kv` through `compose exec` into
   `BACKUP_DIR/pre-<tag>.sql.gz` (mode `600`). A failed dump aborts the deploy. When the tag is retried, the earlier
   file is kept as `pre-<tag>-<its time>.sql.gz`: the oldest of them is the one from before the tag's migration.
3. Runs `alembic upgrade head` in a one-off container of the **new** image.
4. Starts `app` with the new tag and recreates its container.
5. Polls `HEALTH_URL` every 2 s until 200 or `HEALTH_TIMEOUT_S`.
6. On success, writes the tag to `STATE_DIR/current_tag` atomically and exits 0.

## The store directory comes from the ops repo (D258, R-5.8)

`stores/` and `portals/` live in the private ops repo, not in this one. The host keeps a clone at
`$LIVE_ROOT/ops-repo`, made once with the `gh` login the host already has
(`gh repo clone makubexD/mk-invoice-bot-ops "$LIVE_ROOT/ops-repo"`). While that folder exists,
`deploy-live.sh` sets `DIRECTORY_DIR` to it, compose mounts it read-only at `/app/runtime-directory` and the app
reads the cards from there (`DIRECTORY_PATH`); `sunat_sol.yaml` is still read beside `config.yaml`. With no clone,
nothing changes: the bot reads the live config folder.

A card is changed in the ops repo only, by a pull request whose `Stores check` passes. The next deploy (or
`deploy-live.sh --config <file>`) brings it to the host, and it fails closed:

1. It refuses a clone that is not a git repository of its own, is not on `main`, has local changes (ignored files
   included), local commits or a symbolic link, and an ops repo commit that holds a symbolic link.
2. It fetches `origin/main` (with `gh`'s credential, for this command only) and resolves it to one commit.
3. It writes that commit's files to a temporary snapshot, as a checkout would, and the new image's
   `check_config.py --directory` must exit 0 over it.
4. Only after the migrations, just before the new app starts, the clone is fast-forwarded to that commit. If the
   app is not healthy, the clone goes back to where it was before the old image is started again.

A failure of steps 1-3 exits 1 before the backup and the migrations; the clone is where it was and the running app
keeps running. A successful deploy writes the ops repo commit it ran with to `$STATE_DIR/directory_commit`; a
hand rollback to an older image should also put the clone back (`git -C "$LIVE_ROOT/ops-repo" reset --keep <that commit's predecessor>`) if the older image rejects a newer card. Only one deploy runs at a time (`$STATE_DIR/deploy.lock`). An expired `gh` login stops a deploy the
same way: run `gh auth login`, or deploy with `DIRECTORY_OFFLINE=1`, which skips the fetch and checks the clone's
current commit (a re-deploy or a rollback needs no network).

The ops repo's `Stores check` pins a commit of this repo. After a deploy whose commit changes `config/`,
`scripts/check_config.py` or the checks it runs, open one pull request in the ops repo that moves only the `ref:`
of `stores-check.yml` to the deployed commit.

## Rollback (R-9.13)

On a health failure the script prints the last app logs, redeploys the tag stored
in `STATE_DIR/current_tag`, waits for its health, and exits 1.

What rollback **does**:

- restart the previous image against the migrated database;
- leave `current_tag` pointing at the last healthy tag.

What rollback **does not** do:

- let the previous image read an invoice saved with a newer field source: once a receipt has been confirmed by
  SUNAT (`source` `sunat`, D244), an image from before that cannot read it;
- run `alembic downgrade`: migrations follow expand/contract, so the previous
  image works on the new schema; there is no down migration;
- restore the pre-deploy database backup automatically. The dump is at
  `BACKUP_DIR/pre-<tag>.sql.gz` (after a retry, the oldest `pre-<tag>-<time>.sql.gz`) if a manual restore is ever needed (plain SQL: the steps are in
  [manual section 7](../docs/manual/host.md#7-restore-a-backup));
- rebuild or pull images. Both tags must already exist.

If no previous tag is recorded, the failure is reported and nothing is restarted.

### Go back to an older tag by hand

Once a newer migration has run, `deploy.sh <older tag>` (and `deploy-live.sh`) stops at `alembic upgrade head` with
`Can't locate revision`, and the running app is left as it is. This also holds after an automatic rollback. To start
the older image on the migrated database, skip the script (rehearsed on a throwaway stack with the live override file,
2026-12-15):

```sh
cd <repo checkout>                            # the -f paths are relative
LIVE_ROOT="${LIVE_ROOT:-$HOME/.local/share/invoicebot}"
podman image exists localhost/invoicebot-app:<old tag> && echo present   # a deploy keeps the running image and 4 others
# The ops repo clone, once it exists (D258); before that the app reads CONFIG_DIR.
[[ -d "$LIVE_ROOT/ops-repo" ]] && export DIRECTORY_DIR="$LIVE_ROOT/ops-repo"
APP_IMAGE=localhost/invoicebot-app:<old tag> CONFIG_DIR="$LIVE_ROOT/config" DB_SECRETS_DIR="$LIVE_ROOT/db" \
    podman compose -p invoicebot-live -f deploy/docker-compose.yml -f deploy/compose.live.yml \
    up -d --no-build --force-recreate app
curl -s --retry 30 --retry-delay 2 --retry-all-errors http://localhost:8080/health   # {"status":"ok","db":"ok"}
echo <old tag> > "$LIVE_ROOT/deploy/current_tag"
```

This is safe only while every migration since that tag is expand-only, as above. The next `deploy.sh` of a tag that
has the newer migrations works normally.

## Restore drill (R-9.11)

Run the drill before go-live and after every schema change. It decrypts one
nightly dump, restores it into an **empty** database and runs smoke queries: the
`invoices`, `outbox` and `gaps` tables must exist, and it prints
`invoices: <n>`.

Download the latest `db-<date>.dump.age` from the OneDrive backup folder, use
the age identity that matches the backup recipient (kept off the bot host and
never under `config/`, which the backup tars), and never target the live
database:

```sh
export PGHOST=localhost PGUSER=invoicebot PGPASSWORD=invoicebot   # the dev Postgres
createdb invoicebot_drill
RESTORE_DATABASE_URL="postgresql://invoicebot:invoicebot@localhost:5432/invoicebot_drill" \
    ./scripts/restore_drill.sh ~/age-backup-identity.txt /path/to/db-2026-11-16.dump.age
```

So that it needs no age CLI (CI has none), the script
decrypts with `pyrage` inside the repository's `uv` environment: it reads the
`AGE-SECRET-KEY-` line of the identity file and clears the plaintext dump on
exit. It needs `psql` and `pg_restore`. The drill refuses a target that already
has an `invoices` table, never echoes the database URL, and fails on any restore
error other than the `transaction_timeout` setting that a `pg_restore` newer
than the Postgres 16 server always adds.

Record each run:

| Date             | Dump                                                      | Result                                                                                                                                                                                                                                                                                                                                                                             |
| ---------------- | --------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| _before go-live_ |                                                           |                                                                                                                                                                                                                                                                                                                                                                                    |
| 2026-11-18       | none                                                      | Skipped: no backup can run yet. The live host has no Microsoft sign-in (`tokens/personal.msal.age` is missing), so there is no OneDrive target, and `ops.backup.age_recipient` is still the placeholder, with no off-host `age` key pair. Rerun once both exist.                                                                                                                   |
| 2026-11-18       | `db-2026-11-18.dump.age` (44 KB, first live backup)       | Pass: restored into an empty `invoicebot_drill` on the dev Postgres, `invoices: 0`. It found that the Microsoft token lookup never matched a real sign-in (fixed the same day).                                                                                                                                                                                                    |
| 2026-12-09       | `db-2026-12-09.dump.age` (throwaway DB at migration 0053) | Pass: drill restored into an empty database, `invoices: 0`, 98 tables as in the source, `alembic_version` 0053; a second run refused the non-empty target. Also restored with `pg_restore --no-owner` (one expected `transaction_timeout` error) and the plain `pre-<tag>.sql.gz` through `psql`.                                                                                  |
| 2026-12-09       | `db-2026-12-09.dump.age` (throwaway DB at migration 0055) | Pass: `invoices: 0`, 100 tables as in the source, a second run refused the target. Also failed-deploy rollback, manual rollback and a `pre-<tag>` restore.                                                                                                                                                                                                                         |
| 2026-12-14       | `db-2026-12-14.dump.age` (throwaway DB at migration 0056) | Pass: `invoices: 0`, 101 tables as in the source, `kv` and `padron` empty, a second run refused                                                                                                                                                                                                                                                                                    |
| 2026-12-15       | `db-2026-12-15.dump.age` (throwaway DB at migration 0063) | Pass: `invoices: 0`, 104 tables as in the source, `alembic_version` 0063, a second run refused. Also the runbook's plain `pg_restore`, the live-style restore through the app image's `pg_restore` and `psql` with the swap, forward migration and undo, a failed-health deploy (rolled back), `deploy.sh <older tag>` (aborted, exit 1) and the by-hand start of the older image. |
| 2026-12-15       | `db-2026-12-15.dump.age` (throwaway DB at migration 0065) | Pass: `invoices: 0`, 104 tables as in the source, `alembic_version` 0065, a second run refused. `tests/deploy/test_deploy.sh` could not run: the live app holds port 8080 (see Local checks). The rollback steps were not repeated; no deploy script changed since the 0063 rehearsal except the trial stack's password file.                                                      |

## Learned link files in the ops repo (D255, R-5.11)

Every approved learned link and every veto is also kept as a file in the ops
repo (`gaps.github.repo` of the live config), `learned_links/<ruc>.json`, so
that a lost database can be rebuilt from the files. The bot only opens an issue
with the label `learned-link`. A workflow in the ops repo validates the issue
again, opens a pull request and merges it when nothing is in doubt. The
database stays the home of a link: the bot never reads the files.

A link can arrive with one proof: one the bot wrote whole is approved at its
first receipt (D256), and its issue is opened then. Any other link still
arrives after two.

### Install the ops repo workflow

`deploy/ops-repo/` is the source of what runs in the ops repo: two workflows,
two scripts and the README. Install it before the bot is deployed, because an issue opened
before the workflow exists never runs.

1. Copy `deploy/ops-repo/` to the ops repo's root by pull request, and merge
   it. Do it again after any change to those files here. From this repo, with a
   clone of the ops repo on a new branch:

   ```sh
   git archive HEAD:deploy/ops-repo | tar -x -C <clone of the ops repo>
   ```

   The ops repo must already hold `stores/` and `portals/`, added by an earlier
   pull request of their own (R-11.6). It writes `.github/workflows/learned-link.yml`,
   `.github/workflows/stores-check.yml`, `scripts/learned_link_pr.py`,
   `scripts/learned_link_run.py` and `README.md`. It replaces the ops repo's
   README with this one.

2. Create the three labels. `invalid` is one of GitHub's default labels, and
   `--force` lets the command pass when a label is already there:

   ```sh
   for name in learned-link needs-owner invalid; do
       gh label create "$name" --force -R <ops repo>
   done
   ```

3. Set the repo variable `LEARNED_LINK_BOT` to the login of the bot's App. Its
   value is what the first command prints, and it ends in `[bot]`:

   ```sh
   gh api repos/<ops repo>/issues/<a gap issue's number> --jq .user.login
   gh variable set LEARNED_LINK_BOT -R <ops repo> --body '<that login>'
   ```

   The name `gh issue list` shows is another one. A wrong value, like an unset
   one, skips every issue without a sign: no comment and no label, only a
   skipped job in the Actions tab.

4. In the ops repo's settings, under Actions, General, Workflow permissions,
   turn on "Allow GitHub Actions to create and approve pull requests". Without
   it the workflow cannot open a pull request.
5. Under General, Pull Requests, "Allow squash merging" must be on. The
   workflow merges by squash only.

### What the labels ask

An issue that closes by itself asks nothing: its comment says what was done.

**`needs-owner`** has three reasons, and the pull request's comment says which.

1. **An issuer's link changed** ("holds another link, so nothing merges by
   itself"). The bot already uses the new link, and the pull request only
   decides what the copy says. Merge it to file the new link. Close it, and its
   issue, to keep the old one in the file. There is at most one per issuer.
   When the comment says the old file does not validate, look at the file's
   history first (`git log -p -- learned_links/<ruc>.json`): if it was a veto,
   close.
2. **A merge failed with nothing in doubt** ("Nothing is in doubt: the merge
   failed"). Re-run the job from the Actions tab, or merge the pull request. Do
   not close it.
3. **The run failed before the change was filed** ("The run failed before this
   change was filed"). The comment is on the issue when there is no pull
   request. Re-run the job. The run's log names the command that failed and
   why.

Never close a pull request whose title ends in `rejected`: that is the owner's
veto, and while it is open every approved link of its issuer is closed unfiled.
Merge it.

A `needs-owner` pull request that shows a conflict: re-run its job.

**`invalid`** is on an issue: the bot sent something the rules refuse. The
comment copies nothing from the body, so read the issue's body against
`scripts/learned_link_pr.py`.

A veto is final in the files: over a vetoed file every other issue of its
issuer is closed with "the veto stands". To lift one, delete the file and the
database row by hand.

### A veto that was not filed

A veto pressed before D255 was deployed or while GitHub was off, or one whose
issue was lost, has no file. A veto never changes again, so nothing files it
later. Write `learned_links/<ruc>.json` in the ops repo by hand, by pull
request. This is the whole file, here for the synthetic issuer `20000000001`:

```json
{
  "changed_at": "2026-12-25T15:00:00.000000Z",
  "format": 1,
  "last_receipt": null,
  "proofs": 0,
  "ruc": "20000000001",
  "state": "rejected",
  "template": null
}
```

The keys are sorted, the indent is 2 spaces and the file ends with one newline.
`changed_at` is now, in UTC, in exactly this form (six decimals, then `Z`):
`date -u +%Y-%m-%dT%H:%M:%S.000000Z` prints it. The real RUC goes only in the
ops repo's file and its name, never in this repo.

### Rebuild the learned links

After a lost or corrupted database, restore the nightly dump first. Then,
before the next receipt arrives, load the files into the live app:

```sh
gh repo clone <ops repo> <clone>
podman exec invoicebot-live-app-1 rm -rf /tmp/learned_links   # a leftover copy would be loaded in place of the new one
podman cp <clone>/learned_links invoicebot-live-app-1:/tmp/learned_links
podman exec invoicebot-live-app-1 invoicebot learned-links-load /tmp/learned_links
```

Read the counts it prints:

- `loaded`: issuers the dump lacked, inserted from their files.
- `already there`: rows that say what their file says.
- `vetoed from its file`: rows the file's veto was applied over. A veto is the
  owner's own answer, so it wins over any row.
- `invalid`: files that were refused, each named. The other files are still
  loaded, and the command exits 1. It also exits 1 for a folder with no file.
- `kept, not as in its file:` names the issuers whose row was kept although its
  file says another state or another link.

For each issuer under `kept, not as in its file`, read its row before anything
else:

```sql
SELECT state, template FROM learned_links WHERE ruc_emisor = <ruc>;
```

- **The row is `rejected` and the file is not.** Never delete this row: it is
  the owner's veto, and the veto was not filed. Deleting it would restore the
  link the owner refused. Write the veto's file by hand (the section above).
- **The row is `worked` with the file's link, or the query or a format changed.** Nothing to do: the link is learned again
  from the issuer's next receipt (D254).
- **Another base, or another value kept as read.** Delete the row
  (`DELETE FROM learned_links WHERE ruc_emisor = <ruc>`) and run the command
  again to take the file's link.

Then delete the copy and the clone:

```sh
podman exec invoicebot-live-app-1 rm -r /tmp/learned_links
rm -rf <clone>
```

## Uptime check (R-9.14)

`/health` runs `SELECT 1` and answers `200 {"status": "ok", "db": "ok"}`; when
Postgres is unreachable it answers `503 {"status": "degraded", "db": "down"}`, and when the
self-check, the daily runner or the outbox sender keeps restarting (three ends within an hour)
`503 {"status": "degraded", "db": "ok"}`, without the task name; an admin reads it with `/salud` in the chat.
It also answers 503 when startup failed closed (a channel problem, or SUNAT validation without its secrets): no
chat is mounted, so read the reason in the app's log. A periodic task that keeps failing never changes `/health`.
Point an external uptime monitor (any free service) at the public tunnel URL's
`/health` and alert on any non-200. On the local MVP host that URL is
`https://<machine>.<tailnet>.ts.net/health` (D146).

## Postgres down: the webhook answers 503 (R-9.15)

If Postgres is unreachable, the webhook returns 503 without acknowledging the
delivery. Meta (and Telegram) retry, so no message is lost while the outage is
shorter than their retry window. Leave the endpoint enabled: answering 200
during an outage makes Meta treat the delivery as accepted and drop it. After
Postgres is back, a redelivery is stored once.

## WhatsApp channel

The app serves `/health` only until `CONFIG_DIR` holds both `config.yaml` and
`secrets.age`. With both present it mounts `/webhook/whatsapp` and starts the job
worker and the outbox sender. Downloaded media goes to the `appdata` volume at
`/data`.

The channel needs four secrets in the encrypted file (never in the environment
or `.env`; startup refuses secret-looking variables, R-9.9):

| Key                     | What it is                                                                                                                                   |
| ----------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `whatsapp_token`        | Graph API access token of the business number                                                                                                |
| `whatsapp_app_secret`   | Meta app secret, used to check `X-Hub-Signature-256`                                                                                         |
| `whatsapp_verify_token` | Generate with `openssl rand -hex 32`; Meta echoes it in the handshake                                                                        |
| `sender_hash_key`       | Generate with `openssl rand -hex 32`; keys the hash under which unknown senders are logged (R-9.12). Changing it changes every logged digest |

If any of them is missing the webhook is not mounted and one error is logged.

Encrypt the file with `age` and keep its identity beside it as
`age-identity.txt` (the Compose defaults; change `SECRETS_PATH` or
`AGE_IDENTITY_PATH` to move them):

```sh
age-keygen -o config/age-identity.txt
chmod 600 config/age-identity.txt
age -r "$(age-keygen -y config/age-identity.txt)" -o config/secrets.age secrets.yaml
shred -u secrets.yaml
```

### Local trials through a Cloudflare quick tunnel (D31)

Meta needs a public HTTPS URL. For a local trial, a quick tunnel gives one with
no account and no open port:

```sh
cloudflared tunnel --url http://localhost:8080
```

It prints a `https://<random>.trycloudflare.com` URL. Register it with
`invoicebot whatsapp webhook --url <that URL>/webhook/whatsapp`, which also
subscribes the `messages` field. The URL changes every time the tunnel restarts.
On the local MVP host the webhook watch re-points it (§ 5, D237); elsewhere run
the command again.

## Laptop agent

The agent sends `laptop_outlook` jobs through Outlook classic on the owner's
laptop and mirrors invoice folders into the work OneDrive (R-7.14). **Outlook
classic is required**: the new Outlook for Windows has no COM automation, so the
agent cannot send (S0.11).

Copy to the laptop, for example into `C:\invoicebot`:

- `scripts/laptop_agent.ps1`;
- the key file, holding only the `laptop_agent_key` value read from
  `config/secrets.age` with `scripts/secrets_edit.py`;
- the allowlist file, one address per line. Its only entry is HR's address,
  `rrhh@example.com`; blank lines and lines starting with `#` are ignored.

Run it once by hand with `-DryRun`; it logs what it would send or copy and
changes nothing else:

```powershell
pwsh.exe -NoProfile -File C:\invoicebot\laptop_agent.ps1 `
    -OneDriveRoot "$env:USERPROFILE\OneDrive" `
    -WorkRoot "$env:USERPROFILE\OneDrive - Trabajo" `
    -KeyFile C:\invoicebot\laptop-agent.key `
    -AllowlistFile C:\invoicebot\allowlist.txt `
    -DryRun
```

Then schedule it every 5 minutes. The task runs as the signed-in user, in that
user's session, so Outlook classic is available:

```powershell
$agentScript = 'C:\invoicebot\laptop_agent.ps1'
$arguments = @(
    '-NoProfile'
    '-ExecutionPolicy Bypass'
    "-File `"$agentScript`""
    "-OneDriveRoot `"$env:USERPROFILE\OneDrive`""
    "-WorkRoot `"$env:USERPROFILE\OneDrive - Trabajo`""
    "-KeyFile `"C:\invoicebot\laptop-agent.key`""
    "-AllowlistFile `"C:\invoicebot\allowlist.txt`""
) -join ' '
$action = New-ScheduledTaskAction -Execute 'pwsh.exe' -Argument $arguments
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 5)
Register-ScheduledTask -TaskName 'InvoiceBotLaptopAgent' -Action $action -Trigger $trigger -RunLevel Limited
```

The log is `agent.log` beside the script (`C:\invoicebot\agent.log`; it holds folder names, so it stays off OneDrive): it appends every run, including the reason a
job was refused. `sent-jobs.txt` sits beside the script
(`C:\invoicebot\sent-jobs.txt`, one sent job id per line); an id is written
before Outlook sends, so a crash cannot send a job twice. Receipts go to the
personal OneDrive `_outbox/receipts/`, where the bot reads them and completes
the batch. The bot warns once when a job stays in `_outbox/` for 4 hours
(BR-D12) and when a receipt is overdue by 24 hours (D109).

## Outlook rule for `inbox_rule`

The bot sends from its own Outlook.com mailbox to the owner's work address. On
the work mailbox, create one rule in Outlook:

- **from** the bot's mailbox;
- **subject starts with** `Support release`;
- **forward to** HR (`rrhh@example.com`).

The bot cannot see the forward (auto-forwards don't appear in Sent Items, and
Microsoft 365 usually blocks forwarding to outside addresses), so the rule is
trusted (D67). The batch is `sent` when Graph accepts the bot's email, and the
completion message carries a **[No llegó]** button (BR-D13).

The rule depends on S0.11 tests (1) and (2): a test mail from the bot's mailbox
is forwarded to an internal address, and the same mail with three attachments
lands in the Inbox, not Junk.

## Config-only mode

The app reloads its config on `SIGHUP`, so a config change does not need a new
image. A valid candidate restarts the process, and the container's restart
policy brings it back on the new config; an invalid one is refused, the old
config keeps running and the admins get BR-O05 (D155):

```sh
./deploy/deploy.sh --config /path/to/candidate.yaml
```

The candidate is validated with `scripts/check_config.py` inside the currently
deployed image (read-only mount), beside
copies of `CONFIG_DIR`'s `stores/`, `portals/` and `sunat_sol.yaml`; no secret is copied. If it is invalid the script exits 1 and leaves
`CONFIG_DIR/config.yaml` untouched. If it is valid, the file is copied into place
atomically (temp file + `mv`) and the running app container gets `SIGHUP`; the
script exits 0.

## Podman on SELinux hosts

Rootless Podman on an SELinux host (Fedora, RHEL and derivatives) labels bind
mounts so the container cannot read them unless asked to relabel. Add `:Z` to the
bind mount in `deploy/docker-compose.yml`:

```yaml
volumes:
  - ${CONFIG_DIR:-../config}:/app/runtime-config:ro,Z
```

The `--config` validation mount inside `deploy.sh` has the same limitation; use a
non-SELinux host or add the label there if your setup requires it. Also remember
that Podman needs `podman-compose` installed — `podman compose` delegates to it.
