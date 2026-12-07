# Plan: the WhatsApp webhook follows the tunnel (D237)

The public address is a Cloudflare quick tunnel (new URL on every start) with Tailscale Funnel as fallback. The watch
(D201) re-points Telegram; WhatsApp's callback was set by hand in Meta, so a tunnel restart silenced WhatsApp.

Checked read-only against the live app (2026-12-07): `GET debug_token` with the WhatsApp token returns `data.app_id`
(string); `GET /{app id}/subscriptions` with the app token returns `data[]` of `{object, callback_url, active,
fields: [{name, version}]}`.

## Step 1: Graph calls for the app callback `[inline: owner said no mk-exec]`

Files: `src/invoicebot/channels/whatsapp/setup.py` (new), `src/invoicebot/channels/whatsapp/client.py`,
`tests/unit/test_whatsapp_setup.py` (new).

- `CallbackApi.callback_url` returns the registered URL of object `whatsapp_business_account`, `""` when there is none.
- `CallbackApi.register` keeps the subscribed fields, adds `messages`, POSTs object, callback_url, verify_token and
  fields in the form body, and retries the POST while Meta cannot verify a fresh URL.
- `is_callback_url(url)` accepts only `https://<host>/webhook/whatsapp`.
- The app id must be digits before it enters a path. Errors never carry a token, secret or request URL.

Test: `uv run pytest -q tests/unit/test_whatsapp_setup.py`

## Step 2: `invoicebot whatsapp webhook` `[inline: owner said no mk-exec]`

Files: `src/invoicebot/cli.py`, `src/invoicebot/wiring/whatsapp.py`, `tests/unit/test_cli_whatsapp.py` (new).

- `--info` prints `url: <callback_url>`; `--url <https url>` registers it.
- Exit 4 when the config has no WhatsApp channel, 1 on a Graph failure, 2 on a missing secret or a bad URL.

Test: `uv run pytest -q tests/unit/test_cli_whatsapp.py tests/unit/test_cli_telegram.py`

## Step 3: The watch keeps WhatsApp on the tunnel `[inline: owner said no mk-exec]`

Files: `deploy/webhook-watch.sh`, `tests/deploy/test_webhook_watch.sh`.

- After the Telegram work, however it ended, compare WhatsApp's callback with the current tunnel URL and re-point
  only when it differs. The exit code stays Telegram's.
- Exit 4 from the CLI: silent. Any other failure: logged and notified.

Cases: off (silent); matching URL (no `--url`); differing URL (one `--url`); after restart, swap and restore
(callback on the final tunnel); `--url` fails (one notify, Telegram calls and exit unchanged); `--info` fails
(one notify, no `--url`); tunnel URL unreadable (logged, no `--url`).

Test: `bash tests/deploy/test_webhook_watch.sh`

## Step 4: Decision and docs `[inline: docs]`

Files: `specs/05-open-questions.md` (D237), `docs/runbook.md`, `deploy/README.md`.

- Both channels follow the tunnel; every new WhatsApp Business Account needs `POST /{waba id}/subscribed_apps`.

Test: `uv run pytest -q tests/unit -k "docs or runbook"`
