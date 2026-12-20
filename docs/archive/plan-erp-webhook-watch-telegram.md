# Plan: the webhook watch also tells the owner on Telegram (question 63)

`deploy/webhook-watch.sh` keeps `notify-send` and also runs `invoicebot telegram alert <reason>` inside the app
container. The command queues BR-O11 to the owner's Telegram through the outbox: no token or free text in argv, and
the script reads no secret. A missing app container (exit 125) still alerts on the desktop only, or not at all.

## Step 1: spec, decision and owner question `[inline: user-facing copy and spec]`

Files: `specs/06-business-rules.md` (row BR-O11 after BR-O10), `specs/05-open-questions.md` (D240),
`specs/03-design.md` (self-alerts line), `docs/owner-questions.md` (question 63 only), `docs/copy-questions.md`.

- BR-O11 text: `🔗 Vigilante del webhook: {reason_desc}. Mira el registro del equipo.`
- Reasons: `stuck` "Telegram sigue sin entregar los mensajes y no pude repararlo"; `died` "falló antes de terminar";
  `whatsapp` "no pude actualizar la dirección de WhatsApp".
- Recipient: the owner only, on Telegram. One alert per reason per `ops.self_alerts.realert_hours`.

Test: none (step 2's parity test covers the row).

## Step 2: the `telegram alert` command `[worker]`

Files: `src/invoicebot/rules/messages_es.py`, `src/invoicebot/rules/catalog.py`, `src/invoicebot/cli.py`,
`tests/integration/test_cli_telegram_alert.py` (new).

- `messages_es.py`: `"BR-O11"` with the step 1 text, and `WEBHOOK_WATCH_REASON_DESC` (keys `stuck`, `died`,
  `whatsapp`) next to `BACKUP_REASON_DESC`. `catalog.py`: the BR-O11 rule, like BR-O10.
- `cli.py`: subparser `telegram alert <reason>`, choices from the dict's keys. In `_telegram`, after the channel
  check and before any secret is loaded: exit 2 (`parser.error`) without `DATABASE_URL` or when the owner profile
  (`cfg.owner.profile`) has no `telegram_user_id`. Otherwise, in one transaction, `claim` the key
  `BR-O11:<reason>` for `cfg.ops.self_alerts.realert_hours` and, when claimed, `queue_message` to
  `Addressee("telegram", cfg.owner.profile)` with `rule_id="BR-O11"`. Print `alert queued` or
  `alert already sent`; exit 0.

Tests (real Postgres, each with its expected result):

1. `alert stuck` queues one BR-O11 outbox row for the owner on telegram with the exact text; exit 0, `alert queued`;
   no HTTP request is made and no age store is needed.
2. A second `alert stuck` inside the window adds no row; exit 0, `alert already sent`.
3. `alert died` right after `alert stuck` adds its own row.
4. Another admin profile gets no row.
5. Owner without `telegram_user_id`: exit 2, no row.
6. `DATABASE_URL` unset: exit 2.
7. Unknown reason: exit 2.

Test: `uv run pytest -q tests/integration/test_cli_telegram_alert.py tests/unit/test_cli_telegram.py tests/unit/test_rules_parity.py`

## Step 3: the script and the runbook `[worker]`

Files: `deploy/webhook-watch.sh`, `tests/deploy/test_webhook_watch.sh`, `deploy/README.md`.

- `telegram_alert <reason>` runs `"$PODMAN" exec "$APP_CONTAINER" invoicebot telegram alert "<reason>"`; a failure
  logs `telegram alert failed` and changes nothing else.
- Call it after the desktop notify (also when that notify fails): `stuck` in `notify_owner`, `died` in `on_exit`,
  `whatsapp` in `whatsapp_failed`. Update the header comment.
- `deploy/README.md`: in the webhook watch section, say both alerts and that a missing app container or database
  sends no Telegram message.

Tests (stubbed podman): both webhooks stuck calls `alert stuck` once; a death calls `alert died` once; a WhatsApp
failure calls `alert whatsapp`; a healthy run and exit 125 call no alert; a failing alert keeps the exit status and
logs `telegram alert failed`; a failing `notify-send` still calls the alert.

Test: `bash tests/deploy/test_webhook_watch.sh`
