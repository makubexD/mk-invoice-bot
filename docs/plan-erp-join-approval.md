# Plan: people join the bot with the owner's approval

Owner 2026-12-07: only with their approval, on Telegram and WhatsApp, nothing paid. This is the first of two PRs;
receipt users (capture for an approved person) get their own plan after the owner's answers. All steps are inline:
the owner excludes `mk-exec`.

Migration `0035` chains on `0033` (rechained at the finish, after `erp/quotations-a` merged as #158).

## Step 1: spec and constitution `[inline: owner excludes mk-exec]`

Files: `specs/erp/mvp0/spec.md`, `specs/00-constitution.md`.

- R-K27: WhatsApp invite and link answers give `https://wa.me/<whatsapp_bot_number>?text=inv-<code>` (new
  `erp.yaml` key); without the key, the code as today. R-K28: failed codes are limited per sender. R-K29: unlink,
  and one open link code per person. R-K30 to R-K33: request to join, what it stores, its limits, the decision.
- E-D221: an invite code needs no WhatsApp user id when the number is free; a link code still does.
- E-D222: codes stored as HMAC-SHA256 of `code:<code>` with `sender_hash_key`; codes open at deploy stop working.
- E-D223: 5 failed codes per sender in 24 h, then codes are ignored. No global limit: a stranger could use it to
  block real invites. A failed code is never a join request.
- E-D224: the one answer to an unknown sender goes straight through the channel client (extends E-D011), free
  because their message just opened the window.
- E-D225: the request keeps the channel profile name so the owner knows who asks; never the message.
- P6 amendment, "Amended 2026-12-07".

Test: `git diff --stat`

## Step 2: the invite tests pass after the admin channel tests `[inline: owner excludes mk-exec]`

Files: the test file or fixture that leaks state.

Test: `uv run pytest -q tests/integration/test_erp_admin_channels.py tests/integration/test_erp_invites_channels.py`

## Step 3: keyed code hashes and the attempt limit `[inline: owner excludes mk-exec]`

Files: `migrations/versions/0035_join_requests.py` (both tables), `kernel/people.py`, `kernel/store.py`,
`kernel/invites.py`, `kernel/context.py`, `kernel/wiring.py`, `modules/admin/handler.py`, callers and tests.

- `hash_code(key, code)`; the key arrives in `KernelServices`.
- Cases: the stored hash is not the SHA-256 of the code; five wrong codes then a right one does nothing, on both
  channels; the same after 24 h works.

Test: `uv run pytest -q tests/integration/test_erp_invites_channels.py tests/integration/test_erp_whatsapp_codes.py`

## Step 4: the WhatsApp invite is a link `[inline: owner excludes mk-exec]`

Files: `kernel/config.py`, `modules/admin/{api,handler}.py`, `channels/whatsapp/parse.py`, `kernel/invites.py`,
`config/` example, tests.

- Cases: with the key, both buttons answer the wa.me link (AD-012); without it, AD-095; an invite from a numbered
  sender without a user id adds them; a link code without a user id does nothing; no user id and a taken number does
  nothing and leaves the invite unused.

Test: `uv run pytest -q tests/integration/test_erp_whatsapp_codes.py tests/unit/test_whatsapp_parse.py`

## Step 5: unlink a WhatsApp `[inline: owner excludes mk-exec]`

Files: `store/whatsapp_ids.py`, `kernel/store.py`, `modules/admin/{handler,texts_es}.py`, tests.

- A person with a code-linked WhatsApp shows "Desvincular WhatsApp" in place of "Vincular WhatsApp" (E-D215's rule
  for who may). A new link code ends the person's earlier unused ones.

Test: `uv run pytest -q tests/integration/test_erp_whatsapp_codes.py tests/integration/test_erp_admin_channels.py`

## Step 6: an unknown sender asks to join `[inline: owner excludes mk-exec]`

Files: `kernel/join_requests.py` (new), both parsers and webhooks, `wiring/{telegram,whatsapp}.py`,
`kernel/config.py`, `kernel/texts_es.py`, tests.

- Cases, both channels: one answer (K-017) and one owner notice with Aprobar / Rechazar through the outbox; a second
  message does nothing; no message text in any table; over the pending or daily limit nothing happens; an expired
  request is purged; ERP or admin off: ignored as today; groups and reactions ignored.

Test: `uv run pytest -q tests/integration/test_erp_join_requests.py`

## Step 7: approve or reject `[inline: owner excludes mk-exec]`

Files: `modules/admin/join.py` (new), `modules/admin/{handler,texts_es}.py`, `kernel/join_requests.py`, tests.

- Aprobar, areas (business only, R-K22), then the person is added and welcomed; the name is asked only when the
  channel gave none. Rechazar erases name and address and the sender is never asked about again. The buttons work
  without an open conversation; a second or late press says the request is answered.

Test: `uv run pytest -q tests/integration/test_erp_join_requests.py`

## Finish notes

Done 2026-12-07. Full suite: 8,407 passed, 1 pool timeout in `test_cli_auth.py` that passed on rerun; coverage
94.01%. No deploy.

For the PR body:

- Migration `0035` chains on `0033`.
- Codes open at the deploy stop working (E-D222).
- `whatsapp_bot_number` is noted in `config/erp.example.yaml` and the runbook; the coordinator adds it to the live
  `erp.yaml` at deploy, with or after the new image.
- `erp/whatsapp-free-notices` also edits `test_erp_admin_channels.py`: expect a small conflict.
- New texts to read: K-017, AD-138 to AD-145.

Known gaps, written down and not fixed:

- Without `notices.whatsapp_template`, the welcome of a WhatsApp request approved over 24 hours later is not sent.
- Without the template, if the owner's own WhatsApp window is closed, AD-140 does not arrive, and no `/admin` screen
  lists waiting requests: settle this before turning it on for an owner who prefers WhatsApp.
- AD-140's name and contact stay in the outbox and held messages for the usual retention.
- Failed codes are counted without a lock, so parallel deliveries can pass 5 slightly.
- An approval and a code redeemed for the same sender in the same instant are not serialized.
- While the `admin` module is off, an expired request is not erased.
- A WhatsApp user id learned with a number that now belongs to someone else, writing with no number, is ignored
  instead of getting a request. It gains no access; invite that person again.

Second PR (receipt users), after this one merges, with its own spec and plan. Owner's decisions, relayed by the
coordinator 2026-12-07: the owner's Drive with one folder per person; the company's RUC as buyer; capture and filing
only, none of the owner's personal or work flows; a person sees and corrects only their own, owner and admins see
all. Everything free, set up in `/admin` with no server access. Brief:
`../brief-join-by-approval.md`. ERP code never edits `pipeline/` or `rules/`; capture meets R-K21 today.
