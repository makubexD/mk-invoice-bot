# Runbook

Short procedures for the live host (S12.5). The host layout, deploys, rollback and the uptime check are in
[`deploy/README.md`](../deploy/README.md); this page links there instead of repeating it.

Every procedure runs from the repo checkout on the live host. Two shell variables are used throughout:

```sh
LIVE_ROOT="$HOME/.local/share/invoicebot"
APP=$(podman ps -q --filter label=com.docker.compose.project=invoicebot-live \
    --filter label=com.docker.compose.service=app)
```

**Reload** means `./deploy/deploy-live.sh --config "$LIVE_ROOT/config/config.yaml"`. It checks the config, installs
it and sends `SIGHUP`. The app then loads the whole config again: `config.yaml`, `stores/`, `portals/` and the
secrets. A bad config is refused: the app keeps running on the old one and the admins get BR-O05 with the reason. A
good one restarts the app on the new config (D155). Every start rechecks the open gaps (D156, D157).

## 1. Re-authorize Google and Microsoft

The bot asks for this with BR-D01: a revoked or expired token parks the invoice in `PENDING_AUTH`.

**Microsoft** (device code, runs inside the live app):

1. `podman exec -it "$APP" invoicebot auth-microsoft --account personal`
2. Open the URL it prints, enter the code and sign in with the owner's account.
3. An account an `smtp` mailer uses (D205, the live flow B) then prints "a second code adds sending through SMTP"
   and a second URL and code: sign in again with the same account. Both codes are needed once; a failed second one
   exits 1 and resumes nothing.
4. The command moves every `PENDING_AUTH` invoice back to `DELIVERING` and prints how many.

**Google** (loopback sign-in, which the container cannot receive; recipe from `specs/spikes/host.md`):

1. Make a staging dir: `mkdir -m 700 /tmp/gauth`.
2. On the host, point the CLI at the live config (its defaults are the container's paths) and the dev database (the
   live one has no published port; it is used only for the resume query):

   ```sh
   export CONFIG_PATH="$LIVE_ROOT/config/config.yaml" SECRETS_PATH="$LIVE_ROOT/config/secrets.age" \
       AGE_IDENTITY_PATH="$LIVE_ROOT/config/age-identity.txt" DATA_DIR=/tmp/gauth \
       DATABASE_URL=postgresql://invoicebot:invoicebot@127.0.0.1:5432/invoicebot
   uv run invoicebot auth-google --account owner   # then --account invoices_a
   ```

   Approve every scope checkbox: an unticked scope is refused. The sign-in asks for the permissions of the modules
   that are on and the "Datos" it can see; it reads them from that `DATABASE_URL` (the dev database), so a choice made
   in live `/admin` is not seen. For the company mail, put `mail.account` in the live `erp.yaml` before signing in.

3. Copy the tokens into the live app, then restart it:

   ```sh
   podman cp /tmp/gauth/tokens/. "$APP":/data/tokens/
   podman exec -u 0 "$APP" sh -c 'chown bot /data/tokens/*.google.age && chmod 600 /data/tokens/*.google.age'
   podman restart -t 90 "$APP"
   rm -rf /tmp/gauth
   ```

4. Shortcut: this recipe does not resume live invoices parked in `PENDING_AUTH`, because the host cannot reach the
   live database. Check with `/estado`, and resend any that are still waiting.

### The daily Google token check (R-6.7, BR-D28)

Once a day, at the digest time, the bot refreshes the token of every Google account in the config. It calls only
Google's token endpoint: no Drive or Gmail request, nothing billed.

- **A refusal** (`invalid_grant`, revoked or expired) sends the admins one chat message with
  the account; follow the **Google** recipe above (an account consented with `--catalog-load` must be re-authorized with it, or its read scopes are dropped; steps for the catalog and bank accounts are in their own sections). It does not repeat while the account stays broken;
  after you re-authorize, the next daily check that succeeds clears the mark (up to a day later) and arms the message
  again. There is no command to run the check sooner.
- **An account with no token file** was never signed in: it is not checked and nothing is said.
- **A check Google did not answer** (5xx, no network) or refused for another reason (a wrong client secret) says
  nothing and stamps nothing; the log line `Google token check of <account> was inconclusive` names the account.
- **On the card:** `/admin` → Módulos → a module → Datos shows the module's Google account as "puesto · Google bien el
  dd-mm" (last good check) or "puesto · Google: reautorizar".

## 2. Add a portal and a store

Use this for a gap issue of kind `PORTAL_MISSING`, or for a new issuer.

1. In the repo, add `config/stores/<ruc>.yaml` and, for a new portal, `config/portals/<key>.yaml` with
   `status: active`. Start from an existing file.
2. Run `uv run python scripts/check_config.py` (what CI runs; it reads the repo's `config/example.yaml`, `config/stores` and
   `config/portals`). It must exit 0.
3. Open a PR. CI runs the same check with `--pr` and blocks a portal that is not `active`.
4. After the merge, copy the two files to `$LIVE_ROOT/config/stores/` and `$LIVE_ROOT/config/portals/` (mode
   `0644`), then **reload**.
5. What happens next: on the restart, each `PORTAL_MISSING` gap whose RUC now has an `active` portal is fixed. Its
   invoices go back to `FETCHING_DOCS`, and each sender gets BR-F12. Once an invoice gets past the fetch, the gap
   closes and its GitHub issue is commented and closed. If the fetch fails again, the gap goes back to `reported`,
   without a second issue.

### A portal with an image captcha (D209)

The sender reads the captcha; the bot never guesses it. In the portal file:

```yaml
captcha:
  image: "img[src*='CaptchaImage.axd']" # the captcha picture
  input: "#ctl00_bodyContentPlace_txtCaptcha" # the box its text is typed into
  solver: [user]
```

1. Find the two selectors in the browser's inspector on the consult form: `image` is the `<img>` (or element) that
   shows the captcha, `input` the text box beside it. Prefer a stable id or a `src` fragment over a position.
2. Measure how long the site keeps a captcha valid: open the form, wait, then submit a right answer (the PEBSA spike
   in `specs/spikes/portal-guide.md` found 180 to 240 s). `retrieval.captcha.ask_user_timeout_s` in `config.yaml` must
   stay below that, with margin for the replay (150 s for PEBSA). It is one setting for every portal, so the shortest
   captcha life wins. Write the measured value in the portal file as `captcha.life_s` (at least 30; PEBSA has 180):
   `check_config.py` fails when an active portal's `life_s` is not longer than `ask_user_timeout_s`.
3. What the sender sees: the captcha picture with BR-F18, and a reply with the text resumes the search. A malformed answer
   gets `BR-F20_shape` and may answer again; a rejected one gets BR-F20 and a new picture, up to `ask_user_tries` asks
   in the round, after which the chain moves to the next fetcher. No answer within
   `ask_user_timeout_s` gives BR-F05 and the next fetcher. An answer after that gets BR-F19.

### A portal that asks for the buyer, or serves a zipped XML (D218)

A form that requires the buyer's document takes `{num_doc_adq}` in a field, and `{doc_adq_label}` for its type: map
each SUNAT document type to the site's option text in `doc_adq_labels: { "6": "RUC", "1": "DNI" }`, as `tipo_labels`
does for the tipo (`config/portals/apisunat.yaml`). An invoice without a buyer, or with a type the map lacks, fails
that portal's fetch as a technical failure. An XML download that comes as a zip needs no setting: the helper opens
it, takes its one `.xml` entry within the XML size limit and the zip limits, and rejects anything else.

## 3. Install or replace the Excel template (D86, R-7.10)

Use this for a gap issue of kind `TEMPLATE_INVALID`, or when the reimbursement form changes. The template is the
owner's own file: it never goes in git (D86).

1. Build a blank template from a filled form: clear the values of the cells the `excel_template` sink writes
   (`cells:` in `config.yaml`) and the cached values of the formulas that read them. Keep the formulas, styles and
   labels. The sheet name must match the sink's `sheet`, and the file must have no macros.
2. Copy it into the live `appdata` volume:

   ```sh
   VOL=$(podman volume inspect invoicebot-live_appdata --format '{{.Mountpoint}}')
   podman unshare sh -c "mkdir -p '$VOL/templates' && cp reembolsos.xlsx '$VOL/templates/' \
       && chown -R 10001:10001 '$VOL/templates' && chmod 0640 '$VOL/templates/reembolsos.xlsx'"
   podman exec "$APP" test -r /data/templates/reembolsos.xlsx && echo readable
   ```

3. Put the output of `sha256sum reembolsos.xlsx` in the sink's `template_sha256` in
   `$LIVE_ROOT/config/config.yaml`, then **reload**.
4. What happens next: on the restart, the `TEMPLATE_INVALID` gap for that sink is fixed because its entry changed, and
   each invoice it parked goes back to delivery (D157). A template whose hash does not match parks them again with
   BR-D02.

## 4. Set a portal to `broken`

Use this when a portal's site changed and every fetch fails.

1. Set `status: broken` in `$LIVE_ROOT/config/portals/<key>.yaml`, then **reload**. The bot stops calling that
   portal (`PORTAL_INACTIVE`), and its invoices go to the next fetcher or to `MANUAL_REQUIRED`.
2. Don't commit the change to the repo: a PR that sets a portal to `broken` fails CI on purpose (R-11.6).
3. To fix it, update the portal's file in a PR, set it back to `active`, copy it to `$LIVE_ROOT/config/portals/`
   and **reload**. A `PORTAL_BROKEN` gap is fixed only when the portal is `active` and its entry changed (D157).

## 5. Rotate secrets and the GitHub App key

1. Edit the age store. It decrypts to a private temp file and re-encrypts on save. The identity file belongs to the
   container's user, so the edit runs inside `podman unshare`, and the store goes back to mode 644 afterwards (the
   container reads it through that bit):

   ```sh
   podman unshare "$(command -v uv)" run python scripts/secrets_edit.py "$LIVE_ROOT/config/secrets.age" \
       --identity "$LIVE_ROOT/config/age-identity.txt"
   chmod 644 "$LIVE_ROOT/config/secrets.age"
   ```

   A Telegram token copied from BotFather can pick up a space where its message wraps: the token never has one.

2. Type each new value yourself. Never paste one into a chat.
3. **Reload.** Secrets are read again on the restart.
4. **GitHub App key:** in the App's settings, generate a new private key and put the whole PEM in
   `github_app_private_key` (steps 1–3). Delete the old key in GitHub only after the next daily GitHub App check
   passes (it runs at `gaps.digest_at`).
5. For a channel token (WhatsApp or Telegram), first rotate it with the provider, then update the store and reload.
   Telegram also needs §11 step 7, and so does a new `telegram_webhook_secret`: until `setWebhook` runs again,
   every update is refused with 401 and lost.

## 6. Handle a gap issue

The bot opens one issue per gap in the ops repo and sends a daily digest. `/gaps` in chat lists the open ones.

1. Read the issue's kind and subject.
2. Fix it by kind:
   - `PORTAL_MISSING`: [section 2](#2-add-a-portal-and-a-store).
   - `PORTAL_BROKEN`: [section 4](#4-set-a-portal-to-broken).
   - `TEMPLATE_INVALID`: [section 3](#3-install-or-replace-the-excel-template-d86-r-710).
   - `PARSER_MISS` and `UNROUTED_BUYER`: these never resume on their own. Fix the parsing rules or the routing
     rules, then handle the parked invoices by hand.
3. A fix you don't want to make: send `/gap ignorar <id>` in chat. The bot stops reporting that gap.

## 7. Restore a backup

1. Download the latest `db-<date>.dump.age` from the OneDrive backup folder. The matching age identity is kept off
   the bot host.
2. First prove the dump restores: run the [restore drill](../deploy/README.md#restore-drill-r-911) into an empty
   database on the **dev** Postgres. Record the run in its table.
3. A restore into the live database is not scripted. If it is ever needed, stop the live app first. The drill deletes
   its plaintext, so decrypt the dump again (rehearsed on dev 2026-12-09, the `age` CLI works as well as `pyrage`):

   ```sh
   age -d -i ~/age-backup-identity.txt -o /tmp/db.dump /path/to/db-<date>.dump.age
   createdb -U invoicebot invoicebot_new   # empty; the live one is replaced only after this checks out
   pg_restore --no-owner -U invoicebot -d invoicebot_new /tmp/db.dump
   shred -u /tmp/db.dump
   ```

   As written, these commands reach the **dev** Postgres on `localhost:5432` (the live one publishes no port, §1):
   that is the rehearsal. For the live database run `createdb`, `pg_restore` (dump on stdin: `podman exec -i` and no file
   argument, e.g. `podman exec -i "$PG" pg_restore --no-owner -U invoicebot -d invoicebot_new < /tmp/db.dump`) and `psql` inside the live Postgres container with `podman exec -i "$PG" ...` (`$PG` is set in §10; or look for it with `podman ps`).

   `pg_restore` newer than the server prints one `transaction_timeout` error and exits 1; that is the only error to
   expect. Check `SELECT version_num FROM alembic_version`, then move the live database aside, rename
   `invoicebot_new` to `invoicebot` and run `./deploy/deploy-live.sh <current tag>`.

4. A nightly dump leaves out the data of `kv` and `padron` (D119). After a restore the padrón is empty until
   section 9 has run, and the `kv` flags (for example the Perunio skip flag) start over.
5. The pre-deploy dump `pre-<tag>.sql.gz` (see [deploy/README.md](../deploy/README.md#what-the-deploy-does)) is plain
   SQL, not a custom archive, so `pg_restore` cannot read it. Into an empty database:
   `gunzip -c pre-<tag>.sql.gz | psql -U invoicebot -v ON_ERROR_STOP=1 -d invoicebot_new`. It holds the data from just
   before that deploy's migration, so it is newer than the nightly dump and includes the `padron` rows.

### 7b. Get one table or one record back from a dump (R-C27)

For a catalog record the chat's "Historial" is the first thing to try; this is for what it cannot undo (a table
damaged, or a change older than the history). Nothing here touches the live database.

1. Pick the dump from before the damage: `rclone lsf onedrive:Backups/mk-invoice-bot`. The nightly `db-<date>.dump.age`
   files are never deleted by the bot (no pruning in `ops/backup.py`), so every night that ran is still there.
   A night the host was off has no file.
2. Restore it into a scratch database on the **dev** Postgres, never the live one. The drill decrypts it and
   restores all of it:

   ```sh
   createdb -U invoicebot invoicebot_scratch
   RESTORE_DATABASE_URL="postgresql://invoicebot:invoicebot@localhost:5432/invoicebot_scratch" \
       ./scripts/restore_drill.sh ~/age-backup-identity.txt /path/to/db-<date>.dump.age
   ```

3. Look at the record in the scratch copy: `psql invoicebot_scratch -c "SELECT * FROM catalog_parties WHERE id = 12"`.
   A catalog record's states are also in `catalog_versions` (its `after` column holds the whole record, with its
   contacts and branches), so the version you want can be read from there.
4. Bring it back with a plain `INSERT` or `UPDATE` on the live database, copying the values you read. For a
   few rows, `psql invoicebot_scratch -c "\\copy (SELECT ...) TO 'rows.csv' CSV"` and load them into a scratch
   table on live first, then move them in one transaction. Run the `psql` for live as `podman exec -i "$PG" psql ...` (the live Postgres publishes no host port; load a CSV with `\copy <table> FROM STDIN CSV` and `< rows.csv`, since the container cannot read host paths). Never restore over a live table, never `--clean` on live.
   A hand fix writes no audit row and no version: afterwards make one small edit of the record in the chat, so its
   history has the state. A run of the previous image against the new schema also writes changes with no version.
5. Drop the scratch copy: `dropdb -U invoicebot invoicebot_scratch`.

### 7c. Go back to the previous image after a deploy that passed its health check

`deploy.sh` rolls back by itself only when the new image fails its health check. When a bad release shows later, go
back by hand. **Do not run `./deploy/deploy-live.sh <old tag>`**: it runs `alembic upgrade head` with the old image,
and the old image does not know the newer revision. Rehearsed on a throwaway database 2026-12-09: the image from
before migration `0053` printed `FAILED: Can't locate revision identified by '0053'` and exited 255, so the deploy
aborts before the app is touched. Start the old image directly, with no migration step (the schema stays as it is;
migrations are expand only, so the old image runs on it):

```sh
eval "$(./deploy/deploy-live.sh --print-env | sed 's/^/export /')"
APP_IMAGE=localhost/invoicebot-app:<old tag> podman compose -p "$COMPOSE_PROJECT" \
    -f deploy/docker-compose.yml -f "$COMPOSE_OVERRIDE" up -d --no-build --force-recreate app
echo <old tag> > "$STATE_DIR/current_tag"
```

The old tag must still be in `podman images` (a deploy keeps the running image and four others). Check `/health`,
then read the notes for the migrations in between: an older image can refuse a new setting or fail on new columns
(see the notes on migration `0033` and on unknown settings further down). Restoring the database (§7) is the last resort, not part of a
rollback.

## 8. Postgres is down

1. `/health` answers 503 `{"db": "down"}`, and the uptime monitor alerts.
2. The webhook answers 503 too, so Meta keeps retrying. Leave the webhook on: a 200 would drop the message (R-9.15,
   [details](../deploy/README.md#postgres-down-the-webhook-answers-503-r-915)).
3. Check the database: `podman ps --filter label=com.docker.compose.project=invoicebot-live`, and
   `podman logs <postgres id>`.
4. Start it again: `podman start <postgres id>`. If the app is unhealthy after that, run `podman restart -t 90 "$APP"`.
5. Messages Meta retried in the meantime are stored once. Jobs that were running are picked up again after their
   lease expires.

## 9. Refresh the padrón by hand

The app refreshes it weekly, at `sunat.padron.refresh_cron`. A failed refresh shows up as a `padron refresh failed`
warning in the logs, with its reason.

The import keeps the RUC file's address columns and records its load time; `--download` and
`import_padron.py <zip>` both do. Only the RUC file is downloaded: the anexo file is not needed (E-D059). After the
first deploy with the SUNAT adapter, run `--download` once: until a RUC file is loaded with its load time, every RUC
lookup answers "SUNAT no responde" and new suppliers are saved unverified.

Do not deploy during a padrón refresh: an old image's swap after the migration leaves `padron` without its address
columns until the next refresh.

**Before the first refresh with address columns, check the host's free disk** (`df -h` on the Postgres volume). The
RUC file is 1.6 GB unzipped, the table grows by its address columns, and the refresh builds a full staging copy
before the swap, so leave at least twice the current `padron` table size free:

```sh
podman exec "$PG" psql -U invoicebot invoicebot \
    -c "SELECT pg_size_pretty(pg_total_relation_size('padron'))"
```

(`$PG` is the Postgres container, as in §20.)

1. `podman exec "$APP" python scripts/import_padron.py --download`
2. It prints `rows: <n> skipped: <m>`. `error: padron refresh failed: size` means the ZIP is bigger than
   `sunat.padron.max_mb`. `status` means SUNAT did not answer 200.
3. For a ZIP you downloaded yourself, copy it in with `podman cp`, then run
   `podman exec "$APP" python scripts/import_padron.py /data/<file>.zip`.

## 10. Rehearse without WhatsApp (D165)

While Meta verification is pending, the dev-only `console` channel runs the same intake as the webhook. Its replies
stay in the outbox and are never sent anywhere. Config load refuses it with `env: production`.

1. Enable it: add `- { kind: console, profile: <owner profile> }` under `channels` in the live config, then
   **reload**.
2. Send a file. Its bytes come from stdin, and the extension picks the kind (`.jpg`, `.jpeg`, `.png`, `.pdf`,
   `.xml`):

   ```sh
   podman exec -i "$APP" invoicebot rehearse send --name f.jpg < f.jpg
   ```

   It prints `intake: <result>` and the invoice id. A text or command: `rehearse send --text "/ayuda"`.

3. Read the bot's replies. The last line is `next: --after <id>`; pass it back to see only newer rows:

   ```sh
   podman exec "$APP" invoicebot rehearse replies --after <id>
   ```

   A reply with buttons lists them as `[<id>] <title>`.

4. Press a button: `podman exec "$APP" invoicebot rehearse send --button <id>`.
5. Quote a reply: `podman exec -i "$APP" invoicebot rehearse send --reply-to <id> --name f.pdf < f.pdf`, with the
   `#<id>` of the bot's message about that invoice; wait until `rehearse replies` shows it `sent`.
6. When 9d2 `live-chat` starts, close the rehearsal first, then remove the `console` line from the live config and
   **reload**. With the line gone, a pending console reply has no transport and ends `dead` with an error per row,
   and a console download or attach job has no media source and parks.
   - Cancel each console invoice that is still open: `rehearse send --text "/cancelar <id>"`, then check its reply.
   - Retire the console replies nobody will read, in the live database:

     ```sh
     PG=$(podman ps -q --filter label=com.docker.compose.project=invoicebot-live \
         --filter label=com.docker.compose.service=postgres)
     podman exec "$PG" psql -U invoicebot invoicebot \
         -c "UPDATE outbox SET state = 'dead' WHERE channel = 'console' AND state = 'pending'"
     ```

**Known limit:** a reply still `pending` has no channel message id yet, so a quote of it does not resolve and the
upload is handled as if unquoted.

## 11. Telegram bot (D179, D186)

The bot belongs to the owner's personal Telegram account. Senders see only the bot, never the owner's number. The
roadmap's "T2 owner setup" (`docs/plan-telegram.md`) has the reasons for each step.

1. **Protect the owning account (recommended).** In Telegram: Settings → Privacy and Security → Two-Step Verification,
   with a password and a recovery email.
2. **Create the bot.** In `@BotFather` send `/newbot`, a display name and a username ending in `bot`. The username is
   public and cannot be changed.
3. **Store the secrets (§5).** Put BotFather's token in the age store as `telegram_bot_token`, then delete
   BotFather's message. Make `telegram_webhook_secret` with
   `uv run python -c "import secrets; print(secrets.token_urlsafe(32))"`. The app refuses a secret shorter than 32
   characters or outside `A-Z a-z 0-9 _ -` (D184). Never paste either value into a chat, the repo or a shell variable.
4. **Close the bot to groups.** In BotFather: `/setjoingroups` → Disable. Optional: `/setdescription` and
   `/setcommands`.
5. **Every sender presses Start.** Each sender opens `t.me/<username>` and presses **Start**. A bot cannot write
   first: until a sender has pressed Start, a send to them fails for good (403).
6. **Collect the sender ids** before any webhook is set (Telegram keeps the messages until then). The command reads
   the live config, so first set the `telegram` channel to `enabled: true` there and **reload**; no profile needs a
   `telegram_user_id` yet. Then:

   ```sh
   podman exec "$APP" invoicebot telegram ids
   ```

   It prints `<id> @<username>` per sender. Put each id in its profile as `telegram_user_id` in the live config,
   then **reload**. `a webhook is set` means step 7 already ran: run
   `telegram webhook --delete`, send a message to the bot, and try again.

7. **Register the webhook.** The Funnel must serve `/webhook/telegram` (`deploy/README.md` § 5). Then:

   ```sh
   podman exec "$APP" invoicebot telegram webhook --url https://<machine>.<tailnet>.ts.net/webhook/telegram
   podman exec "$APP" invoicebot telegram webhook --info
   ```

   `--info` should show the URL, `pending: 0` and `last_error_message: -`. Send `/ayuda` to the bot to confirm.

8. **Rotate the token.** In BotFather: `/revoke`. Store the new token (§5), **reload**, and run step 7 again.
9. **Lost owning account.** Create a new bot (steps 2–7) and tell every sender the new username. The old bot is no
   longer reachable.

**Photos that read well (BR-E01, D198).** A receipt photographed on a plain, dark background reads best; wood grain,
patterned cloth or other papers around it make OCR harder. In Telegram a photo sent as a file (📎 → File) keeps its
full size, while a normal photo is resized to about 1080 px, which can leave the QR too small to read.

## 12. Switch a flow's mail between review, if_doubtful and auto (D194, D203)

A flow's mailer sink has `send: review`, `send: if_doubtful` or `send: auto` (the default). With `if_doubtful` (the
live flow B after 9z8), a mail is held for review exactly as with `review`, but only when a field still needs review
(the summary's "⚠️ Revisa" set, or a missing required field); BR-D19 then names those fields. A fetched SUNAT XML that
matches the invoice confirms the fields it agrees with first (D202), so most mail goes out at once. With `review`, `deliver` files the folder and
the Excel as usual, then posts the attachments as documents and BR-D19 with the mail's To, Cc, subject and body.
Nothing is sent until the owner taps **[Enviar]**; **[Cancelar]** only holds the mail, and the invoice stays filed. A
held mail has no reminder and no timeout; `/estado` shows it. With `auto`, the mail goes out at once, as before.

1. **Switch.** Set `send: review`, `send: if_doubtful` or `send: auto` under the flow's `kind: mailer` sink in the live config, then
   **reload**. The change applies to the next delivery; a mail already waiting for review keeps waiting.
2. **Review a batch prepared earlier.** A flow B invoice that is `BATCHED` with a `prepared` batch, no laptop job and
   a flow now on `review` or `if_doubtful` (for example a dry_run draft written before the switch) goes through review with
   `/revisar <n>`, sent by an admin. The bot answers at once, then posts the review as in step 1. Anything else
   answers BR-D22. The new image publishes `/revisar` in the admin's Telegram menu by itself when it starts
   (R-A31); run `invoicebot telegram commands` (§11) only for a menu that still looks wrong.
3. **Going back to `auto`** does not send a mail that is waiting: tap [Enviar] on it first, or it keeps waiting.

## 13. Forget an invoice (D196)

For an emergency, or to send the same invoice again from a clean slate. It runs on the host, never from the chat.
Only a `DONE`, `CANCELLED` or `FAILED` invoice can be forgotten; cancel a running one with `/cancelar` first. A held
mail (`BATCHED`, waiting for [Enviar], D194) can be forgotten too: with `--yes` it is set `CANCELLED` first (BR-D23),
so a later [Enviar] sends nothing (D204). The dry run says it is held. Don't tap [Enviar] or `/revisar` while it
runs: with `--drive` the folder would already be gone when the re-check refuses.

```sh
podman exec "$APP" invoicebot invoice forget <id>                       # dry run: prints the plan, changes nothing
podman exec "$APP" invoicebot invoice forget <id> --yes                 # release its key only
podman exec "$APP" invoicebot invoice forget <id> --drive --purge --yes # delete its folder, files and rows
```

- **No flag** releases the invoice's natural key (BR-E04), so the same invoice is accepted again. The row, its
  history and its folder stay.
- **`--drive`** deletes the invoice's OneDrive folder (`flow_data.folder_path`, `_Sent` included) through the bot's
  own Graph access. Flow A (Sheets) is not covered: delete its row and folder by hand.
- **`--purge`** removes its host files (`tmp/<id>/`, `mail/<id>/`, `mail/<id>.eml`, `docs/<id>/`, `captchas/<id>/`, its photos) and
  deletes its database rows. `--purge` is refused (exit 2) for an invoice that is part of a payment; release its key
  without `--purge`.
- The drive goes first, then the files, then the database. A drive failure stops before anything else changes, and
  a rerun is safe.
- With `--drive --purge`, the month's next filing reuses the freed sequence number (D88); with `--drive` alone it
  does not, since the invoice still holds its number.
- A mail that was sent stays sent: nothing recalls it.

## 14. Choose the documents a flow keeps for the chat (D206)

The final message of a flow carries **[📎 Ver documentos]** when the flow lists `chat_documents` and at least one of
those files was kept at completion. The press posts each kept file as a document, in name order (BR-D24).

1. **Set them.** Under the flow in the live config, list any of `photo`, `pdf`, `xml` and `excel`, e.g.
   `chat_documents: [pdf, xml, excel]`; `excel` needs the flow to have a `kind: excel_template` sink. An empty list
   (the default) means no button. **Reload**; the change applies to invoices completed afterwards.
2. **Where they are.** `/data/docs/<invoice_id>/` inside the app container (`podman exec "$APP" ls /data/docs/<id>`), written when
   the invoice completes.
3. **How long they stay.** Housekeeping removes a finished invoice's folder once its last update (`updated_at`) is
   `ops.retention_days.chat_documents` days old (default 30). A press after that answers BR-D25 with the folder link.
   `invoice forget --purge` (§13) removes the folder at once.

## 15. When a mail bounces (D207)

An `smtp` send (flow B live) can be accepted and then bounce. The bot watches the sending account's inbox for the
delivery report and tells the sender in the chat.

1. **What the sender sees.** BR-D26: the mail to `{to}` bounced with `{status}` (the report's code, `sin código` when
   it has none), and a draft of the same mail is waiting in Outlook: **[✉️ Abrir borrador]** opens it, the owner fixes
   the address with ✏️ and sends it. BR-D27 says the same without a draft (no Sent copy, too big, or Graph refused):
   resend it from Enviados. The batch is `bounced`, the invoice stays `DONE` and the folder loses `_Sent`.
2. **After the resend.** **[Ya lo envié]** sets the batch `sent` again, answers BR-D08 and puts `_Sent` back. A
   second press answers BR-S02. Each bounce is reported once.
3. **The limits** (`limits` in the live config, seconds): `bounce_check_after_s` (120) until the first check,
   `bounce_check_every_s` (300) between checks, `bounce_watch_s` (1800) after the send, when the watch ends with
   `bounce watch clear` in the journal.
4. **`bounce watch blocked`.** A WARNING with `invoice_id` and `status`: `auth_required` (the account lacks
   `Mail.ReadWrite`, see below), `no_reader` (the flow has no `smtp` mailer), or Graph's HTTP status. That invoice's
   watch ends there; the mail was already sent, so nothing else changes.
5. **The sign-in.** The watch reads the inbox and writes the draft with `Mail.ReadWrite`, new with D207. Run §1's
   `auth-microsoft --account personal` once after the deploy that brings it.

## 16. Live checks from the terminal (D216)

`scripts/e2e_telegram.py` talks to the live bot from the owner's own Telegram account, so a live check runs from the
terminal instead of the phone. It is a dev tool: nothing in `src/` imports it.

1. **Files.** Everything lives outside the repo, in `~/.config/invoicebot-e2e/`: `identity.txt` (an age identity) and
   `e2e.age`, a YAML mapping encrypted to it with `api_id`, `api_hash`, `bot` (the bot's `@username`) and, after the
   login, `session`. The script decrypts it, writes it back with mode 0600 and never prints a credential.
2. **Set up once.** Create an API id and hash at <https://my.telegram.org> (API development tools), then:

   ```sh
   mkdir -p -m 700 ~/.config/invoicebot-e2e && cd ~/.config/invoicebot-e2e
   age-keygen -o identity.txt && chmod 600 identity.txt
   read -rp 'api_id: ' ID; read -rsp 'api_hash: ' HASH; echo; read -rp 'bot username (no @): ' BOT
   printf 'api_id: %s\napi_hash: %s\nbot: "@%s"\n' "$ID" "$HASH" "$BOT" \
       | age -r "$(age-keygen -y identity.txt)" -o e2e.age && chmod 600 e2e.age; unset HASH
   uv run python scripts/e2e_telegram.py login    # from the repo; asks for the phone number and the code
   ```

3. **Use.** `send PHOTO` sends a photo, `text TEXT` a message, `press LABEL` taps the inline button with that exact
   text on the newest bot message that has one (exit 2 when there is none). Each prints the bot's new and edited
   messages, buttons as `[label]` lines, until `--wait` seconds (60) pass or `--idle` seconds (10) pass with nothing
   new. Example: `uv run python scripts/e2e_telegram.py text /ayuda`.
4. **The session is the account.** The stored session grants full access to the owner's Telegram account. Revoke it
   under Telegram's Settings → Devices (active sessions) when it is no longer needed or the file may have leaked; a
   revoked session makes the script exit 2 asking for `login` again. Don't commit a transcript of a run.

## 17. Start from zero (D229)

To send every invoice again from a clean slate, for example after a round of live tests. It cannot be undone.

- **Goes:** every invoice and what hangs off it (files, jobs, fetch attempts, mails waiting, captchas, the
  `messages` rows that name an invoice), batches, payments and payment proposals, outbox and event rows that name an invoice, each
  invoice's OneDrive folder, and the entries of `tmp/`, `captchas/`, `mail/` and `docs/` under the data directory (a
  symlink is unlinked, never followed; the folders themselves stay).
- **Stays:** taught and learned portals, the padrón, gaps (so no duplicate GitHub issue), API tokens, event
  subscribers, channel windows, ops state, outbox and event rows with no invoice, sign-ins and the config. A
  `portal_probes` row stays with its invoice cleared.
- **Imported claims.** An imported claim's OneDrive folder (R-7.16) is never deleted: it is the owner's own pre-bot
  folder. Its row goes, so run `scripts/import_claims.py` again after the reset to restore numbering and `/pagado`.
- **Not undone:** mails already sent, flow A Sheet rows (delete them by hand), GitHub issues, and chat messages
  already delivered.

From the host:

```sh
podman exec "$APP" invoicebot reset        # dry run: invoice count, drive folders, host folders; changes nothing
podman exec "$APP" invoicebot reset --yes  # wipe the rows, then the drive folders and the host files
```

From the chat, an admin only (a non-admin gets the usual help, R-10.1):

1. `/reiniciar` answers with the number of invoices that would go and how to confirm.
2. `/reiniciar BORRAR` (exactly, in capitals) starts the reset in the background and answers at once; a second
   message says it finished, with the count.

- **Busy.** The reset refuses while a job holds a lease, or when a table lock is not free within 5 s, and nothing
  changes: the CLI prints `busy: a job is running,
try again in a minute` and exits 1; the chat answers that there is work in progress. Wait a minute and run it
  again. A second `/reiniciar BORRAR` while one runs gets the same answer.
- **A drive folder fails.** The rows are already gone, so the reset goes on: the CLI prints `drive: failed <folder>`
  and the chat lists the folders left. Delete them in OneDrive by hand. Running the reset again does not find them,
  since their invoices are gone.

## 18. Live regression (D230)

`scripts/regress_telegram.py` replays scenarios against the live bot through the owner's Telegram session (login as in
section 16), checks every reply and writes a report. Run it from the repo on the host.

```sh
uv run python scripts/regress_telegram.py --reset ~/.config/invoicebot-e2e/scenarios/*.yaml
```

- **Scenarios** are YAML files: a `name` and a list of `steps`. Each step does one thing, `send: <photo>`,
  `text: <text>` or `press: <button label>`, and may add `as_file: true` (send only, keeps the original bytes),
  `expect` and `reject` (substrings that must or must not be in the step's replies, case ignored), and `wait`/`idle`
  in seconds (defaults 60 and 10, as in section 16). A photo path is relative to the scenario file. See
  `scripts/regress/example.yaml`.
- **Captures (D231).** A step may add `capture: {<name>: <regex with one group>}`. When the step passes, the first
  match in its replies is kept for the rest of that scenario, and `{<name>}` in a later `text` or `press` is replaced
  by it. No match fails the step. An unknown name fails the later step before anything is sent. The report lists
  each captured value under its step.

  ```yaml
  - send: factura.jpg
    capture: { id: "#(\\d+)" }
  - text: /estado {id}
  ```

- **Where they live.** Real scenarios hold real replies and photo paths, so they stay outside the repo in
  `~/.config/invoicebot-e2e/scenarios/`. Each run writes `~/.local/state/invoicebot-e2e/regress/<UTC time>.md` (mode 0600) with every reply of every step; `--report-dir` picks another folder.
- **`--reset`** sends `/reiniciar BORRAR` first and waits up to 5 minutes for the "finished" reply; it wipes what
  section 17 lists. Without that reply no scenario runs. Leave it out to run against the current data.
- **Results.** One line per step, `PASS <scenario>#<n>` or `FAIL <scenario>#<n>: <why>`. A failing step ends its
  scenario, since later steps depend on it; the next scenario still runs. Exit 0 when all pass, 1 when a step or the
  reset fails, 2 when a scenario file, the credentials or the session is wrong (nothing is sent).
- **Timing and limits.** A step's `idle` must be long enough for the bot to finish answering; a late edit of an
  earlier message can still land in the next step. `send` takes only jpg, jpeg, png, webp, pdf or xml, up to 20 MB. A
  run stopped by an error still writes its report (with a `Stopped` section) and exits 1.
- **What the script cannot see.** After a run, the Claude session checks with Chrome or `rclone` (read-only
  `onedrive:` remote): the OneDrive folder of each filed invoice, the Sheet row for flow A, the mail for flow B, and
  the portal page for a portal fetch. Flows blocked on an outside party (the PEBSA portal) stay out of the scenarios.

## 19. ERP modules (R-K17, R-K18, R-K24)

The order to turn the modules on, and what each one needs, is in [turn-on.md](turn-on.md).

The ERP modules sit in front of capture; capture works the same with every module off.

1. **Turn a module on.** `/admin` → **Módulos** → the module → **Datos** if it needs values, then **Encender**
   ([turn-on.md](turn-on.md)). The bot restarts by itself. The first time, copy `config/erp.example.yaml` to
   `$LIVE_ROOT/config/erp.yaml`, beside `config.yaml`, with `enabled: [admin]`. A hand edit of that file is read only
   at startup: check it, then restart:

   ```sh
   uv run python scripts/check_erp_config.py "$LIVE_ROOT/config/erp.yaml"
   podman restart -t 90 "$APP"
   ```

   The check reads the file only, not what was chosen in the chat; it prints `ok` or every module's problem. A missing file means no module is on; a bad value turns off its
   module alone, and only a file wrong as a whole turns every module off.

   What was chosen in the chat is a row of `k_settings` (`switch/<module>`, `setup/<path>`) and wins over the file.
   To go back to the file, the owner uses **Original** on the module's card or in its **Datos**. If the chat cannot be
   used, delete the row and restart (`PG` as in step 4):

   ```sh
   podman exec "$PG" psql -U invoicebot -d invoicebot -c "DELETE FROM k_settings WHERE key = 'switch/<module>'"
   ```

2. **Publish the Menú.** The bot does it at each start. By hand, each person with a Telegram id gets the commands
   of the areas they hold:

   ```sh
   podman exec "$APP" invoicebot telegram commands
   ```

   A grant, a removal, a cover or a used invite republishes the affected person's Menú by itself (R-K24); run the
   command when a Menú looks wrong, after a deploy, or after a cover ends on its date (below). It republishes
   every Menú, the database people's included.

3. **Give someone an area.** As the owner or an admin, send `/admin`, tap **Permisos**, pick the person, then
   **Dar <área>** or **Quitar <área>**. The owner and config admins always hold every area; taking one from them
   answers AD-007 and changes nothing.
4. **Read the audit.** Every change is one row in `k_audit`:

   ```sh
   PG=$(podman ps -q --filter label=com.docker.compose.project=invoicebot-live \
       --filter label=com.docker.compose.service=postgres)
   podman exec "$PG" psql -U invoicebot invoicebot \
       -c "SELECT at, actor_profile_id, module, action, subject, detail FROM k_audit ORDER BY at DESC LIMIT 20"
   ```

5. **Set the bot's username for invite links.** Telegram invites are `https://t.me/<bot>?start=inv-<code>` links,
   so `erp.yaml` needs the bot's username, without the `@` (E-D012):

   ```yaml
   telegram_bot_username: EjemploBot
   ```

   Check and restart as in step 1. Without it, an invite offers only WhatsApp.

6. **Invite someone.** Send `/admin`, tap **Personas**, then **Invitar**. Type the person's name, tick their areas,
   tap **Listo**, then pick the channel:
   - **Telegram:** the bot answers with a link. Send it to the person yourself; it works once, for 24 hours. When
     they open it the bot greets them, tells you, and publishes their Menú.
   - **WhatsApp:** type their number with the country code (`51987654321`; a `+` and spaces are fine). The person
     exists at once, but the bot does not write to them first: outside WhatsApp's 24-hour window it holds what it
     has to say (E-D220). Tell them to send the bot any message; from then on it answers them.
     Or tap **No tengo el número**: with `whatsapp_bot_number: '51999999999'` (the bot's own number) in
     `erp.yaml` you get a `wa.me` link to forward, and they only press send; without it you get a code they type.
     "Vincular WhatsApp" on a person answers the same way (R-K27).
   - **Nobody invited:** when a stranger writes to the bot they get one short answer and you get **Aprobar** /
     **Rechazar**. Aprobar asks their areas. Rechazar is final: you are not asked about that sender again. At most
     10 requests wait at once, 20 arrive per day, and one expires after 7 days (`join_requests` in `erp.yaml`).
     On WhatsApp, while paying is off, approve within 24 hours of their message; after that the welcome waits
     until they write again.
   - Codes open during the deploy of this version stop working: give a new one (E-D222).

**Late WhatsApp notices cost nothing (E-D220).** Keep no payment card on the WhatsApp account. A notice outside the
24-hour window goes to the person's Telegram, or waits until they write on WhatsApp. If you ever add a card and
approve the templates, switch them on with `/admin` → **Ajustes** → **WhatsApp** → **Pago de WhatsApp**.

7. **Leave someone in charge.** Send `/admin`, tap **Permisos**, then **Dejar a cargo**. Pick whose work it is
   (yours or a person's), then who takes it, then the last day as `dd/mm`. The bot lists the areas that pass over;
   tap **Confirmar**. You, the holder and the person whose work it is each get a notice. The cover ends at 00:00 of
   the day after the chosen date, in the owner's time zone (E-D013).
   - **End it early:** **Permisos**, **Ver permisos**, the holder, then **Terminar encargo**.
   - **When it ends on its date** no Menú is republished: the holder keeps the area's entry, and tapping it answers
     that they no longer have access (K-002). Run `invoicebot telegram commands` (step 2) to tidy the Menús.

### Mensajes (admin spec R-A1 to R-A15)

The texts the ERP modules send are changed in the chat: `/admin` → Mensajes. Only a person with the `admin` area
sees it. A change applies from the next message, with no restart; "Original" goes back to the text in the code. Only
changed texts are stored, in `k_texts`, and each change has an audit row.

After a deploy that changes a default's placeholders, the stored text is no longer used (the row stays) and the log
line `stored_texts_unused` names its id. Open the message in Mensajes and change it again.

Buttons, list rows, the words the messages are filled with and the descriptions in Telegram's Menú are changed
there too, except those of Estados de cuenta and Catálogo (still fixed). A changed Menú description is published
again at once.

### Ajustes (admin spec R-A16 to R-A21)

The Gastos book, its first row, the accountants' copy, the `Facturas` folder and the statements folder are changed in
`/admin` → Ajustes → Archivos: send the file's or folder's address, and for a spreadsheet pick the tab. The change is
refused unless the file belongs to the Google account in `erp.yaml` (`modules.expenses.account`, the owner's), so a file
shared by someone else or kept in a shared drive is not taken, and the bot can write in it. The accountants' copy also
needs an empty tab, or the one the bot wrote last: it replaces that whole tab. Checking only reads. It applies from the
next message or run, with no restart; "Original" goes back to the value in `erp.yaml`, which is not checked.

Before changing the `Facturas` folder, move its year folders into the new one: older expenses are looked for under the
folder in use, so the monthly check would report them as missing.

A change is stored in `k_settings` and wins over `erp.yaml`, so editing the file does not move a changed setting. After
a deploy that tightens a check, a stored value that no longer passes is not used and the log names its key.

Ajustes also edits percentages, short texts, times, choices (an account among them) and lists of pairs, in the groups
Horarios, Ventas, Compras and Gastos. A group with no setting of an enabled module stays hidden. A time changed after
today's run applies from tomorrow. A list of pairs is added to and removed from one pair at a time.

Horarios holds the time of the daily expense tasks, of the statements reminder and of the SUNAT recheck, and the days of
the month of the reminder and of the month check. Gastos holds how many days before an expense its invoice is looked
for. The values in `erp.yaml` are only the defaults (admin spec R-A25).

Empresa holds the company's own anexos, added and removed one at a time (admin spec R-A26). Cuentas, shown with `bank`
on, changes an account's name, book code and whether it is on (R-A27); rows already in the book keep their old code, so
the check of a past month compares the new code with them. A new account is added in
**Módulos** → Estados de cuenta → Datos → Nueva cuenta (R-A34) or in `erp.yaml`; its other fields are changed where it
was added (a code added in the chat can be written again). A changed account is stored as `bank.accounts.<code>` and Gastos reads it even with `bank` off.

### A person's e-mail (admin spec R-A22)

`/admin` → Permisos → Ver permisos → the person → Correo: send one address, or `-` to remove it. It is stored in
`k_people.email`; the audit row says the field changed and never holds the address. When you change someone else's, the bot tells them
who did it and the address (`AD-033`, `AD-034`). Quotation mail copies it (R-Q14).

### Cotizaciones: host settings (mvp2b spec R-Q2)

Three optional keys of `erp.yaml`, shown in `config/erp.example.yaml`. Add them only once the image that knows them
is running: an older image refuses an unknown key and starts with **every** ERP module off. For the same reason,
remove them before rolling back to such an image.

- `mail.account`: the Google account of the company mailbox. Pin its address in `config.yaml`'s `google.accounts`,
  add the key, then sign the account in again (§1) so the stored token gets the scopes to read, draft and send.
  `mail.poll_minutes` defaults to 5. If it is also the account of Gastos or the statements, that one stored token
  can read and send the company's mail as well as use Drive and Sheets. Add the key only when a module that uses
  mail is turned on.
- `operations_folder_id`: the Drive folder that holds one folder per quotation and purchase.
- `notices.whatsapp_template` (`name`, `language`): the template Meta approved for pending notices.

To register that template in Meta (P7): category utility, a body with **no variables**, and exactly one quick-reply
button, for example "Ver avisos". The bot sends the button's payload itself, so a template without the button is
refused. `language` must be the code Meta approved. The template is paid, so it is sent only while "Pago de
WhatsApp" is on (E-D220): then an ERP message to someone who has not written for 24 hours is held, the template is
sent once, and everything held goes out when they write or press the button. While it is off, or without the key,
nothing is announced: the message goes to their Telegram, or waits until they write.

Migration `0033` adds columns to the Gastos tables. An older image reads those rows whole and fails on the new
columns, so before rolling back to one, take `expenses` out of `enabled`. Capture and the other modules are not
affected.

### Catálogo (R-C1, R-C21, E-D025, E-D026)

Suppliers, customers, categories, products and prices, under **Admin → Catálogo** or the Menú command
`/catalogo`. Both need the area **Catálogo** (R-C1).

- **Historial and Restaurar versión (R-C27).** A card's and the home's **Historial** list a record's versions; open one and
  press **Restaurar versión** to put the record back as it was (it asks first, and the restore is a new version).
  A removed or hidden record comes back the same way. §7b gets a record back from a nightly dump.

- **Turn it on.** In `$LIVE_ROOT/config/erp.yaml`, set `enabled: [admin, catalog]`, then check and restart as in
  step 1. The check also reads `modules.catalog` and its dictionary. Every setting has a default;
  `config/erp.example.yaml` shows them.
- **RUC lookups use the fake** until `sunat.port: mk_sunat` is set (§20, §22) or the owner turns on "SUNAT" in `/admin`. With
  `port: fake` and no `fake_data` (production allows none), the fake knows no taxpayer: every new valid RUC answers
  CA-005 ("SUNAT no tiene el RUC"), so no supplier can be added by RUC yet. A development config can list test
  taxpayers in `sunat.fake_data`.
- **An outage doesn't block a supplier.** When SUNAT doesn't answer, the bot asks for a name and saves the supplier
  as "sin verificar" (CA-007). Every day at `recheck_at` (default `07:00`, the owner's time zone) it asks again for
  each one, and tells the owner about each one it verifies (CA-009). If SUNAT is still down or blocked, it stops and
  retries the next day. For a RUC that SUNAT doesn't know, the log says `supplier recheck: not in the padrón yet` with a count.
- **Matcher settings (E-D025)** are under `modules.catalog` in `erp.yaml`: `alias_threshold` (0.9),
  `doubt_threshold` (0.7), `word_threshold` (0.9: two words at least this close, as a character ratio from 0 to 1,
  count as the same word), `dictionary` and `company_anexos`. `dictionary: null` uses the built-in
  `src/invoicebot/modules/catalog/dictionary.yaml`. For your own copy, put it beside `erp.yaml` and give the path
  the app sees, `/app/runtime-config/<file>`. That path exists only in the container, so check with
  `podman exec "$APP" python scripts/check_erp_config.py /app/runtime-config/erp.yaml`. Restart after a change: the
  file is read at startup. The next match applies it to old aliases too, because it rebuilds each key from the
  stored text.
- **`company_anexos` (R-C9)** lists the company's own anexos: each entry has a 4-digit `code` and an `address` of 1 to
  120 characters, at most 8 entries and no repeated code. Take the real values from the company's Ficha RUC (SUNAT
  SOL) and put them only in the live `erp.yaml`. An empty or missing list means branches are saved without an anexo.
  `erp.yaml` is read only at startup: after an edit, run `scripts/check_erp_config.py` on the file, then restart. A
  bad list makes `CatalogSettings.from_erp` raise `ValidationError`, and the catalog stays off.
- **Prices are append-only (E-D026):** a correction is a new row. Today the `catalog_prices` triggers enforce this,
  because the bot connects as the Postgres superuser `invoicebot`, and grants don't bind a superuser. Once the bot
  runs as a non-superuser role, the revoked grant refuses changes too. This lists the table's grants (`PG` as in
  step 4); `UPDATE`, `DELETE` and `TRUNCATE` must be absent:

  ```sh
  podman exec "$PG" psql -U invoicebot invoicebot \
      -c "SELECT a.grantee::regrole, a.privilege_type FROM pg_class c, aclexplode(c.relacl) a
          WHERE c.oid = 'catalog_prices'::regclass ORDER BY 1, 2"
  ```

- **First load.** Importing the existing catalog from the company Drive and mailbox: see "Catálogo: primera carga" below.

#### Give or take away "Catálogo" (R-C1, R-C18)

As the owner or an admin: `/admin`, **Permisos**, **Ver permisos**, the person, then **Dar Catálogo** or **Quitar
Catálogo** (step 3). An invite never offers it, because the link works for whoever opens it; give it after the
person exists. A cover ("Dejar a cargo") passes it on like any other business area, a cover of the owner's work
included.

- It allows every catalog action except editing a supplier's bank account, which stays with `admin`.
- It does not open `/admin`. Their catalog home ends in **Salir**.
- The owner and every profile with `admin: true` hold it already. An admin granted from **Permisos** needs
  **Catálogo** granted too.
- Someone who also sends invoices stays a config profile **without** `admin: true`, which would give them every
  area.
- After **Quitar Catálogo**, a catalog button still on their screen answers that they have no access (K-002).

#### Cleanup tools

- **Contacts and branches.** On a supplier's **Contactos** or **Sedes**, **Editar o quitar** picks one. Editing
  asks its questions again and keeps the same row; a branch keeps its anexo when SUNAT's list can't be read.
  Removing asks first and only hides the row: the chat has no way back, so add it again if it was a mistake. The
  new audit rows name the changed fields, never a contact's email or phone.
- **Ocultas.** Hiding a category asks first and says how many products and suppliers use it; they keep it. The
  name stays taken in its group. **Categorías → Ocultas** lists the hidden ones; tapping one shows it again.
- **Separar** (a product's **Otros nombres**, on a product marked "unido"). The other product comes back with its
  own names and its own price rows, the name copies the merge added are removed, and the pair is never asked about
  again. Prices added and doubts moved after the merge stay with the product you separated it from. A merge made
  inside another is undone from the outside first.
- **Hacer producto** (a name in **Otros nombres**). The name becomes its own product with the same category, units
  and factor, marked as distinct from the one it came from, so the matcher doesn't join it again. Prices already
  recorded under that name stay with the first product: price rows are never moved.
- **Quitar** (the same screen). The name goes; the matcher can still join a similar text to the product later. Use
  **Hacer producto** to prevent that.

#### What one person changed (R-C19)

Replace `p-1` with the person's profile id (`PG` as in step 4). The transaction is read-only:

```sh
podman exec "$PG" psql -U invoicebot invoicebot \
    -c "BEGIN READ ONLY" \
    -c "SELECT at, action, subject, detail FROM k_audit WHERE actor_profile_id = 'p-1' ORDER BY at, id" \
    -c "COMMIT"
```

#### Before real data (pre-prod gate)

All must hold before the first load (E3b) or any real information:

1. The catalog's cleanup tools (E3a part 3) and part 4 are merged, and the SUNAT adapter is in place; without it no
   supplier is saved.
2. A separate test bot, database and `erp.yaml`; the live bot is not touched. Real data is handled inline only and
   never sent to the `mk-exec` worker. That database is deleted, or protected like the live one.
3. The clerk's profile has no `admin: true`; the owner gives "Catálogo" from **Permisos**.
4. On the clerk's own phone, by hand: `/catalogo` opens the home ending in **Salir** and `/admin` stays closed; a
   supplier card offers no bank account; merge, separate, make a name a product, hide and show a product and a
   category, answer a doubt, edit and remove a contact. Then a `--dry-run` of the load, the load, and one real merge
   undone.
5. The owner reads that person's `k_audit` rows with the query above.

#### Catálogo: primera carga (R-C23, R-C24)

Do not load before the pre-prod gate above holds ([its origin](plan-erp-catalog-3.md)).

Before the first run, on the server:

1. `sunat.port: mk_sunat` (§22), and one padrón refresh with addresses (§9). Never
   load before the port works: suppliers would be saved unverified (E-D072). Keep the load out of the padrón refresh
   window.
2. The `modules.catalog.load` section in `$LIVE_ROOT/config/erp.yaml`: the account, the sources and the mail query
   (see `config/erp.example.yaml`). Real folder names, queries and RUCs stay out of the repo.
   Limit `mail_query` to known senders (`from:`), so mail from anyone else is never loaded.
   `from:` matches the header the sender wrote, which can be forged, so the load also reads Gmail's
   `Authentication-Results` (as `company_mail._verified` does) and skips a message without a DMARC pass, or a DKIM pass
   for the sender's own domain. Each skipped message shows in the dry run and the real run as
   `mensaje del correo: remitente sin DMARC ni DKIM` (counted in "archivos omitidos", no sender text). Review that
   list before a mail load: a legitimate supplier on a domain without DMARC or DKIM is skipped too. The free SUNAT
   invoice-validity lookup tying each invoice to its RUC is not built (it checks the invoice total, not each line's
   price) (see `docs/security-notes.md`).
   List under `service_rucs` the suppliers that bill services (saved, no products) and under `ignored_rucs` those
   whose bills are not company purchases (nothing saved) (E-D076). Check the dry run's counts against the lists.
3. Consent to read Drive and Gmail. Follow the Google recipe of §1 with the command below; `podman unshare` is needed
   because the age identity belongs to the container's user.

   ```sh
   podman unshare "$(command -v uv)" run invoicebot auth-google --account owner --catalog-load
   ```

   Tick every box. A later `auth-google` without `--catalog-load` drops the read scopes.

Then, with the id of the Drive root folder (the end of its URL):

1. Dry run: `podman exec "$APP" invoicebot catalog-load --drive <root id> --dry-run`. It writes nothing.
2. Load: the same command without `--dry-run`. Its counts equal the dry run's, and the owner gets CA-030 in the chat.
3. Run it once more: every "nuevos" and "nuevas" count must be 0.
4. Read the skipped files in the terminal. PDFs and images are only counted: add what matters from the chat.
   `formato no leído` is another type the load does not read. For any other reason, fix the file and run again; a
   repeat adds nothing twice.
5. When the load is done, remove the app's access in the Google account's security page, then sign in again without
   `--catalog-load` (§1) for every account name of that address. Otherwise the old token with read access stays valid.

#### Load from a seed file (R-C28)

When the owner has a reviewed `seed.json` (schema v1, in the spec), the catalog loads from it with no Google sign-in.
It reads only that file and the SUNAT port; an owner profile must be set, since it is the author of every row.

1. Copy it in, run, and remove it. Whatever the result, remove the file at the end:

   ```sh
   podman cp seed.json "$APP":/tmp/seed.json
   podman exec "$APP" invoicebot catalog-import --file /tmp/seed.json --dry-run
   podman exec "$APP" invoicebot catalog-import --file /tmp/seed.json
   podman exec "$APP" rm /tmp/seed.json
   ```

2. A refused file lists every problem by place (`products.3.currency: literal_error`), never by value. Fix and rerun.
3. The dry run's counts equal the real run's; a second real run shows every "nuevos" and "nuevas" at 0.
4. The owner gets the load report (CA-030) and then the file's doubts as one list in the chat.
5. **Undo.** Nothing is deleted by hand. Each record has a history: open it in the chat (**Historial** on a card, or the
   home's), pick the version before the import and **Restaurar versión** (R-C27). A supplier the import added is
   hidden the same way. Prices and aliases are not in a version (E-D690).

### Gastos (R-G1–R-G28)

One record per expense (`G-YYYY-MM-NN`) with its Facturas folder, its rows in the bank book, the accountants' copy
and the monthly check, under the Menú command `/gastos`. It needs the area **Gastos**: the owner and every
`admin: true` profile hold it, anyone else gets it from **Permisos** (step 3) or an invite.

- **What it writes in your files.** New folders and files under `Facturas`; rows at the end of the book tab (columns A
  to G), and later the concept (column C) of its own rows; the whole accountants' copy tab, which receives the book's columns A to M. It never deletes or
  renames anything it did not create.
- **Config** is `modules.expenses` in `$LIVE_ROOT/config/erp.yaml`; `config/erp.example.yaml` shows the shape.

  | Key                   | Value                                                                               |
  | --------------------- | ----------------------------------------------------------------------------------- |
  | `facturas_folder_id`  | The Drive id of the `Facturas` folder (the end of its URL)                          |
  | `book`                | `spreadsheet_id` (between `/d/` and `/edit` in its URL), `tab`, `first_row` (7)     |
  | `accountants_copy`    | `spreadsheet_id` and `tab`; another file than the book. The bot overwrites that tab |
  | `account`             | The Google account (its name in `config.yaml`) whose Drive and Sheets the bot uses  |
  | `mailbox_account`     | The Google account whose mail is searched for supplier invoices                     |
  | `daily_at`            | Time of the daily tasks, owner's time zone (default `08:00`)                        |
  | `month_check_day`     | 1 to 28, default 3: the day the month before is checked                             |
  | `invoice_days_before` | 0 to 90, default 15: how far before an expense its invoice is looked for            |
  | `copy_delay_minutes`  | 1 to 1440, default 5: how often pending work and the copy are written               |

- **Bank accounts** come from `modules.bank.accounts` (E-D047). Gastos reads `code`, `name`, `currency`,
  `sheet_code` (what column A of the book holds for that account) and `active`. Write at least one active account,
  with only those five keys if `bank` is off (`bank` itself needs the full account, see "Estados de cuenta"). The
  monthly check compares banks only once `bank` is on (E-D190).

- **Check the book first.** The bot reads the book as it is:
  - **Up to date.** Type the missing movements before turning on. On the first day the bot checks the month before,
    once, and lists as unpaid every folder that has no row; that report is saved and never runs again. To add rows
    later, insert them: pasting over a row the bot wrote makes it report that row as gone (GA-021).
  - **Dates** in column B read `dd/mm/yyyy` on screen (File → Settings → Locale: Peru). A date shown another way is
    read as no date, or with day and month swapped.
  - **Nothing below the last movement** in columns A to K: no formula that shows a value and no checkbox. The bot
    writes under the last filled cell of those columns.

- **First run, on copies.** Do this before the real book, with a separate test bot, database and `erp.yaml`: the
  database remembers every row it has seen, so it must not be moved from a copy to the real book. Turn it on there
  with the steps below.
  1. Copy the book and the accountants' copy in Drive, and make a test `Facturas` folder with this month's
     `<YYYY>/<MM>/Compras - Pagos` and one folder made by hand. Put those three ids in the test `erp.yaml`.
  2. Create an expense with a payment proof. Check the folder number follows the hand-made one, the proof is in
     `Comprobantes/`, and one row was added right under the last movement of the book.
  3. Attach its invoice. The row's concept changes to the invoice number; no other row changes.
  4. Type a row by hand, wait `copy_delay_minutes`, and compare the accountants' copy with the book (row 4 hidden).
     Real date cells and checkboxes arrive as text (E-D094).
  5. Delete a row the bot wrote. The bot says so once (GA-021) and writes nothing.
  6. Only then delete the test database and set the real ids on the live bot.

- **Turn it on.** Run these from the checkout of the deployed version, in one shell, with `LIVE_ROOT` and `APP` set
  as at the top of this file.
  1. In `config.yaml`, list both account names under `google.accounts` with their address. The Drive, Sheets and
     Gmail APIs must be enabled in the Google Cloud project of that client.
  2. In `erp.yaml`, add `expenses` to `enabled`, fill `modules.expenses` and the accounts under `modules.bank`.
     Check it; go on only when it prints `ok`:

     ```sh
     uv run python scripts/check_erp_config.py "$LIVE_ROOT/config/erp.yaml"
     ```

  3. Sign in **both** accounts before restarting; do not restart in between. The command reads `erp.yaml` to know
     what to ask for (E-D049): full Drive and Sheets for `account`, mail reading for `mailbox_account`, together with
     what capture already needs of them. Tick every box. The development database must be up (§1):

     ```sh
     GAUTH=$(mktemp -d)
     export CONFIG_PATH="$LIVE_ROOT/config/config.yaml" SECRETS_PATH="$LIVE_ROOT/config/secrets.age" \
         AGE_IDENTITY_PATH="$LIVE_ROOT/config/age-identity.txt" DATA_DIR="$GAUTH" \
         DATABASE_URL=postgresql://invoicebot:invoicebot@127.0.0.1:5432/invoicebot
     podman unshare "$(command -v uv)" run invoicebot auth-google --account <account>
     podman unshare "$(command -v uv)" run invoicebot auth-google --account <mailbox_account>   # skip if the same name
     ```

  4. Copy the tokens in, restart once and publish the Menú:

     ```sh
     podman cp "$GAUTH"/tokens/. "$APP":/data/tokens/
     podman exec -u 0 "$APP" sh -c 'chown bot /data/tokens/*.google.age && chmod 600 /data/tokens/*.google.age'
     podman restart -t 90 "$APP"
     podman exec "$APP" invoicebot telegram commands
     rm -rf "$GAUTH"
     ```

  5. Confirm it started. This prints nothing when all is well; a line here means a module stayed off (for
     `ERP modules rejected` and `erp.yaml rejected`, every module; capture keeps working):

     ```sh
     podman logs --since 5m "$APP" 2>&1 | grep -E "ERP modules? (rejected|.* stays off)|erp\.yaml (rejected|has a bad value)|cannot start"
     ```

     Then `/gastos` answers with the Gastos home. After `copy_delay_minutes`, the accountants' copy is written and the
     log has no `expenses sync:` or `expenses daily:` line; one that says `refused` or `could not be read` means a
     wrong id or tab name, or a sign-in that did not take.

- **The first day.** Started after `daily_at`, the daily tasks run at once: the bot records the book's rows, reminds
  of missing invoices and, from `month_check_day`, sends the check of the month before (GA-023). After
  `copy_delay_minutes` it overwrites the whole accountants' copy tab.
- **Retire the macro (R-G18).** Once the live accountants' copy matches the book, stop running the macro that copied
  it by hand and hide its button, so nobody overwrites the bot's copy with a stale one.
- **New year's tab (E-D092).** Make the new tab, then change the book and the accountants' copy in `/admin` → Ajustes
  (see "Ajustes" above). Rows of the old tab are kept and not reported as gone. Never rename or delete an old tab: a
  late invoice still rewrites its row there. Rows typed in the old tab after the switch are not read, and old rows
  copied into the new tab count twice in the monthly check. A copy in the book's own file is refused. If `book` moves to another file, a copy left on an
  old book tab is not written (`accountants_copy names a tab of the book` in the log).
- **While it runs:**
  - A month is checked only on a day the book could be read. `expenses daily: the book could not be read` (down or
    refused) or `an append is unfinished` in the log means it waits for the next day; a month still waiting when the
    next one starts is not checked.
  - When Drive or the sheet is down, a pending folder, proof or row is retried every
    `copy_delay_minutes` (`expenses sync: Drive or the sheet is unavailable` in the log). An "Adjuntar" or an invoice picked from a list is not retried: the person sends or taps it again.
  - At most two messages at a time may read a file or call Drive; a third is told to try again (K-001).
  - A supplier invoice is filed alone only when capture delivered it, it is the one candidate, its total equals what
    was paid and no other expense of that supplier waits for an invoice. An emailed one is only offered (E-D093); if it changes before the pick, the bot asks again. Anyone can mail a PDF that names a supplier's RUC: the list shows each mail's sender and subject (E-D191), so pick only an invoice you expected from a sender you know, then open the filed PDF and check that it is the supplier's.
    Capture deletes a PDF once delivered, so most finds come from the mailbox and are offered.
- **Turn it off.** Remove `expenses` from `enabled`, then check, restart and publish the Menú (§19 steps 1 and 2),
  so `/gastos` leaves it. Folders, files, rows and the database stay; nothing more is written, so the accountants'
  copy goes stale: run the macro again meanwhile. A file or row still pending is written if you turn it on again.
  To drop the full Drive access too, remove the app in the Google account's security page, then sign in again (§1)
  for what capture needs.

#### Libro de bancos: first load and parallel run (R-G36–R-G38)

The bot builds "Libro de bancos" from its database, one tab per year and `Todos`, while the old book goes on as
before. Switching over is not built yet (R-G39, E-D041). Gastos must already be on.

1. In the book's Drive folder, signed in as the account of `modules.expenses.account`, create an empty spreadsheet
   named "Libro de bancos". Leave its tabs to the bot: it never overwrites a tab that already holds data.
2. In `erp.yaml`, set `modules.expenses.generated_book` to its id. Optionally set `book_totals`: for each bank and
   currency, the two cells in rows 1 to 6 of the book that total money in and out (`config/erp.example.yaml`). Check
   the file and restart (§19 step 1).
3. Dry run, which saves nothing:

   ```bash
   podman exec "$APP" invoicebot expenses-book-load --dry-run
   ```

   It prints the rows read and new, the unreadable row numbers, the sums per bank and currency and, with
   `book_totals`, where they differ from the book's own. Fix an unreadable date or amount in the sheet, and look into
   each difference (a total formula with a fixed row range may leave rows out), then run it again.

4. Run it without `--dry-run`. Then load each older year's tab, dry run first:
   `invoicebot expenses-book-load --tab 2025`. Every tab is read from the configured first row. Running a load again
   adds nothing twice. "a bot row is still being appended" means wait a few minutes.
5. After `copy_delay_minutes`, check that the new file has the year tabs and `Todos`, and that their totals match
   the load's sums. A log line `holds data the bot did not write` names a tab to empty or delete.

From then on each monthly check ends with "Libro antiguo y libro nuevo". The bot keeps reading only the configured
tab: after a change typed in an older one, load that tab again.

### Estados de cuenta (R-G29–R-G35)

Monthly bank statements, under **Admin → Estados de cuenta**, for holders of `admin`. It is off until you follow
"Turn it on" below.

- **What it does.** The screen says which months are missing. Every day at 09:00 (the owner's time zone), from
  `reminder_day` on, the owner is reminded while something is missing. While the bot waits for statements, send each
  one as a PDF, in any order. It is filed in Drive as `YYYY-MM_<CODE>_<CUR>_<last4>.pdf` under
  `EECC/<bank>/<currency>/<YYYY>/`, without its password. A month counts as filed when the database has it, or its
  year folder holds a file that reads as that account and month.
- **Config** is `modules.bank` in `$LIVE_ROOT/config/erp.yaml`; `config/erp.example.yaml` shows the shape:
  - `statements_folder_id`: the Drive id of the `EECC` folder.
  - `reminder_day`: 1 to 28, default 1.
  - `reminder_at`: the time of the reminder, default `09:00`.
  - `accounts`, one entry per account. Gastos reads `code`, `name`, `currency`, `sheet_code` and `active` from this
    same list (E-D047).

  | Key               | Value                                                                                               |
  | ----------------- | --------------------------------------------------------------------------------------------------- |
  | `code`            | 1 to 12 of `A-Z`, `0-9` and `-`; used in the file name; never repeated                              |
  | `name`            | The bank's name as the chat shows it, up to 40 characters                                           |
  | `currency`        | `PEN` or `USD`                                                                                      |
  | `last4`           | The account's last four digits, as the statement prints them                                        |
  | `bank_folder`     | The bank's folder inside `EECC`                                                                     |
  | `currency_folder` | The currency's folder inside the bank's                                                             |
  | `format`          | `range` when the header gives two dates, `month` when it names the month                            |
  | `first_month`     | `"YYYY-MM"`, the first month that must have a statement                                             |
  | `legacy_pattern`  | A regular expression for the older file names, with the groups `year` and `month`                   |
  | `sheet_code`      | The account's code in the book                                                                      |
  | `password_secret` | The name of the secret that opens its PDFs, or `null`; it starts with `bank_`                       |
  | `active`          | `false` stops asking for the account; two active ones cannot share `last4` or sheet in one currency |

  Write each `legacy_pattern` from a listing of the existing `EECC` folders, or `null` when there are no older files.
  A month whose old name does not match is asked for again. Two accounts that share a folder need patterns that
  cannot match each other's files. Check the file with
  `uv run python scripts/check_erp_config.py "$LIVE_ROOT/config/erp.yaml"`.

- **Passwords.** Add each `password_secret` name and its value to the secrets file with `scripts/secrets_edit.py`
  (the command is in §5); the app reads them under the scope `bank`. A missing one is logged by name at startup
  (`bank password secret missing`), and that account's locked PDFs answer BA-005.
- **Accepted limits** (E-D126). Each one needs `admin`, so give it only to a person who may know the statement
  passwords and file statements.
  - Every configured password is tried on every PDF sent to this step, so a person can learn, one message per guess,
    whether a guess is one of them. No answer says which password worked. A script could try many, so what limits this
    is who holds `admin`.
  - The unlock helper's sandbox is the image's: live runs the image, which turns it on. Enabling `bank` without
    `HELPER_SANDBOX` keeps the `bank` module off, and the log says why (E-D127). Under it `/tmp` and the app's home
    stay writable: the helper cannot grow a file, but one taken over by a bad PDF could delete, empty or change
    temporary files. It has no network and does not see the data, config or secrets folders.
  - The copy without security of some PDFs keeps a leftover `/Encrypt` entry. Poppler (`pdfinfo`) reads such a copy as
    not encrypted and the helper reopens it with no password.
  - A PDF with no password is accepted for an account that has one, because that is the way out of BA-005. So a
    hand-made statement can be filed; the audit records who filed it and whether it was locked.
  - A statement is filed with whatever its PDF holds, scripts and attachments included: one that was never encrypted
    exactly as sent, a locked one as a copy that only drops the security. The bot only reads its text. Cleaning it would
    change the bank's document and could not be relied on to remove every script.
  - When the month's file is already in Drive, only the row is added, with the totals of the PDF just sent, which had to
    read as that account and month. Two copies of one statement differ byte for byte once their password is removed, so
    the bot cannot compare them. If the monthly check disagrees with the book, open the file in Drive.
  - Nothing limits how many PDFs wait, so a whole backlog can be sent at once. They are read one at a time, each fetched
    only on its turn, so invoices being read take turns with them. A restart drops the ones not yet answered (E-D121):
    send those again.
  - Taking `admin` from a person stops what they send from then on, not what they already sent.
- **Turn it on.**
  1. In `erp.yaml`, `modules.expenses.account` names the Google account whose Drive holds `EECC`, also when
     `expenses` is off (E-D120). Without it, `bank` stays off (and so does any other module that uses that Drive account).
  2. Add `bank` to `enabled`, check the file, then sign in for that account (§1, `auth-google --account <name>`): it
     asks for the full Drive (E-D049).
  3. Restart the app and publish the Menú.
- **A slow or missing answer.** Statements are read one at a time and wait for the same slot as OCR, so an answer can
  take a while. A PDF with no answer after a few minutes (for example after a restart) has to be sent again by the
  person; the month is never filed twice.
- **First run.** Months older than the last closed one are listed together (BA-003). The owner's first real statement
  is checked in a Claude session on the server, never by the `mk-exec` worker; a header it does not read becomes a
  fixes plan.
- **What the answers mean:**

  | Id     | Meaning                                                | What to do                                             |
  | ------ | ------------------------------------------------------ | ------------------------------------------------------ |
  | BA-005 | No saved password opens the PDF                        | Send it without a password, or fix the secret          |
  | BA-006 | Not a readable PDF statement of a configured account   | Check `last4` and `format`. An invoice: tap its button |
  | BA-007 | The account's statement, but not for one whole month   | Send the month's statement                             |
  | BA-008 | That month was already filed; the file is not replaced | Nothing                                                |
  | BA-009 | The PDF's currency is not the account's                | Check `currency` for that account, or the file sent    |

- **Monthly check (R-G34).** It gets one line per active account: the book's money in and out equals the statement's,
  or it differs and by how much, or the statement is missing, or its totals could not be read.

### Recibos (receipts spec R-U1 to R-U19)

People added in the bot send the company's receipts. A person with the area `recibos` sends a photo or PDF of a
factura or boleta to the company's RUC, says whether they paid it and what for, and it becomes a claim. An admin
approves it into an expense; one the sender paid is repaid from that expense, and the sender is told. Another buyer is
refused. It is off until you turn it on.

- **Turn it on.** Turn `expenses` on first. Then "Módulos" → "Recibos" → "Encender". It has no settings of its own.
- **Who may send.** Give "Recibos" in "Permisos", in an invite, or when you approve a request to join.
- **Check a receipt before you approve it:** the card warns about data typed by hand or not confirmed by SUNAT, and
  approval is not blocked.
- **Follow them** with `/reembolsos`.
- **What the person can do.** `/estado`, `/pendientes`, `/cancelar` and `/reprocesar`, on their own receipts only.

### Quotations: the proforma template (R-Q30, P5, E-D270)

The template is the owner's own Google Sheet, shared with the bot's Google account. It needs these named ranges
(Data, Named ranges). The bot writes plain values into them; it never writes a cost, a margin or an exchange rate.

| Named range    | Size        | Holds                                                     |
| -------------- | ----------- | --------------------------------------------------------- |
| `quote_number` | 1 cell      | the number, such as `COT-2027-007`                        |
| `quote_date`   | 1 cell      | the day it was written, `dd/mm/yyyy`                      |
| `customer`     | 1 cell      | the customer's name                                       |
| `lines`        | 30 rows × 5 | quantity, unit, product, price, amount; unused rows empty |
| `total`        | 1 cell      | the total                                                 |
| `terms`        | 1 cell      | the payment terms                                         |
| `valid_until`  | 1 cell      | the last day it is valid, `dd/mm/yyyy`                    |

`modules.sales.proforma_tab` names the one tab the PDF is made from. Do not put formulas inside these ranges: the bot
overwrites them. A person may edit `lines`, `total` and `terms` by hand; the bot then takes what the file says.

## 20. Perunio (R-S6, R-S7, E-D018)

The `perunio` fetcher downloads an invoice's PDF and XML from SUNAT through the Perunio provider. Each download uses
Perunio credits.

1. **Store the API key (§5).** Put the key in the age store as `perunio_api_key`. Only the Perunio adapter can read
   it (scope `perunio`). Never paste it into a chat, the repo or a shell variable.
2. **Turn on the real port.** In the live config, under `sunat:`, set `port: mk_sunat`. With `port: fake`, the
   fetcher never calls Perunio, and in production the app refuses to start while a flow lists it.
3. **Add the fetcher to Mi empresa.** In the live `personal_google` flow, put `perunio` before `manual`:

   ```yaml
   fetchers: [qr_url, portal_registry, email_inbox, perunio, manual]
   ```

   Then **reload**. Store the key first: with `port: mk_sunat`, a flow that lists `perunio` and no `perunio_api_key`,
   the app does not start (`SecretMissing`).

4. **Read the credits left.** `/admin` → "SUNAT" shows them, with a warning at `sunat.perunio_low_credits` or
   fewer. The app stores what Perunio reports after each download; to read it from the server:

   ```sh
   PG=$(podman ps -q --filter label=com.docker.compose.project=invoicebot-live \
       --filter label=com.docker.compose.service=postgres)
   podman exec "$PG" psql -U invoicebot invoicebot \
       -c "SELECT value FROM kv WHERE key = 'perunio.credits_left'"
   ```

   The value holds `credits` and `at`, the time of the last download. No row means no download yet.

5. **When Perunio blocks.** If the credits run out, the key is refused or Perunio's answer changes shape, the app
   stops calling Perunio and tells the admins (see the notices below). BR-F07 then lists the fetcher as
   "parado; ya avisé al administrador".
6. **Trabajo stays as it is.** Leave `perunio` out of the `work_microsoft` flow until a one-invoice test with the work
   RUC passes (E-D018).

### Fetch by key (R-S10 to R-S13)

The owner can type a document's key instead of sending a photo, and the bot asks Perunio for the official PDF. The
message holds the issuer's RUC, the series and the number, and nothing else:

| Typed                          | Read as                   |
| ------------------------------ | ------------------------- |
| `20000000001 E001-40`          | factura (tipo 01) E001-40 |
| `20000000001-01-E001-00000040` | the same                  |
| `20000000001 e001 40`          | the same                  |
| `20000000001 B001-7`           | boleta (tipo 03)          |
| `20000000001 E001-12 NC`       | nota de crédito (tipo 07) |
| `20000000001 07 F001-3`        | nota de crédito (tipo 07) |

A RUC with the wrong length or check digit gets BR-K02. Text with no RUC, or with extra words, is not a key.

**Answers to the sender:**

- **BR-K01:** the key was taken and the document is being looked up.
- **BR-K02:** the RUC is not valid; send the key again.
- **BR-K03:** SUNAT has no such document. Buttons: correct the key, send the PDF, or cancel.
- **BR-K04:** Perunio does not answer; the bot keeps trying and the sender can send other invoices.
- **BR-K05:** the document could not be had, with the reason. Buttons: retry, send the PDF, or cancel.
- **BR-K06:** asks for the corrected key.
- **BR-K07:** no Perunio key is stored (or the owner set "SUNAT" in `/admin`, on or off), so nothing is downloaded by key; send the photo or the PDF.

**Retries.** While Perunio does not answer, the fetch is tried again every `sunat.key_retry_minutes` (default 30)
until `sunat.key_retry_until` (default 18:00, owner's timezone) of the next day, and then ends with BR-K05.

**A PDF while it waits.** During those retries a PDF with no quoted message goes to the waiting key invoice, not to a
new one. With another invoice also waiting for a file, the bot asks which one (BR-D14).

**Admin notices.** Each is sent once per event to the admins, never to the sender:

- **BR-F24:** the credits fell to `sunat.perunio_low_credits` (default 20) or below. Sent again only after the credits
  rise above that level and fall once more.
- **BR-F25:** no credits left. Button "✅ Ya recargué".
- **BR-F26:** Perunio refused the API key. Fix the key (§5), then "🔁 Probar".
- **BR-F27:** Perunio's answer changed shape. Wait for the `mk-sunat-api` fix, then "🔁 Probar".

After BR-F25, BR-F26 and BR-F27 the app calls Perunio no more. Either button, pressed by an admin, allows the calls
again and tests them by retrying the newest key invoice that stopped on the block (BR-F28 names it). When none is
waiting, the next search is the test. A block that comes back sends its notice again.

**Reading the state.** The skip flag and the low-credit marker are rows in `kv` (with `PG` from step 4):

```sh
podman exec "$PG" psql -U invoicebot invoicebot \
    -c "SELECT key, value FROM kv WHERE key IN ('perunio.skipped', 'perunio.low_notice')"
```

`perunio.skipped` holds the block's kind and time; no row means Perunio is in use. `perunio.low_notice` holds the
credit reading that sent BR-F24.

Fetch by key through SOL is not offered yet: it waits for the first month of Perunio use (E-D015).

## 21. What CI runs on a pull request

CI (`.github/workflows/ci.yml`) runs once per pull request and again on every push to `main`. The `Changed paths` job
decides which heavy jobs a pull request needs; a skipped job counts as passing.

| Job                        | Runs on a pull request when it changes                                                                              |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Docs, fixtures and secrets | always: fixture RUCs, doc links, spec parity tests, Gitleaks, the workflow guard                                    |
| Lint, type-check and test  | anything but Markdown, `docs/` and `specs/`                                                                         |
| Schema compatibility       | `migrations/`, `alembic.ini`, `pyproject.toml`, `uv.lock`                                                           |
| Pester (laptop agent)      | `tests/laptop/`, `scripts/laptop_agent.ps1`                                                                         |
| Helper sandbox (Podman)    | what `deploy/Dockerfile` copies (`src/`, `scripts/`, `migrations/`, `config/`, …), `tests/deploy/`, `tests/golden/` |

A change to `ci.yml` runs every job. Pytest runs in parallel (`-n auto`), each worker on its own database
`<name>_gw<N>_test`; run it the same way locally with `uv run pytest -n auto`.

## 22. SUNAT port (R-S1, R-S4, R-S5)

- `sunat.port: mk_sunat` looks taxpayers up with no key. `perunio_api_key` is needed only for downloads (§20).
- `sunat.timeout_seconds` is the limit for downloads; `sunat.lookup_timeout_seconds` is the limit for lookups
  (default 5).
- `<data_dir>/tmp/<invoice_id>/perunio-paid/` holds downloads already paid for. A retry reuses them, and they are
  removed with the invoice's folder: never delete it by hand while the invoice is open.
- Housekeeping removes `tmp/<invoice_id>/` once the invoice is terminal, with two exceptions. A `FAILED` invoice started
  from a typed key keeps all its folders, so a retry does not pay again (E-D075). A `CANCELLED` or other `FAILED`
  invoice whose folder holds `perunio-paid/` keeps only that folder, for 30 days after its last update (E-D077).

## 23. WhatsApp: the webhook and a new Business Account (D237)

The webhook watch (`deploy/README.md` § 5) keeps the Meta app's callback on the current tunnel, so there is nothing to
set in Meta's dashboard after a tunnel restart. By hand:

```sh
podman exec "$APP" invoicebot whatsapp webhook --info
podman exec "$APP" invoicebot whatsapp webhook --url https://<host>/webhook/whatsapp
```

`--url` keeps the subscribed fields, adds `messages`, and retries for about a minute while Meta cannot reach a new
tunnel. A refused token, permission or request fails at once (a wrong verify token takes the minute). One callback
serves every number and account of the app.
Exit 4 means the config has no WhatsApp channel.

**Every new WhatsApp Business Account must be subscribed to the app, once.** Without it, real messages never arrive,
although the **Test** button in Meta's dashboard works. Use the account's id (not the phone number id) and a token
that manages it. The token goes through stdin, so it is not in the process list or the shell history:

```sh
read -rs WA_TOKEN
printf 'Authorization: Bearer %s\n' "$WA_TOKEN" |
  curl -sS -H @- -X POST "https://graph.facebook.com/<graph_api_version>/<waba id>/subscribed_apps"
```

It answers `{"success": true}`. The same command without `-X POST` lists the subscribed apps. Then `unset WA_TOKEN`.

### Compras (`purchases`)

Off until the owner turns it on: [turn-on.md](turn-on.md), step 9. The code requires `operations_folder_id`, `mail` and the Drive account; the turn-on order also
expects `expenses` and `bank` working first (turn-on.md, step 9) (P1 to P8 of `specs/erp/mvp2b/spec.md`).

### Embarques (`exports`)

E6 covers the container from the confirmation to the DAM that closes it. For a booking with a mail thread the bot
offers "Enviar"; without one it gives the text to copy and "Ya los envié" records it.

**The forwarder's mail** needs the company mailbox (the same one Ventas sends from) and, in /admin, "Ajustes",
"Embarques", "Correos de agencia". A mail from one of those addresses is linked by its thread or its booking number;
otherwise the bot asks which operation it is. What a mail says (date, unit, files) changes nothing until someone taps.
Before the first "Enviar", read the recipients on the screen: ⚠ marks an address the thread did not have before.
The load notice has "Enviar" only when the supplier's contact has an email on its card.

- **Enable** it by adding `exports` under `enabled`, with `sales` also on and `operations_folder_id` set. Without
  either, `exports` stays off and the other modules start. Check the file, restart and publish the Menú (steps 1
  and 2 above). Its settings are changed in /admin.
- **Area `contenedor`** is for a customer's representative: they may only confirm that customer's container. Add the
  person in /admin with that area, then link them with "Quién confirma" on the question about the container. Staff
  who run the operation hold `embarques`.
- **Anexo codes:** a loading branch needs one of the company's `company_anexos` (see Catalog) to be the origin of a
  guide. Without it the guide step stays blocked until the code is saved on the branch.

Rollback: before going back to an image without this module, remove the area `contenedor` from whoever has it
("Permisos"); the older image has no title for it and fails on that person's screens.

The guide check never marks a digits-only seal as different: read it yourself on the PDF.

Before the first packing list (P4), once:

1. In /admin, "Mensajes", fill EM-301 (letterhead, at most 4 lines) and EM-304 (seller, at most 6). Until
   EM-304 is filled the bot makes the Sheet and answers EM-083 for the seller's cell, with no PDF.
2. In /admin, "Ajustes", "Embarques", send the logo, header art and signature: PNG or JPEG, at most 3 MB and
   4000 pixels a side. Send one with a transparent background as a file, not as a photo.
3. The Carlito and Liberation fonts must be installed where the bot runs; the container image has them.

The list's Sheet and PDF are in the quotation's `4_Documentos`. A change typed in the Sheet is printed by
"Nuevo PDF". "Corregir" and a new ticket rewrite only the lines and the gross total.

After "Ya los envié" the proforma takes no new version. A closed operation only takes files.

## 24. What to look at when something seems stuck (BR-O06, BR-O07)

Read the log with `podman logs --since 1h "$APP" 2>&1 | grep "<words>"` (`$APP` as in §1). Lines name the task or job in
plain words. Periodic and job lines hold only error classes; a daily task's traceback can hold more, so do not paste it
in public.

- **A daily job did not run** (backup, retention, housekeeping, padrón, digest, token checks, a module's
  `erp_<module>_<task>`). Grep `daily task`. Each run logs `started`, then `finished` with its seconds, or `failed` or
  `timed out` (over two hours). A failure or timeout also sends the admins BR-O06 with the task's key, once per
  self-alert window for each task. `started` with no end means the app stopped mid-run.
- **A module's periodic task** (mail poll, sync). Grep `periodic task`. It logs the failures in a row (the error's
  class, never its text) and `works again` after the first good run. A run over 15 minutes is stopped. Log only, no
  alert: look here when mail stops arriving.
- **Jobs wait and nothing moves.** The admins get BR-O07 "trabajos atrasados": jobs due for longer than
  `ops.self_alerts.outbox_backlog.max_age_min` while no worker holds any job (the self-check runs every five minutes,
  the first one five minutes after a start). Grep `raised` and `background task` for the cause.
- **Messages do not leave.** The admins get BR-O01 (the outbox backlog); the channel's token may be refused (BR-O03).
- **A background task keeps dying.** Grep `background task`: `died` or `returned`. The supervisor restarts it every few
  seconds and logs each time; the cause is the traceback above it.

The padrón refresh logs its own download and import failures (`padron refresh failed`) as a warning and does not alert.
The backup has its own alert (BR-O04), the disk BR-O02 and a bad config BR-O05.
