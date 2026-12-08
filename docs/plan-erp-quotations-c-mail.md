# Plan: ERP purchases, the rest of the mail work (E5c)

Rest of the coordinator's run on branch `erp/quotations-c-mail`, stopped at the context limit on 2026-12-08. Step 11
of `docs/plan-erp-quotations-c.md` is committed. Rules and preconditions are that plan's; `purchases` stays off, no
deploy, no real mail. Each commit carries two trailer lines: `Plan-Step:` for this file and for the original step.

## State

- Done: E-D357 (forged bounce, cherry-picked `e5d92c85` from `erp/quotations-b-mail`) and Step 11: `send.py`,
  `mails.py`, `mail_records.py` (already has `set_bounced`, `add_event`, `reply`), `mail_events.py` (`bounced` and
  `message` are empty), `MailSenderSlot`, `MailDraft.html`, `ReadMail.snippet`, E-D370, CP-190 to CP-192.
- Tests: `integration/test_purchases_send.py` (`asking`, `state_of`), `purchases_chat.mail_tick`. The first tick
  only sets the mail cursor.
- Next free ids: CP-193, E-D371. `lane-bank` holds E-D357 and E-D358.
- No attachment API was added to the kernel, although `lane-bank` expects to reuse one: tell it.
- Steps 5 and 7 of `docs/plan-erp-quotations-c-2.md` are not to be built: their only way in is CP-046 (R-Q63,
  later versions), which nothing sends. Say so in the PR.

## Step 1: bounces `[inline: never send twice, judgment]`

Files: `modules/purchases/mail_events.py`, `texts_es.py`, `specs/erp/mvp2b/spec.md`,
`tests/integration/test_purchases_bounce.py`. Original: `docs/plan-erp-quotations-c.md#13`.

- `bounced`: lock the request; `set_bounced` (only a "Enviada" one goes back); a `bounce` event whose `message_id`
  is the send id; CP-085 to the sender and the creator, once each, with `{to}` the supplier's quote e-mail and
  `{reason}` CP-520 always (the hook gets no reason; record it as E-D371).
- Buttons: CP-155 `com_addr_<id>`, CP-156 `com_card_<id>`, CP-131 `com_later_<id>`.
- No later mail exists yet, so no "other bounce" text: the step that adds one adds it (same E-D).
- Cases: bounce, correct the address, send leaves one more mail; the same report routed once; a bounce of a
  cancelled request changes and says nothing. A report in `FakeMail`: `add(thread, report=True, bounced_id=...)`,
  the id being the key of `message_ids`.

Test: `uv run pytest -q tests/integration/test_purchases_bounce.py tests/unit/test_purchases_texts.py`

## Step 2: the supplier's reply `[inline: untrusted input, judgment]`

Files: `modules/purchases/mail_events.py`, `replies.py` (the buttons' screens), `handler.py`, `texts_es.py`,
`specs/erp/mvp2b/spec.md`, `tests/integration/test_purchases_replies.py`. Original:
`docs/plan-erp-quotations-c.md#14`.

- `message` with `mail.sent`: a `gmail_sent` event, nothing said (R-Q11).
- Else a `reply` event with the snippet and attachment names (`mail.attachment_names`, already cleaned; keep the
  base name, cap number and length), and the `reply` notice (`notices.send_notice`) to the creator and the admins.
- A name ending `.pdf`: one CP-019 each (at most 5), "Escribir precios" (`com_price_<id>`), CP-121. Else CP-020
  with the snippet cut to fit 1024 characters, "Esperar" (CP-032), "Escribir precios", CP-114 (answers CP-010 with
  the stored snippet). CP-121 answers CP-031. No buttons on a cancelled or rejected request.
- After an order: no "Escribir precios" (`price` takes only open states and later versions are not built) and no
  "Es la factura" (part 2 Step 8 left it out): CP-161 only, answering CP-031.
- Record as E-D372: the type is the file name's, the PDF is not downloaded or sent to the chat, and nothing reads
  it until "Escribir precios" takes the PDF (Step 15's mail part), which will add the attachment port and check the
  content.
- Cases: PDF, two PDFs, text only, a zip, a name with `/` and `..`, a cancelled request, an ordered one, two people
  answering.

Test: `uv run pytest -q tests/integration/test_purchases_replies.py tests/unit/test_purchases_texts.py`

## Finish

- Merge `origin/main` first (`lane-bank` changes `kernel/mail.py`, `mail_send.py`, `company_mail.py`,
  `mail_rig.py`; keep both sides' new fields, and `_draft` must pass both `replaces` and `html` by name).
- Unit tests for `MailDraft.html` (the MIME has both parts, and it survives the stored send) and `ReadMail.snippet`.
- Full gates and `uv run pytest -q --cov` once; `py-code-reviewer` and `py-security-auditor` on Opus.
- PR, merge on `pr-ready` 0. No `Plan-Done` for E5c. In the PR body: `purchases` off and not deployed; steps 5 and
  7 skipped and why; still unbuilt mail parts of steps 10 to 19 ("Ver hilo", "Recordar proveedor", the PDF as the
  quotation, "Confirmar pedido" by mail, "Pedir cambios", later versions, `sale_changed`); R-Q56 allows one request
  mail per request, and a late second report of an already bounced mail would put a resent request back to
  "Borrador".
