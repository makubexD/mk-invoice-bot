# The host: restore and stuck checks

Restore a backup, Postgres down, what to look at when something is stuck.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

## 7. Restore a backup

1. Download the latest `db-<date>.dump.age` from the OneDrive backup folder. The matching age identity is kept off
   the bot host.
2. First prove the dump restores: run the [restore drill](../../deploy/README.md#restore-drill-r-911) into an empty
   database on the **dev** Postgres. Record the run in its table.
3. A restore into the live database is not scripted. If it is ever needed, stop the live app first. The drill deletes
   its plaintext, so decrypt the dump again (rehearsed on dev 2026-12-09, the `age` CLI works as well as `pyrage`):

   ```sh
   age -d -i ~/age-backup-identity.txt -o /tmp/db.dump /path/to/db-<date>.dump.age
   createdb -U invoicebot invoicebot_new   # empty; the live one is replaced only after this checks out
   pg_restore --no-owner -U invoicebot -d invoicebot_new /tmp/db.dump
   shred -u /tmp/db.dump
   ```

   As written, these commands reach the **dev** Postgres on `localhost:5432` (the live one publishes no port, [§1](accounts.md#1-re-authorize-google-and-microsoft)):
   that is the rehearsal. For the live database run `createdb`, `pg_restore` (dump on stdin: `podman exec -i` and no file
   argument, e.g. `podman exec -i "$PG" pg_restore --no-owner -U invoicebot -d invoicebot_new < /tmp/db.dump`) and `psql` inside the live Postgres container with `podman exec -i "$PG" ...` (`$PG` is set in [§10](rehearsal.md#10-rehearse-without-whatsapp-d165); or look for it with `podman ps`).

   `pg_restore` newer than the server prints one `transaction_timeout` error and exits 1; that is the only error to
   expect. Check `SELECT version_num FROM alembic_version`, then move the live database aside, rename
   `invoicebot_new` to `invoicebot` and run `./deploy/deploy-live.sh <current tag>`. If it stops with `Can't locate
revision` (the dump is newer than that tag), start the tag
   [by hand](../../deploy/README.md#go-back-to-an-older-tag-by-hand).

4. A nightly dump leaves out the data of `kv` and `padron` (D119). After a restore the padrón is empty until
   [section 9](sunat.md#9-refresh-the-padrón-by-hand) has run, and the `kv` flags (for example the Perunio skip flag) start over.
5. The pre-deploy dump `pre-<tag>.sql.gz` (see [deploy/README.md](../../deploy/README.md#what-the-deploy-does)) is plain
   SQL, not a custom archive, so `pg_restore` cannot read it. Into an empty database:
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
(see the notes on an unknown setting and on migration `0033` in [erp-modules.md](erp-modules.md#cotizaciones-host-settings-mvp2b-spec-r-q2)). Restoring the database ([§7](#7-restore-a-backup)) is the last resort, not part of a
rollback.

## 8. Postgres is down

1. `/health` answers 503 `{"db": "down"}`, and the uptime monitor alerts.
2. The webhook answers 503 too, so Meta keeps retrying. Leave the webhook on: a 200 would drop the message (R-9.15,
   [details](../../deploy/README.md#postgres-down-the-webhook-answers-503-r-915)).
3. Check the database: `podman ps --filter label=com.docker.compose.project=invoicebot-live`, and
   `podman logs <postgres id>`.
4. Start it again: `podman start <postgres id>`. If the app is unhealthy after that, run `podman restart -t 90 "$APP"`.
5. Messages Meta retried in the meantime are stored once. Jobs that were running are picked up again after their
   lease expires.

## 24. What to look at when something seems stuck (BR-O06 to BR-O10)

Read the log with `podman logs --since 1h "$APP" 2>&1 | grep "<words>"` (`$APP` as in [§1](accounts.md#1-re-authorize-google-and-microsoft)). Lines name the task or job in
plain words. Periodic task lines hold only error classes. A traceback can hold more (a daily task's, a job's `last_error`,
a dead outbox row's error, a sales file that cannot be filed), so do not paste a log line or a traceback in public.

- **A daily job did not run** (backup, retention, housekeeping, padrón, digest, token checks, a module's
  `erp_<module>_<task>`). Grep `daily task`. Each run logs `started`, then `finished` with its seconds, or `failed` or
  `timed out` (over two hours). A failure or timeout also sends the admins BR-O06 with the task's key, once per
  self-alert window for each task. `started` with no end means the app stopped mid-run.
- **A module's periodic task** (mail poll, sync). Grep `periodic task`. It logs the failures in a row (the error's
  class, never its text) and `works again` after the first good run. A run over 15 minutes is stopped. The third failure
  in a row also sends the admins BR-O08 with the task's name, once per self-alert window for each task; fewer than
  three in a row are log only. Look here when mail stops arriving.
- **Jobs wait and nothing moves.** The admins get BR-O07 "trabajos atrasados": jobs due for longer than
  `ops.self_alerts.outbox_backlog.max_age_min` while no worker holds any job (the self-check runs every five minutes,
  the first one five minutes after a start). Grep `raised` and `background task` for the cause.
- **Messages do not leave.** The admins get BR-O01 (the outbox backlog); the channel's token may be refused (BR-O03).
- **A background task keeps dying.** Grep `background task`: `died` or `returned`. The supervisor restarts it every few
  seconds and logs each time; the cause is the traceback above it. When `selfcheck`, `daily` or `outbox` ends three
  times within an hour, `/health` answers 503 `{"status": "degraded", "db": "ok", "restarting": ["selfcheck"]}` and the
  uptime monitor alerts: no chat alert is sent for this, since the outbox may be the task that is failing. The record
  is in memory (a restart of the app clears it) and an hour without an end clears it. Module tasks are logged as
  `erp-<module>_<task key>` (the mail watcher as `erp-mail_watch`, the summary as `erp-periodic-N`).
- **A daily job stopped without failing.** The self-check sends BR-O09 when a daily key's last run is over 26 hours
  old, or when it has not run once in 26 hours, both only after the app has been up 26 hours, once per self-alert window for each task. If the self-check
  itself keeps failing, `/health` says so (above).
- **The padrón is old.** BR-O10 when the RUC file was last loaded over 9 days ago (never loaded: no alert).

- **Some failures raise no alert; they are log only.** Grep for the words in quotes:
  - `is dead` (outbox; `dead (permanent)` for a refusal that is not retried): a message that never left. BR-O01 counts only rows still waiting, so a dead row alerts nobody.
  - `job N (step) failed, attempt K of 5` (a queue job): `retry in M min` or `parked`. A parked job fails its invoice and
    tells the admins (BR-S03); a job whose worker died twice is parked by `worker X: job N died twice; parking it`.
  - `mail send ... given up after` (a mail the sender could not deliver; the module tells the person in chat) and
    `mail send ... left` (it went). A send stuck before either line is waiting for the next sweep.
  - `exports issue N: accepted but not filed` (SUNAT accepted the document, Drive refused the file). The filing is retried
    every 30 seconds; the person gets EM-092 only once it is filed.
  - A periodic task's failure line carries `where` (file and line of the error) as a log field; the text of the error is
    never logged.
  - `after-commit job failed` (a module's follow-up, such as filing or a notice, lost after its message was saved).
    Look for these when something is missing and no alert came.
- **A task that ends "degraded".** A periodic task that left work undone for a lasting reason (Drive refused or down,
  a mailbox that needs signing in, a mail that keeps failing, a claim or a summary that fails) ends its run with
  `TaskDegraded`, so the log says `periodic task <name> failed: TaskDegraded (n in a row)` and the third in a row sends
  the admins BR-O08. The line before it says the cause: `expenses sync:`, `sales evidence:`, `a supplier's PDF`,
  `exports mail:`, `mail ... not routed`, `daily summary failed`, `receipt claim ... failed`. The mail given up after
  five checks is logged as `given up after`; the alert comes earlier, from the third held check.
  The count is of runs, not of time: a task that runs every few seconds alerts within a minute. A cause that no retry
  fixes (a deleted staged file, a refused folder or mail) alerts again every `realert_hours` until someone fixes it.
- **The padrón** refresh logs its own download and import failures (`padron refresh failed`) as a warning; only a file over 9 days old alerts (BR-O10).

The backup has its own alert (BR-O04), the disk BR-O02 and a bad config BR-O05.
