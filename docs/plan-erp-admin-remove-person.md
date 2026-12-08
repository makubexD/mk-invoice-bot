# Plan: remove a person in /admin

From the owner's live join test of 2026-12-08. Rules R-K34 and R-K35, decisions E-D440 to E-D443
(`specs/erp/mvp0/spec.md`).

The doubled "¿Qué áreas tendrá …?" needs no change: the live outbox shows one question after "Aprobar" and one after
the tap on "Ventas", which redraws the choices with "✓" (the same as in an invite).

## Step 1: spec `[inline: spec wording]`

Files: `specs/erp/mvp0/spec.md`.

Add R-K34 (removal), R-K35 (a press from someone the bot no longer knows), reword R-K26 and R-K29 (a person who
arrived through WhatsApp is offered neither button), add the texts and E-D440 to E-D443.

Test: `git diff --stat specs/erp/mvp0/spec.md`

## Step 2: the removal in the kernel `[inline: no DeepSeek worker]`

Files: `src/invoicebot/kernel/removal.py`, `src/invoicebot/store/whatsapp_ids.py`,
`tests/integration/test_erp_removal.py`.

`removal.removable(conn, profile_id)` is true for an active `source='db'` person. `removal.remove(conn, profile_id,
now, key_of)` locks the row, deactivates it, clears both addresses, deletes every WhatsApp binding, every grant and
cover they hold, ends covers of their work, expires their link codes, closes their focus and deletes join rows of
their addresses. It returns the holders whose cover ended, or None when there is nobody to remove.

Cases: a Telegram person and a WhatsApp person lose all of it and may file a request again; a config person and an
already removed one give None; a cover of their work ends and names its holder.

Test: `uv run pytest -q tests/integration/test_erp_removal.py`

## Step 3: forget them in memory after the commit `[inline: no DeepSeek worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/context.py`,
`src/invoicebot/kernel/front_door.py`.

`ctx.person_removed(profile_id)`: the front door drops them from `db_senders` after the commit and the Menú refresh;
a failed handler forgets the request. Covered by step 4's tests.

Test: `uv run pytest -q tests/integration/test_erp_front_door.py`

## Step 4: "Dar de baja" on the person's screen `[inline: user-facing copy]`

Files: `src/invoicebot/modules/admin/remove.py`, `handler.py`, `texts_es.py`, `limits.py`,
`tests/integration/test_admin_remove.py`.

Button, confirm step, "Cancelar" back to the person, audit `person_removed`, AD-029 to cover holders, Menú refresh.
More than 10 rows: the last ones go behind "Más".

Cases: offered for a chat-added person; not for the owner, a config profile or oneself, and a forged press does
nothing; confirm removes; an old confirm press does nothing; the removed person's module press answers no access;
the screen never has more than 10 rows.

Test: `uv run pytest -q tests/integration/test_admin_remove.py`

## Step 5: a stale press answers "no access" `[inline: two channel adapters]`

Files: `channels/telegram/parse.py`, `channels/telegram/client.py`, `channels/whatsapp/parse.py`,
`api/telegram_webhook.py`, `api/webhook.py`, `wiring/telegram.py`, `wiring/whatsapp.py`, `kernel/texts_es.py`.

K-020. Telegram answers the press with an alert; WhatsApp gets one text and files no request. Only with ERP and the
admin module on.

Cases: both parsers report an unknown sender's press; both webhooks answer it; with the admin off nothing is sent.

Test: `uv run pytest -q tests/unit/test_telegram_parse.py tests/unit/test_whatsapp_parse.py`

## Step 6: no WhatsApp link for who came by WhatsApp `[inline: no DeepSeek worker]`

Files: `kernel/store.py`, `modules/admin/handler.py`, `tests/integration/test_admin_whatsapp_link.py`.

A database person without Telegram who has written on WhatsApp is offered neither "Vincular" nor "Desvincular", and
an old button of either does nothing.

Test: `uv run pytest -q tests/integration/test_admin_whatsapp_link.py`

## Step 7: records keep the name, mail drops the copy `[inline: no DeepSeek worker]`

Files: `kernel/store.py`, `kernel/mail_send.py`, `modules/sales/records.py`, `modules/purchases/records.py`,
`modules/catalog/screens_prices.py`, `modules/admin/origin.py`.

"Who did it" reads every person's name, active or not. A removed person's e-mail gets no more copies.

Test: `uv run pytest -q tests/integration/test_erp_removal.py`
