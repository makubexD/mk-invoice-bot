# The host: restore and stuck checks

Restore a backup, Postgres down, what to look at when something is stuck.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

## 7. Restore a backup

1. Download the latest `db-<date>.dump.age` from the OneDrive backup folder. The matching age identity is kept off
   the bot host.
2. First prove the dump restores: run the [restore drill](../../deploy/README.md#restore-drill-r-911) into an empty
   database on the **dev** Postgres. Record the run in its table.
3. A restore into the live database is not scripted. First rehearse it on the **dev** Postgres. The drill deletes its
   plaintext, so decrypt the dump again. The exports make `createdb`, `psql` and `pg_restore` reach the dev container
   (without them they look for a local server and fail); the password is the public dev one in
   `deploy/docker-compose.yml`.

   ```sh
   export PGHOST=localhost PGUSER=invoicebot PGPASSWORD=invoicebot
   (umask 077; age -d -i ~/age-backup-identity.txt -o /tmp/db.dump /path/to/db-<date>.dump.age)
   createdb invoicebot_new   # empty
   pg_restore --no-owner -d invoicebot_new /tmp/db.dump
   psql -d invoicebot_new -tAc "SELECT version_num FROM alembic_version"
   dropdb invoicebot_new
   ```

   A `pg_restore` newer than the server prints one `transaction_timeout` error and exits 1; that is the only error to
   expect here. If you stop after this step, `shred -u /tmp/db.dump`.

4. Restore into live, only when step 3 passed (rehearsed on a throwaway stack 2026-12-15, with a dump from migration 0062 migrated forward to 0063 by the deploy, and the undo). The live Postgres publishes
   no port, and its `pg_restore` (16) cannot read the nightly archive, which the app image's `pg_dump` (17) writes
   (`unsupported version (1.16) in file header`). So the current app image turns the archive into SQL and the live
   `psql` loads it. Run in bash, from the repo checkout, in a new terminal. Keep it open until the restored bot
   is checked (undoing needs its variables), then close it: the block exports the live settings.

   ```sh
   set -o pipefail
   eval "$(./deploy/deploy-live.sh --print-env | sed 's/^/export /')"
   service() { podman ps -q --filter "label=com.docker.compose.project=$COMPOSE_PROJECT" \
       --filter "label=com.docker.compose.service=$1"; }
   PG=$(service postgres)
   TAG=$(cat "$STATE_DIR/current_tag")
   podman stop "$(service app)"
   podman exec "$PG" createdb -U invoicebot invoicebot_new
   podman run --rm -i "localhost/invoicebot-app:$TAG" pg_restore --no-owner -f - < /tmp/db.dump \
       | sed '/^SET transaction_timeout/d' \
       | podman exec -i "$PG" psql -U invoicebot -q -v ON_ERROR_STOP=1 -d invoicebot_new > /dev/null \
       && echo restored
   ```

   Go on only if it printed `restored`. If it did not, run `podman exec "$PG" dropdb -U invoicebot invoicebot_new`,
   `shred -u /tmp/db.dump`, and `./deploy/deploy-live.sh "$TAG"` to start the app again.

   **Read before starting the app.** The restored database is as old as the dump. Everything written since is only in
   the old database (copy rows back as in §7b). A message or job that was still pending at dump time and finished
   later is pending again, so the app would send or file it a second time. Look first:

   ```sh
   podman exec "$PG" psql -U invoicebot -d invoicebot_new -c "SELECT version_num FROM alembic_version" \
       -c "SELECT id, channel, created_at FROM outbox WHERE state = 'pending' ORDER BY id" \
       -c "SELECT id, step, invoice_id FROM jobs ORDER BY id"
   ```

   If those messages must not go out again, mark them (this also drops any that were never sent):

   ```sh
   podman exec "$PG" psql -U invoicebot -d invoicebot_new \
       -c "UPDATE outbox SET state = 'dead', last_error = 'restored' WHERE state = 'pending'"
   ```

   A job listed there runs again when the app starts. One that is no longer in the old database's `jobs`
   (same query with `-d invoicebot`) has finished: delete it from the restored copy if it must not file or reply
   twice, with `podman exec "$PG" psql -U invoicebot -d invoicebot_new -c "DELETE FROM jobs WHERE id IN (<ids>)"`.

   Then swap the databases in one transaction and start the app (`deploy-live.sh` migrates it forward). If the swap
   fails, nothing is renamed and the app is not started; an `invoicebot_old` left from an earlier restore is the usual
   reason.

   ```sh
   podman exec "$PG" psql -U invoicebot -d postgres -v ON_ERROR_STOP=1 -1 \
       -c "ALTER DATABASE invoicebot RENAME TO invoicebot_old" \
       -c "ALTER DATABASE invoicebot_new RENAME TO invoicebot" \
       && ./deploy/deploy-live.sh "$TAG"
   shred -u /tmp/db.dump
   ```

   If `deploy-live.sh` stops with `Can't locate revision` (the dump is newer than that tag), start the tag
   [by hand](../../deploy/README.md#go-back-to-an-older-tag-by-hand). If the restored database is no good, stop the
   app, run the same `psql` with `-c "ALTER DATABASE invoicebot RENAME TO invoicebot_new"` and
   `-c "ALTER DATABASE invoicebot_old RENAME TO invoicebot"`, then `./deploy/deploy-live.sh "$TAG"`. Drop
   `invoicebot_old` only when the restored bot has been checked.

5. The config archive `config-<date>.tar.age` is restored on its own. It holds `$LIVE_ROOT/config` without
   `secrets*` files, the age identity and every other `*.age` file: no backup has them, so keep your own copy.

   ```sh
   mkdir -m 700 /tmp/config-restore
   age -d -i ~/age-backup-identity.txt /path/to/config-<date>.tar.age | tar -xz -C /tmp/config-restore
   ```

   Copy what you need into `$LIVE_ROOT/config`, then remove `/tmp/config-restore`.

6. A nightly dump leaves out the data of `kv` and `padron` (D119). After a restore the padrón is empty until
   [section 9](sunat.md#9-refresh-the-padrón-by-hand) has run, and the `kv` flags (for example the Perunio skip flag) start over.
7. The pre-deploy dump `pre-<tag>.sql.gz` (see [deploy/README.md](../../deploy/README.md#what-the-deploy-does)) is plain
   SQL, not a custom archive, so `pg_restore` cannot read it. Into an empty database (on live, `podman exec -i "$PG" psql`):
   `gunzip -c pre-<tag>.sql.gz | psql -U invoicebot -v ON_ERROR_STOP=1 -d invoicebot_new`. It holds the data from just
   before that deploy's migration (after a retried deploy, use the oldest `pre-<tag>-<time>.sql.gz`), so it is newer than the nightly dump and includes the `padron` rows.

### 7b. Get one table or one record back from a dump (R-C27)

For a catalog record the chat's "Historial" is the first thing to try; this is for what it cannot undo (a table
damaged, or a change older than the history). Nothing here touches the live database.

1. Pick the dump from before the damage: `rclone lsf onedrive:Backups/mk-invoice-bot`. The nightly `db-<date>.dump.age`
   files are never deleted by the bot (no pruning in `ops/backup.py`), so every night that ran is still there.
   A night the host was off has no file.
2. Restore it into a scratch database on the **dev** Postgres, never the live one. The drill decrypts it and
   restores all of it:

   ```sh
   export PGHOST=localhost PGUSER=invoicebot PGPASSWORD=invoicebot   # as in step 3 of section 7
   createdb invoicebot_scratch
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
5. Drop the scratch copy: `dropdb invoicebot_scratch`.

### 7c. Go back to the previous image after a deploy that passed its health check

`deploy.sh` rolls back by itself only when the new image fails its health check. When a bad release shows later, go
back by hand. **Do not run `./deploy/deploy-live.sh <old tag>`**: it runs `alembic upgrade head` with the old image,
and the old image does not know the newer revision. Rehearsed on a throwaway stack 2026-12-15: the image from
before migration `0063` printed `FAILED: Can't locate revision identified by '0063'` and `deploy aborted: migrations
failed; the previous app keeps running`, and the script exited 1 (it also writes a `pre-<tag>.sql.gz` of the migrated
database first), so the app is not touched. Start the old image directly, with no migration step (the schema stays as it is;
migrations are expand only, so the old image runs on it):

```sh
eval "$(./deploy/deploy-live.sh --print-env | sed 's/^/export /')"
APP_IMAGE=localhost/invoicebot-app:<old tag> podman compose -p "$COMPOSE_PROJECT" \
    -f deploy/docker-compose.yml -f "$COMPOSE_OVERRIDE" up -d --no-build --force-recreate app
echo <old tag> > "$STATE_DIR/current_tag"
```

The old tag must still be in `podman images` (a deploy keeps the running image and four others). Check `/health`,
then read the notes for the migrations in between: an older image can refuse a new setting or fail on new columns
(see the notes on an unknown setting and on migration `0033` in [erp-modules.md](erp-modules.md#cotizaciones-host-settings-mvp2b-spec-r-q2)). Going back past the chat sign-in also needs two config
lines removed first: see [accounts](accounts.md#connect-google-from-the-chat-r-k42). Restoring the database
([§7](#7-restore-a-backup)) is the last resort, not part of a rollback.

### 7d. Move an expense to the month of its first payment (R-G8, E-D896)

An expense's folder and number `G-YYYY-MM-NN` go by the month of its first payment. One opened before that rule,
or paid later in another month than the one it was opened in, shows up as `wrong_month: fail` in
`reconcile-month-done` (in both months). To fix it:

1. Preview, which writes nothing: `podman exec "$APP" invoicebot expenses-month-move G-2026-12-02`. It prints the
   new number, the folder's new place, the proof files' new names and how many book rows take the new label.
2. Do it: the same command with `--apply`. Bank lines, mail links and tax links follow the expense and are not
   touched; the folder and its files keep their Drive ids.
3. If it stops midway (Drive failed, exit 1), run the same command again, with the number you first typed: each step only does what is
   left. A cancelled expense, one with no payment and one that adopted hand rows are refused with the reason.
4. The labels of rows already on the sheet are rewritten by the bot's own sync within minutes (it holds the book
   lock; this command does not touch the sheet).
5. A folder left behind (for instance of a cancelled expense that held a proof) stays in its month; delete it by
   hand only if it is empty.

### 7e. Number a month's folders from 01 with no gaps (R-G8, E-D897)

Each month's expense folders count from 01 (`G-2026-12-01`, `-02`, ...). A cancelled expense, a trial expense or a
move leaves a gap; `reconcile-month-done` shows it as `number_gaps: fail`, and shows a row still saying PENDIENTE
although its invoice and proof are there as `outdated_names: fail`. Renumbering is a deliberate act, never automatic:

1. Preview, which writes nothing: `podman exec "$APP" invoicebot expenses-month-renumber 2026-12`. Name an open
   trial expense that must not hold a real number with `--retire G-2026-12-01` (repeat the option for more). The
   preview lists each `old -> new` number, the Drive folders that change name, the hand-made folders (they keep
   their number and are never renamed) and the next number.
2. Do it: the same command with `--apply`. A cancelled or retired expense takes a number from 900 up and stays in
   the database with its history; a cancelled expense whose folder holds no file at all goes to Drive's trash, no
   other folder does. A folder whose invoice and proof are there but whose name still says PENDIENTE takes its
   database name back; a really pending one keeps its name.
3. If it stops midway (Drive failed, exit 1), run the same command again, `--retire` included: each step only does
   what is left and a number already retired is skipped. A `--retire` of a number that an earlier run retired while
   another expense holds it now is refused with a message and nothing is written (it is a new request for another
   expense; only a number a person named in `--retire` counts, never one a cancelled expense left). A folder made by hand that shares a number with an expense is refused: rename one of them first.
   If the month changed between the preview and the write (an expense cancelled, moved out or renumbered), the run
   stops without writing: run it again.
4. Run it with the bot quiet (no receipt being filed), and after any `expenses-month-move` of that month: the move
   leaves its own gap until the renumber closes it.
5. The sheet labels are rewritten by the bot's own sync within minutes.

## 8. Postgres is down

1. `/health` answers 503 `{"db": "down"}`, and the uptime monitor alerts.
2. The webhook answers 503 too, so Meta keeps retrying. Leave the webhook on: a 200 would drop the message (R-9.15,
   [details](../../deploy/README.md#postgres-down-the-webhook-answers-503-r-915)).
3. Check the database: `podman ps --filter label=com.docker.compose.project=invoicebot-live`, and
   `podman logs <postgres id>`.
4. Start it again: `podman start <postgres id>`. If the app is unhealthy after that, run `podman restart -t 100 "$APP"`.
5. Messages Meta retried in the meantime are stored once. Jobs that were running are picked up again after their
   lease expires.

## 24. What to look at when something seems stuck (BR-O06 to BR-O10)

Read the log with `podman logs --since 1h "$APP" 2>&1 | grep "<words>"` (`$APP` as in [§1](accounts.md#1-re-authorize-google-and-microsoft)). Lines name the task or job in
plain words. Task failure lines hold only the error class and place (`where`). A traceback or a stored error can hold more
(a job's `last_error`, a dead outbox row's error, a sales file that cannot be filed), so do not paste them in public.

- **A daily job did not run** (backup, retention, housekeeping, padrón, digest, token checks, a module's
  `erp_<module>_<task>`). Grep `daily task`. Each run logs `started`, then `finished` with its seconds, or `failed` or
  `timed out` (over two hours). A failure or timeout also sends the admins BR-O06 with the task's key, once per
  self-alert window for each task. `started` with no end means the app stopped mid-run.
- **A module's periodic task** (mail poll, sync). Grep `periodic task`. It logs the failures in a row (the error's
  class, never its text) and `works again` after the first good run. A run over 15 minutes is stopped. The third failure
  in a row also sends the admins BR-O08 with the task's name, once per self-alert window for each task; fewer than
  three in a row are log only. Look here when mail stops arriving.
- **A tax mail was not filed.** Grep `tax mail`: each failure logs the mail's row id, the error class and place, and
  `gave up` when it stops trying (five failures, or no closed month to file it in); the owner also gets the "no pude"
  message then. A mail parked with a question logs nothing: the owner has the question in the chat.
- **A mail from a listed address was not registered by itself.** Grep `inbox auto receipt failed` or
  `inbox pick-up failed`: each failure logs the mail's row id, the error class and place. The automatic try counts
  three failures, then leaves the mail on its `/correo` card with the "Registrar como gasto" button; the address
  pick-up gives up a mail after five. Neither sends an alert, and neither stops the task.
- **Jobs wait and nothing moves.** The admins get BR-O07 "trabajos atrasados": jobs due for longer than
  `ops.self_alerts.outbox_backlog.max_age_min` while no worker holds any job (the self-check runs every five minutes,
  the first one five minutes after a start). Grep `raised` and `background task` for the cause.
- **Messages do not leave.** The admins get BR-O01 (the outbox backlog); the channel's token may be refused (BR-O03).
- **A background task keeps dying.** Grep `background task`: `died` or `returned`. The supervisor restarts it every few
  seconds and logs each time, with the error class and place. When `selfcheck`, `daily`, `outbox`, `reevaluate`, `menus` or `worker` ends three
  times within an hour, `/health` answers 503 `{"status": "degraded", "db": "ok"}` (it does not name the task) and the
  uptime monitor alerts. No chat alert is sent for this, since the outbox may be the task that is failing. An admin
  types `/salud` in the chat to read which tasks; if the outbox is the one looping, that reply never arrives, so a 503
  with no `/salud` answer means the outbox (check the journal). The record
  is in memory (a restart of the app clears it) and an hour without an end clears it. In `background task` lines module tasks are named
  `erp-<module>_<task key>` (the mail watcher `erp-mail_watch`, the summary `erp-periodic-N`); in `periodic task` lines the
  name has no `erp-` prefix (`<module>_<task key>`, `mail_watch`).
- **A daily job stopped without failing.** The self-check sends BR-O09 when a daily key's last run is over 26 hours
  old, or when it has not run once in 26 hours, both only after the app has been up 26 hours, once per self-alert window for each task. If the self-check
  itself keeps failing, `/health` says so (above).
- **A restore's learned links load.** `podman exec ... invoicebot learned-links-load` (deploy README) runs outside the app's main process, so `podman logs` does not hold its line. It writes the counts to the terminal and one `learned links load: loaded=.. already=.. vetoed=.. differs=.. invalid=..` JSON line on stderr (a warning when a file is invalid, a row differs or the folder is empty; no issuer or file name). A learned link's issue that never reached the ops repo is a dead `github` outbox row (`is dead` below, BR-O01); a failed workflow run shows in that repo's Actions tab.
- **The padrón is old.** BR-O10 when the RUC file was last loaded over 9 days ago (never loaded: no alert).

- **Some failures raise no alert; they are log only.** Grep for the words in quotes:
  - `is dead` (outbox; `dead (permanent)` for a refusal that is not retried): a message that never left. BR-O01 also counts a row given up after failed sends since the last alert, so it alerts once; a row closed because its person lost the area never does.
  - `job N (step) failed, attempt K of 5` (a queue job): `retry in M min` or `parked`. A parked job fails its invoice and
    tells the admins (BR-S03); a job whose worker died twice is parked by `worker X: job N died twice; parking it`.
  - `mail send ... given up after` (a mail the sender could not deliver; the module tells the person in chat) and
    `mail send ... left` (it went); `mail send ... did not go: <class> at <file:line>` (or `failed:`, when the sweep's own step broke) is one sweep that failed and is retried; `mail send ... refused:` is given up at once. A send stuck before either line is waiting for the next sweep.
  - `mail send ... held as a draft`: the ERP mail switch (`send_enabled` and `send_only_to` in the `mail:` block of `erp.yaml`, not `mail.send_enabled` of `config.yaml`) kept the mail in
    Gmail on purpose; it is not an error, and the person who pressed send is told in chat.
  - `inbox: N held mail(s) cleared`: a filing from the Correo screen was cut off (a restart). The list shows its mail
    again after ten minutes; the inbox task (every ten minutes) clears the leftover `linking` state after half an hour.
  - (also) `mail history is gone`, `serving /health only` and the fail-closed channel or SUNAT secret errors at start: the first is
    a mail search since the last check, the others mean no background task runs while `/health` still answers 200 (check the journal after a restart that changed config or secrets).
  - `exports mail ...: N of M offers kept, unverified`: an unverified forwarder's mail raised more offers than the
    limit; the area holders get EM-614 when the day's cap is reached.
  - `sales reply N: files not saved` (warning, retried by the module's periodic task; the person is told once, and the
    admins when the files are given up). While Drive or the mailbox is signed out the run also fails with "needs signing
    in" (it counts no try), so three runs in a row raise the stuck-task alert (BR-O08); a reply that fails for another
    reason logs `sales reply N: files not filed: <error class>` and the ones behind it are still tried.
  - `a supplier's PDF was not saved` and `a quotation was not filed` (warnings, retried by the module's periodic task;
    the person is told CP-196 for the PDF, nobody for the expense filing).
  - `perunio credits not recorded`, `perunio block not recorded`, `sunat: unexpected library failure`: each carries
    the error class and `at file:line`.
  - A periodic task's failure line carries `where` (file and line of the error) as a log field; the text of the error is
    never logged.
  - `after-commit job failed` (a module's follow-up, such as filing or a notice, lost after its message was saved).
    It also tells the owner and the admins (K-033), at most once a day per module; the startup line
    `had after-commit jobs cut off by a restart` does the same for jobs a restart cut off.
- **A task that ends "degraded".** A periodic task that left work undone for a lasting reason (Drive refused or down,
  a mailbox that needs signing in, a mail that keeps failing, a claim or a summary that fails) ends its run with
  `TaskDegraded`, so the log says `periodic task <name> failed: TaskDegraded (n in a row)` and the third in a row sends
  the admins BR-O08. The line before it says the cause: `expenses sync:`, `sales evidence:`, `a supplier's PDF`,
  `exports mail:`, `mail ... not routed`, `daily summary failed`, `receipt claim ... failed`, `accepted but not filed`
  (SUNAT accepted the document, Drive did not take the file; retried every 30 seconds, EM-092 once it is filed). A
  mail send that can no longer be given up also ends the mail watch this way. The expenses daily run does the same
  after its reminder (`expenses daily:`, `expenses invoices:`, `expenses month check:`); being a daily task, it sends
  BR-O06. The mail given up after
  five checks is logged as `given up after`; the alert comes earlier, from the third held check.
  The count is of runs, not of time: a task that runs every few seconds alerts within a minute. A cause that no retry
  fixes (a deleted staged file, a refused folder or mail) alerts again every `realert_hours` until someone fixes it.
- **The padrón** refresh logs its own download and import failures (`padron refresh failed`) as a warning and then fails the daily run (`daily task failed`, task `padron`), so BR-O06 tells the admins the same day; a file over 9 days old alerts as well (BR-O10).

- **A backup that failed** logs `backup stage failed` (the stage, the error class and where) or, when `pg_dump`
  itself failed, `backup dump failed` with its exit code and a `cause` of `auth`, `unreachable`, `missing`, `version`,
  `permission` or `other`. Never what `pg_dump` printed, which can name the host or database.
- **`/reiniciar`** logs `reset started` and then `reset ended` (invoices removed, Drive folders tried and how many of them failed (all of them when no Drive is configured), host
  entries removed) or `reset refused: another one runs`, each with the asking profile. A failure is `reset failed`.
- **Housekeeping** that could not remove folders or samples logs `folders not removed` with how many, the error class
  of the first one (`error_type`) and where it came from (`where`), never a path.

The park and laptop sweeps are periodic tasks too (`periodic task park`, `periodic task laptop`), first run one
interval after a start.

The backup has its own alert (BR-O04), also sent when the last upload is over 30 hours old and a backup run
started after it never finished (the app was killed mid-backup); a night the host was simply off alerts nobody, so a missing
`backup uploaded` line alone is not proof. The disk is BR-O02 and a bad config BR-O05.
