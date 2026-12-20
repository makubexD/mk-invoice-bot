# Plan: only the owner, or the person, can link a second channel (question 85 = B, E-D781)

Linking "Vincular WhatsApp" and "Vincular Telegram" is for the owner or the person themself: on the button, on the
press and when the code is opened. Unlinking keeps E-D215. Inviting new people is unchanged.

## Step 1: spec and owner question `[inline: decision wording]`

Files: `specs/erp/mvp0/spec.md`, `docs/owner-questions.md`. Add E-D781 (replaces E-D747's linking rule), point R-K26
and R-K36 at it, mark question 85 decided and 1b replaced.
Test: `git diff --stat`.

## Step 2: split unlinking from linking `[worker]`

Files: `kernel/access.py`, `modules/admin/handler.py`, `modules/admin/person_channels.py`. Add `Roles.may_unlink`
with today's `may_link` body; the unlink paths and the Telegram row gate use it. No behaviour change.
Test: `uv run pytest -q tests/integration/test_admin_whatsapp_link.py tests/integration/test_erp_invites_channels.py`.

## Step 3: narrow linking `[worker]`

Files: `kernel/access.py`, `kernel/invites.py`, `modules/admin/handler.py`, `modules/admin/invite_number.py`.
`may_link(actor, target)` is `actor in (target, owner)`; delete `may_link_telegram` and call `roles.may_link`.
Test: `uv run mypy src && uv run lint-imports` (the integration files are updated in step 4).

## Step 4: tests `[worker]`

Files: `tests/integration/test_erp_invites_channels.py`, `tests/integration/test_admin_whatsapp_link.py`.
For both channels, with real grants:

1. An admin holding every area of the target and more: the card has no "Vincular"; the raw link press stores no
   code and shows the card again.
2. The same for a config admin.
3. The owner sees "Vincular" and can link.
4. An admin on their own card sees "Vincular".
5. A code stored with `created_by` an admin binds nothing when opened (`inv-…` and `/start inv-…`).
6. An admin still sees and can use "Desvincular" on a code-linked channel.
7. An admin can still invite a new person by link and by number; AD-016 offers "Vincular Telegram" to the owner only.

The E-D747 tests are rewritten to E-D781 with flipped expectations, not deleted.
Test: `uv run pytest -q tests/integration/test_admin_whatsapp_link.py tests/integration/test_erp_invites_channels.py`.
