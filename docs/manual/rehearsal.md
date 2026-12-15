# Rehearsals and live checks

Rehearse without WhatsApp, live checks, start from zero, live regression, what CI runs.

Shared shell variables (`LIVE_ROOT`, `APP`) and what **reload** means are defined in [the manual index](README.md#conventions).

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
   text on the newest bot message that has a button with it (exit 2 when there is none). Each prints the bot's new and edited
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
[section 16](#16-live-checks-from-the-terminal-d216)), checks every reply and writes a report. Run it from the repo on the host.

```sh
uv run python scripts/regress_telegram.py --reset ~/.config/invoicebot-e2e/scenarios/*.yaml
```

- **Scenarios** are YAML files: a `name` and a list of `steps`. Each step does one thing, `send: <photo>`,
  `text: <text>` or `press: <button label>`, and may add `as_file: true` (send only, keeps the original bytes),
  `expect` and `reject` (substrings that must or must not be in the step's replies, case ignored), and `wait`/`idle`
  in seconds (defaults 60 and 10, as in [section 16](#16-live-checks-from-the-terminal-d216)). A photo path is relative to the scenario file. See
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
  [section 17](#17-start-from-zero-d229) lists. Without that reply no scenario runs. Leave it out to run against the current data.
- **Results.** One line per step, `PASS <scenario>#<n>` or `FAIL <scenario>#<n>: <why>`. A failing step ends its
  scenario, since later steps depend on it; the next scenario still runs. Exit 0 when all pass, 1 when a step or the
  reset fails, 2 when a scenario file, the credentials or the session is wrong (nothing is sent).
- **Timing and limits.** A step's `idle` must be long enough for the bot to finish answering; a late edit of an
  earlier message can still land in the next step. `send` takes only jpg, jpeg, png, webp, pdf or xml, up to 20 MB. A
  run stopped by an error still writes its report (with a `Stopped` section) and exits 1.
- **What the script cannot see.** After a run, the Claude session checks with Chrome or `rclone` (read-only
  `onedrive:` remote): the OneDrive folder of each filed invoice, the Sheet row for flow A, the mail for flow B, and
  the portal page for a portal fetch. Flows blocked on an outside party (the PEBSA portal) stay out of the scenarios.


## 21. What CI runs on a pull request

CI (`.github/workflows/ci.yml`) runs once per pull request and again on every push to `main`. The `Changed paths` job
decides which heavy jobs a pull request needs; a skipped job counts as passing.

| Job                        | Runs on a pull request when it changes                                                                              |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| Docs, fixtures and secrets | always: fixture RUCs, doc links, spec parity tests, Gitleaks, the workflow guard, dependency audit, Bandit         |
| Lint, type-check and test  | anything but Markdown, `docs/` and `specs/`                                                                         |
| Schema compatibility       | `migrations/`, `alembic.ini`, `pyproject.toml`, `uv.lock`                                                           |
| Pester (laptop agent)      | `tests/laptop/`, `scripts/laptop_agent.ps1`                                                                         |
| Helper sandbox (Podman)    | what `deploy/Dockerfile` copies (`src/`, `scripts/`, `migrations/`, `config/`, …), `tests/deploy/`, `tests/golden/` |

A change to `ci.yml` runs every job. Pytest runs in parallel (`-n auto`), each worker on its own database
`<name>_gw<N>_test`; run it the same way locally with `uv run pytest -n auto`.
