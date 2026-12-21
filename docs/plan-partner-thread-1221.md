# Plan: partner desk build 3, formal thread reply and incoming Spain quotation (2026-12-21)

Brief 1221-1056. Branch `feat/partner-thread-1221`, stacked on `feat/partner-builder-1221` (PR #670); merge only after
#670. Requirements: R-PD10 (draft in the operation's thread), R-PD11 (partner mail), R-Q9, R-Q38. Texts PD-050..PD-061
are in `docs/mockups-partner-desk.md` sections 7-8, editable in /admin. Nothing is sent without the owner's tap; `Enviar`
is the existing sales `Enviar`. Test rigs: `tests/integration/mail_rig.py` (`FakeMail`, `sales_task`), copy the shape of
`tests/integration/test_sales_mail_draft.py`. Fake Drive: a small `Folders` fake as in `tests/unit/test_sale_folder.py`.
Findings from the design read: owner screens run inside admin's handler (partner has no mail seam there, so Gmail and
Drive work goes through `ctx.after_commit`); the operation folder is never created today; `SalesMail.claim` does not
yet skip partner senders.

## Step 1: Sales writes the approved version's draft with the PDF in a given thread `[worker:high: reasoning: touches the draft turn lock, thread registration and the PDF write order]`

Files: `src/invoicebot/modules/sales/partner_draft.py` (new), `src/invoicebot/modules/sales/mail_draft.py`,
`src/invoicebot/modules/sales/api.py`, `tests/integration/test_sales_partner_draft.py` (new).

`mail_draft.Letter` gets `thread_id: str | None = None`; `compose` uses it when set, else `state.thread_id` (existing
tests unchanged). New `partner_draft.write_approved_draft(task, seams, quote_id, thread_id, by) -> ApprovedDraft | None` (a frozen
dataclass: `thread_id`, `subject` (the thread's, as `send._thread_subject`), `count` (messages in the thread), `link`
(`replies.thread_link(seams.account, thread_id)`, or the draft's own link when it has no thread); `None` when the draft
left from Gmail meanwhile or on a Gmail failure). It runs a hand-edit check first: `drive.write` right after an approval
must not read the sheet's old prices as a hand edit (the approved version keeps its prices in the database; read how
`drive._take` decides and make the writer pass), and it works on the `task` of the admin-hosted owner screen, so sales
texts (`VE-202`) must resolve there: under `seams.mail_turns.of(quote_id)`, `drive.write(files_of(task, seams), quote_id, by, names)`, then
`drive.save_pdf`, `compose` with the letter, `replace(draft, files=(MediaFile(pdf.data, "application/pdf", pdf.name),))`,
`mail_draft.save` (which registers the thread to sales). `StorageUnavailable`, `LookupError`, `ValueError` return `None`
and log a warning (the record stays usable, like `keep_draft`). `sales/api.py` exports `request_thread(conn, quote_id)`
(the `sales_mail_requests.thread_id` of the quotation's request, `None` if none), `customer_threads(conn, customer_id)`
(registered request threads of the customer, newest first, at most 8) and `send_button(quote_id, title)` (the existing
`ve_send` button, see `sales/screens.py` `button("send", ...)`).
Tests (`R-PD10`): approve then write the draft: the version stays `approved`, no new `pending_approval` version, no
PD-041; sales texts resolve on a task bound to admin; thread given: draft saved in it with the PDF, thread registered to sales; no thread: draft without
thread; `request_thread` fallback reader returns the request's thread; Gmail down returns None and writes nothing.

## Step 2: A slot gives partner the draft writer `[worker]`

Files: `src/invoicebot/kernel/wiring.py`, `src/invoicebot/modules/sales/module.py`,
`tests/integration/test_partner_draft_slot.py` (new).

Add a `PartnerDraftSlot` to `ModuleDeps` the way `MailSenderSlot` is (one `held` attribute, `None` until sales builds).
`sales.build` fills it with a closure `(task, quote_id, thread_id, by)` over its `Seams` that calls
`partner_draft.write_approved_draft`. A second slot, `PartnerMailSlot`, runs the other way: partner fills it with
`incoming(task, conn, quote_id, mail)` (step 7 uses it), so sales never imports partner. Test (`R-PD13`): building the
modules with sales on leaves a callable in the first slot; with sales off it stays `None`; the second slot is empty
until partner fills it.

Why: `k_mail_threads` keeps one module per thread (`ON CONFLICT DO NOTHING`) and the approved draft registers the
operation's thread to sales, so a partner mail in it is delivered to `SalesMail.message`, not to partner's claim.

## Step 3: Partner store reads and writes the operation's thread and folder `[worker]`

Files: `src/invoicebot/modules/partner/store.py`, `migrations/versions/0086_partner_mail.py` (new, expand only; rechain if
main took 0086), `tests/integration/test_partner_store.py`.

Add `Operation` fields `thread_id`, `folder_id` to the read model if absent and: `get_operation(conn, operation_id)`,
`set_thread(conn, operation_id, thread_id | None)`, `set_folder(conn, operation_id, folder_id)`,
`operation_by_number(conn, number)` (exact `OP-YYYY-NNN`, not closed), `operation_by_thread(conn, thread_id)`,
`operations_open(conn, limit, offset)`, `company_by_address(conn, address)` (active company whose `partner_emails`
holds the address, case-folded). Table `partner_mail(message_id text primary key, thread_id text, company_id bigint not
null, operation_id bigint null, state text not null check in ('held','filed','ignored'), done_at timestamptz null,
created_at timestamptz default now())` and functions `hold_mail`, `file_mail`, `ignore_mail`, `mail_to_do`
(`filed` and `done_at IS NULL`), `mark_done`, each idempotent by `message_id`. Tests (`R-PD10`, `R-PD11`): each function, a closed operation is not matched by
number, an inactive company's address matches nothing, an unknown number returns None.

## Step 4: Texts PD-050, PD-051, PD-052, PD-060, PD-061 and their button labels `[worker]`

Files: `src/invoicebot/modules/partner/texts_es.py`, `src/invoicebot/kernel/readers.py`,
`tests/unit/test_partner_texts.py`.

Add the five texts exactly as in the mock-ups with placeholders `{operation}`, `{subject}`, `{customer}`, `{count}`,
`{file}`, `{quotation}`, `{company}`; button labels: `Enviar` (reuse the sales label text id, do not
duplicate), `No es este hilo`, `Elegir hilo`, `Enviar como correo nuevo`, `Elegir operación`, `Ignorar`,
`No es de esta operación`. Register them in the catalog and add the owner-only ids to the text-id sets in
`kernel/readers.py` so a collaborator never receives them. Respect the label length limits (the label kind) and the
style scan in `tests/unit/test_text_style.py`: add run-time titles there only with a reason. Tests: each text formats
with its placeholders; each label fits a button; PD-050..PD-061 are not in the collaborator's reader sets.

## Step 5: After approval the owner gets the draft in the operation's thread (PD-050 or PD-051) `[worker]`

Files: `src/invoicebot/modules/partner/approve.py`, `src/invoicebot/modules/partner/module.py`,
`tests/integration/test_partner_thread_reply.py` (new).

`partner/module.py` reads the slot from step 2 (`deps`) into `OwnerSeams`-reachable state. In `approve_with_rate`,
after the version is approved, `ctx.after_commit` runs `reply_in_thread(task, quote_id, ...)`: thread =
`store.get_operation(...).thread_id`, else `sales_api.request_thread(conn, quote_id)`, else none; call the slot; if it
returns a saved draft, `store.set_thread` is NOT written (the operation thread is only set by the owner's choice);
notify the owner PD-050 (the thread's subject, count and Gmail link come from the writer's `ApprovedDraft` and the link
goes in the text, as VE-016 does, since a button carries no URL; buttons sales `send_button`, `No es este hilo`)
when the draft sits in a thread, else PD-051 (buttons `Elegir hilo`, `Enviar como correo nuevo`). Slot empty, Gmail
down or `None` result: the owner gets the existing approval notice only and `Enviar` still makes the draft. A second
tap on `Aprobar` changes nothing (existing guard), so no second draft.
Tests (`R-PD10`): operation thread set: draft in that thread, PD-050; none set, request thread registered: that thread;
neither: draft without thread, PD-051; slot empty: no error, no draft; double `Aprobar`: one draft.

## Step 6: `No es este hilo`, `Elegir hilo`, `Enviar como correo nuevo` `[worker]`

Files: `src/invoicebot/modules/partner/screens_owner.py`, `src/invoicebot/modules/partner/thread_pick.py` (new),
`tests/integration/test_partner_thread_pick.py` (new).

Owner screens `nothread` (clears nothing, offers `Elegir hilo`), `pickthread` (lists `sales_api.customer_threads` for
the quotation's customer, one button each, plus new mail) and `setthread` (writes `store.set_thread` for the operation
and rewrites the draft in that thread through the slot via `ctx.after_commit`, then PD-050), `newmail` (rewrites the
draft with no thread, says so). All refuse a non-owner like `return_note` does (PD-070) and a stale tap on another
company's or an already sent quotation answers the stale text and changes nothing. Test (`R-PD10`): each screen, owner
refusal, stale tap after `Enviar`, picking a thread of another customer is refused.

## Step 7: Sales leaves partner senders alone `[worker]`

Files: `src/invoicebot/modules/sales/mail_events.py`, `tests/integration/test_sales_mail_events.py`.

`SalesMail.claim` returns `False` when `mail.sender` (case-folded) is in `partner_emails`, with an `EXISTS` query like
the one `sales/approval.py` uses for `partner_companies`; no import of partner. `SalesMail.message` does the same check
for a message of a sales thread: a verified partner sender is handed to the `PartnerMailSlot` (step 2) instead of
`replies.arrived` (if the slot is empty, record it as a `gmail_sent`-style event and notify nothing). Tests (`R-PD11`):
a verified mail from a partner address is not claimed by sales even when the same address is on a customer card; a
partner mail in a thread registered to a sales quotation reaches the slot and not `replies.arrived`; any other sender
is unchanged.

## Step 8: The partner claimer: verified partner mail matched to an operation or held (PD-061) `[worker]`

Files: `src/invoicebot/modules/partner/mail.py` (new), `src/invoicebot/modules/partner/module.py`,
`tests/integration/test_partner_mail.py` (new).

Uses the `partner_mail` table of step 3. `PartnerMail` is a `MailHandler`: `sent`, `failed`, `bounced` do nothing;
`message` is not reached for sales threads, so partner fills the `PartnerMailSlot` (step 2) with `incoming(task, conn,
quote_id, mail)`, which resolves the operation from the quotation (`sales_quotes.operation_id`) and goes through the
same intake as `claim`; `claim` takes a mail only when `mail.verified`, the
sender is a company address (`store.company_by_address`), and it is not already in `partner_mail`. Match: registered
thread (`operation_by_thread`), else the single `OP-\d{4}-\d{3}` in the subject (`operation_by_number`) that belongs to
the sender's company; else store a `held` row and notify the owner PD-061 with `Elegir operación` and `Ignorar`. The
subject and file names are untrusted: never put them into a button title, cut them in the text. A matched mail is
stored as `filed` (the files and draft are step 9) (no thread is registered to `partner`). Claim writes only rows; no Drive or Gmail call inside the claim transaction. `partner/module.py`
sets `Module(mail=PartnerMail(...))` and fills the slot; the periodic task that picks up `store.mail_to_do` rows is
step 9. A thread already registered to sales stays so (`register_thread` does nothing on a second module); partner
finds its operation's mail by `operation_by_thread`, not by `k_mail_threads`. Tests (`R-PD11`): spoofed (unverified) sender goes to the inbox path (not claimed); thread match; subject
number match; subject number of another company's operation does not match (held); no match is held and PD-061 sent
once; same mail offered twice makes one row; registry order: sales claims a customer's mail, partner a company's.

## Step 9: File the attachments of a filed mail in `5_Correos` `[worker]`

Files: `src/invoicebot/modules/partner/mail_files.py` (new), `src/invoicebot/modules/partner/mail.py`,
`src/invoicebot/modules/partner/module.py`, `tests/integration/test_partner_mail_files.py` (new).

The periodic job takes each `filed` row not done: ensure the operation folder (`folders.ensure_folder(operations_folder_id,
numbers.folder_name(number, customer_name))`, then `store.set_folder`), read `mail.attachments`, keep PDFs and images
whose bytes agree with their type (`kernel.files.agrees`) and `len(data) <= sale_folder.MAX_BYTES`, save each with
`sale_folder.save(..., subfolder=sale_folder.MAIL, reuse_same=True)` so a retry duplicates nothing, then return `Filed(saved_names, left_out_names)` to the job, which step 10 completes (the row is not marked done here). Drive down: leave the row for the next run. `partner/module.py` wires `deps.folders` and
`erp.operations_folder_id`; without them partner stays on but files nothing and the owner is told once.
Tests (`R-PD11`): PDF saved in `5_Correos` of the operation's folder; oversized file and wrong type left out and listed
in `left_out`; retry after a Drive failure saves once; no folder seam: no crash, owner told once.

## Step 10: The reply draft and the owner's PD-060 `[worker]`

Files: `src/invoicebot/modules/partner/mail.py`, `src/invoicebot/modules/partner/module.py`,
`tests/integration/test_partner_mail_reply.py` (new).

After step 9 the job writes a Gmail draft reply in the mail's thread (no PDF attached, the owner writes the body; use
`CompanyMail.save_draft` with the send id first, R-Q9), marks `done_at`, and notifies the owner PD-060 with the saved
file name, a line of the left-out files when any, the draft's Gmail link in the text, and buttons sales `Enviar`-style
send (the kernel send of this draft, switch respected) and `No es de esta operación`. Gmail down: leave the row, no
notice. Tests (`R-PD11`): verified mail with a PDF: saved, draft in the thread, PD-060 once; left-out files named;
Gmail down: retried next run with one draft only; the bot sends nothing by itself.

## Step 11: `Elegir operación`, `Ignorar` and `No es de esta operación` `[worker]`

Files: `src/invoicebot/modules/partner/screens_owner.py`, `src/invoicebot/modules/partner/mail.py`,
`tests/integration/test_partner_mail_pick.py` (new).

`pickop` lists open operations of the mail's company (`store.operations_open` limited to that company), `setop` files the
held mail to the chosen operation (state `filed`, so step 9 runs) and registers the thread, `ignore` marks it `ignored`,
`notop` (on PD-060) marks the filed mail `ignored` and unregisters nothing already sent. Owner only; stale taps change
nothing. Tests (`R-PD11`): choose an operation files it and then the draft and PD-060 follow; ignore; `No es de esta
operación`; a stale tap after choice; another company's operation is not offered or accepted.

## Step 12: Send and payment cases on the approved draft `[worker]`

Files: `tests/integration/test_partner_send_flow.py` (new).

Tests only, no code change expected (a failing test names a gap to fix before going on). `R-PD10`: the owner's `Enviar`
twice sends one mail; with `mail.send_enabled` off the mail stays a Gmail draft with the SEND_OFF text; a payment that
arrives on the operation's thread is linked to the quotation and its payer is the customer; a verified partner mail in
the operation's registered thread takes the partner path, not a customer reply (R-Q38).

## Step 13: Spec, mock-up and deviation sync `[worker]`

Files: `specs/erp/partner/spec.md`, `docs/mockups-partner-desk.md`.

Add the test-table rows for the cases of steps 1, 5, 6, 8, 9, 10 under their IDs, record the tables
`partner_mail` and the sales slot in the Data section, note in the spec that the operation folder is created at the first filed mail, not at the operation, as a deviation for
the owner to settle (the spec said "created with the operation"; no decision ID is taken here, the PR body lists it), and
mark PD-050..PD-061 as built. Docs only.

## Finish

The finish review runs `py-code-reviewer` on the whole diff and `py-security-auditor` (untrusted mail, attachments and
file names), both read-only. Merge only after #670 is merged and this branch is rebased on main; rechain migration 0086
if main took it.
