# Plan: late WhatsApp notices cost nothing and are never lost

Owner rule 2026-12-07: no budget, no payment card on the WhatsApp account. Decision E-D220 replaces the paid
fallback of R-1.10 and BR-S04. All steps are inline: the owner excludes `mk-exec`.

Order outside the 24 h window (also when Meta answers 131047):

1. Paid templates switched on in /admin and a template covers the message: send it. Meta refusing it falls through.
2. The person is reachable on Telegram: the row moves to Telegram.
3. Otherwise the row is held and goes out free when the person next writes on WhatsApp.

A held row stays `pending` with a far `run_after` and `last_error = 'held'`, so retention, review-file and
chat-document protection already cover it. No migration.

## Step 1: hold, move and release in the outbox `[inline: owner excludes mk-exec]`

Files: `queue/held.py` (new), `queue/outbox.py`, `config/models.py`, `ops/selfcheck.py`,
`tests/integration/test_outbox_held.py` (new).

- `OutsideWindow` exception; `OutboxSender` takes a `HoldPolicy` (channels that reach a person any time, the limits,
  an overflow callback).
- Release: held rows of a recipient who wrote since the hold; first `held_release_batch` now, the next ones every
  `held_release_spacing_min`.
- At most `held_notices_max` held per recipient; the oldest becomes `dead` and the admin is told.
- BR-O01 does not count held rows.

Test: `uv run pytest -q tests/integration/test_outbox_held.py`

## Step 2: the WhatsApp transport sends nothing paid by default `[inline: owner excludes mk-exec]`

Files: `channels/whatsapp/transport.py`, `store/invoices.py`, `tests/integration/test_whatsapp_transport.py`.

- `paid_templates: Callable[[], bool]`, default off. Documents and uncovered messages raise `OutsideWindow`.
- The window counts as closed 5 minutes early: Meta reports a late 131047 only by status webhook, which is not read.

Test: `uv run pytest -q tests/integration/test_whatsapp_transport.py`

## Step 3: wire the Telegram fallback and the overflow alert `[inline: owner excludes mk-exec]`

Files: `wiring/channels.py`, `wiring/telegram.py`, `wiring/whatsapp.py`, `app.py`, `rules/messages_es.py`, their tests.

Test: `uv run pytest -q tests/unit/test_wiring_telegram.py tests/unit/test_wiring_whatsapp.py`

## Step 4: the switch in /admin `[inline: owner excludes mk-exec]`

Files: `modules/admin/api.py`, `modules/admin/settings.py` (new), `kernel/live_settings.py`,
`modules/admin/settings_screens.py`, `modules/admin/texts_es.py`, `app.py`, tests.

- Ajustes → WhatsApp → "Avisos pagados": No (default) or Sí.

Test: `uv run pytest -q tests/integration/test_admin_paid_templates.py`

## Step 5: specs and runbook `[inline: owner excludes mk-exec]`

Files: `specs/02-requirements.md` (R-1.10, R-9.3), `specs/06-business-rules.md` (BR-S04), `specs/03-design.md`,
`specs/04-tasks.md` (S0.7, S2.8), `specs/01-research.md`, `specs/erp/admin/spec.md` (E-D220), `docs/runbook.md`.

Test: `git diff --stat`
