# Plan: the two points #150 left open (D237)

Both steps run inline: the owner ruled out mk-exec for this task. No deploy, and no POST to the live Meta app.

## Step 1: retry only what a retry can fix `[inline: owner ruled out mk-exec]`

Files: `src/invoicebot/channels/whatsapp/setup.py`, `tests/unit/test_whatsapp_setup.py`.

`register` repeats the POST only for a network failure, HTTP 429 or 5xx, Meta's temporary codes 1, 2, 4, 17 and 341,
and 2200 (Meta could not verify the callback: the new-tunnel case). Every other answer is raised at once.

Cases: 400/100, 401/190, 403/10, 403/200 and a 200 without `success` give one POST and no wait. 500, 429, 400/2,
400/4 and a connect error are tried again and then succeed. The 2200 tests stay.

Test: `uv run pytest -q tests/unit/test_whatsapp_setup.py`

## Step 2: no credential in a request URL `[inline: owner ruled out mk-exec]`

Files: `src/invoicebot/channels/whatsapp/setup.py`, `tests/unit/test_whatsapp_setup.py`,
`specs/05-open-questions.md` (D237).

The app id comes from `GET /app` with the token in the `Authorization` header, in place of
`debug_token?input_token=<token>`. Checked read-only on the live app on 2026-12-07: same id.

Cases: no request URL holds the token, the app secret or the verify token; at DEBUG no log record of `register` and
`callback_url` holds one.

Test: `uv run pytest -q tests/unit/test_whatsapp_setup.py tests/unit/test_cli_whatsapp.py`
