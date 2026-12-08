# WhatsApp senders with a username (no phone number)

A sender with a WhatsApp username can arrive with `messages[].from_user_id` and no `from`. Today `parse.py` drops the
message without a log line. Meta's page "Business-scoped user IDs" (read 2026-12-07): the id is
`CC.<up to 128 alphanumerics>`, always in `from_user_id`; `from` is omitted when the business had no contact with the
phone for 30 days; to send by id the body has `recipient` and no `to`; error 131062 means the message type takes no
id.

Requirements: R-1.2, R-1.9, R-K19, R-K26 (new). Decisions: E-D214, E-D215 (new).

Migration number: `erp/quotations-a` holds an unmerged 0033, so this one is 0034. The branch that merges second
rechains `down_revision`.

## Step 1: specs `[inline: design]`

`specs/02-requirements.md` (R-1.2, R-1.9) and `specs/erp/mvp0/spec.md` (R-K19, R-K26, E-D010 note, E-D214, E-D215).

Test: none (text).

## Step 2: user id bindings `[inline: no worker]`

`migrations/versions/0034_whatsapp_user_ids.py`: `whatsapp_user_ids(user_id PK, profile_id UNIQUE, number, linked_at)`
and `k_link_codes(code_hash PK, profile_id, created_by, created_at, expires_at, used_at)`.
`store/whatsapp_ids.py`: `Binding`, `all_bindings`, `bind`, `unnumbered_user_id`.

Test: `uv run pytest -q tests/integration/test_whatsapp_ids.py`: bind then read; a new id for a profile replaces the
old one; a known id moves to another profile; `unnumbered_user_id` ignores a learned (numbered) binding.

## Step 3: receive `[inline: design]`

`channels/whatsapp/parse.py`, `channels/profiles.py`, `api/webhook.py`, `wiring/whatsapp.py`. The parser reads only
message fields (never `contacts` or a profile name). A known phone wins and teaches the binding; else a binding that
still holds; else unknown (digest). A message that can't be read is logged, with a digest when it has a sender.

Test: `uv run pytest -q tests/unit/test_whatsapp_parse.py tests/integration/test_webhook_user_id.py`: both shapes; both
present; unknown id; binding of a removed profile or changed number refused; bad id format; learned binding stored.

## Step 4: send `[inline: no worker]`

`channels/whatsapp/payloads.py` (`recipient` for an id, `to` for a phone, never both), `transport.py` (phone first,
else the bound id of a person who still exists; 131062 permanent), `wiring/whatsapp.py`.

Test: `uv run pytest -q tests/unit/test_whatsapp_payloads.py tests/integration/test_whatsapp_transport.py`: every builder with
an id; free form, template and document to an id-only person; phone wins; removed person fails permanently.

## Step 5: redeem a code on WhatsApp `[inline: security]`

`kernel/invites.py`, `kernel/store.py`, `kernel/people.py`, `api/webhook.py`, `wiring/whatsapp.py`, `app.py`. An
unknown sender whose whole text is `inv-<code>` redeems a new-person invite or a link code, once. A used, expired or
unknown code gets no answer, only a log line with the digest.

Test: `uv run pytest -q tests/integration/test_whatsapp_invites.py`: new person with and without phone; link an
existing person; second use ignored; expired ignored; redelivery stores nothing twice; inactive target ignored.

## Step 6: admin screens `[inline: user-facing copy]`

`modules/admin/handler.py`, `texts_es.py`: "No tengo su número" under the number question gives an invite code; a
person's screen has "Vincular WhatsApp", which gives a link code.

Test: `uv run pytest -q tests/integration/test_admin_whatsapp_link.py`: both buttons store a hash only and show the
code once.

## Handoff (2026-12-07, after step 5)

From the owner's brief (`../brief-whatsapp-bsuid.md`): never use mk-exec, no deploy, merge on `pr-ready` 0. Tests use
`TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_expenses_test`. Branch
`erp/whatsapp-user-id`. Step 1 went in with the plan commit.

Step 6 notes: `store.create_invite` / `store.create_link_code` / `store.LinkCode` and `AD-096` exist. Still to add:
`AD-095` (placeholder `{invite}`, not `{code}`, which the catalog's samples use for a message code), labels `AD-136`
and `AD-137`, as written in `specs/erp/mvp0/spec.md`. Check the person screen stays within WhatsApp's 10 list rows.

Finish: review with `py-code-reviewer` and `py-security-auditor` (opus, high). Points for the auditor: a link code can
target an admin (the creator is told when it is used); a refused code is not answered; replies go to the phone on file
even when the person wrote by user id. Before merging, check whether `erp/quotations-a` (migration 0033) merged first;
if so, set 0034's `down_revision` to 0033, else tell that lane to rechain.
