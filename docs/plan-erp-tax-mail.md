# Plan: tax month from the accountant's mail and the bank line

Brief: `backlog/claimed/1228-2359-expenses-1228-2355-tax-month-from-mail-and-bank-line.md`. Spec: `specs/erp/tax/spec.md`
(R-TX2 amended, R-TX13 to R-TX19, E-D874, E-D875) and `specs/erp/mvp4a/spec.md` (E-D876). Every name, address and
amount in code, tests and specs is synthetic (`config/example.yaml`). The DeepSeek worker is off: every step is
inline. Own tests, ruff, mypy, lint-imports; CI runs the suite. Reviews: `py-code-reviewer` on each PR;
`py-security-auditor` on PRs B, C and E (untrusted mail and PDF). No deploy. New texts IM-120 to IM-139 are in
`modules/tax/texts_es.py`. Tests are one file for each module: `test_tax_mail.py` (rule, proof, search),
`test_tax_proposal.py`, `test_unknown_proposal.py`.

PRs: A spec and plan; B steps 1 to 4 (settings, reading, the mail table, the claimer and filing); C step 5 (the
proof); D steps 6 to 8 (the proposal port and the one tap); E steps 9 and 10 (either order, the search, docs).

## Step 1: the three settings `[inline: worker unavailable]`

Files: `modules/tax/settings.py`, `modules/tax/module.py`, `modules/tax/texts_es.py`, `tests/unit/test_tax_settings.py`.
Add `mail_senders` and `mail_subject_words` (comma-separated text, default empty and `Impuesto`) and `payment_name`
(default "Pago impuestos SUNAT"), as `TextKind` /admin settings with IM-120+ texts, `owner_only=True`. The model
validator parses them to tuples; a sender is a bare address (`is_mail_address`) or `@domain` (a small domain check).
Test: `uv run pytest -q tests/unit/test_tax_settings.py` (defaults; bad address; domain form; blanks dropped; empty
senders).

## Step 2: read a guide: month and amount `[inline: worker unavailable]`

Files: `modules/tax/guide_read.py`, `tests/unit/test_tax_guide_read.py`.
Before fixing the patterns read one real guide's text locally and read-only (PRIVATE.md samples; never copied into the
repo): "Total" and "Importe a pagar" are guesses. Pure functions: `month_of_subject`, `month_of_text(text, name)` and
`amount_of_text(text)`, which returns a `Decimal` only when exactly one distinct value fits the strict pattern.
Test: `uv run pytest -q tests/unit/test_tax_guide_read.py` (every month name; two years; no month; one amount; two
different amounts gives None; thousands separator; no number; letters in the number).

## Step 3: the mail table, the thread helper and the claimer `[inline: worker unavailable]`

Files: `migrations/versions/<next>_tax_mail.py`, `modules/tax/mail.py`, `kernel/mail_threads.py`, `modules/tax/module.py`.
Expand-only table `tax_mail_files` (message id unique, thread id, received at, subject month, state, attempts) and a
public kernel helper `register_thread(conn, thread_id, module)` (the private SQL of `kernel/mail_send.py` moves into
it). `TaxMail.claim` implements `MailClaimer` (R-TX13): sender, `verified`, not sent, not spam or trash, a PDF, a
subject word. It writes one `tax_mail_files` row and registers the thread; it does no network work. Wired only while
`tax` is on.
Test: `uv run pytest -q tests/integration/test_tax_mail.py` (right mail stored once; wrong sender, unverified, no PDF,
no subject word, company-sent, spam: not claimed; the same mail twice one row; module off: not claimed).

## Step 4: file a taken guide `[inline: worker unavailable]`

Files: `modules/tax/mail.py`, `modules/tax/screens_mail.py`, `modules/tax/texts_es.py`, `tests/integration/test_tax_mail.py`.
A periodic pass (the bank `file_mails` pattern, five attempts) reads each waiting row: the PDF text through
`ModuleDeps.reader` with the `mail_pdf_bytes` cap, month and amount from step 2, upload with
`api.upload_mail_files` (no transaction open), then one transaction records the file, month, amount and the mail's
date and id, and tells the admin: IM-121, IM-122, IM-120 (month disagrees or missing: save nothing, ask), IM-125 (a
guide already there: Reemplazar or Dejar la actual) or IM-126 (a different typed amount). Buttons live in
`screens_mail.py` under the tax prefix; the pending choice is the row's state.
Test: `uv run pytest -q tests/integration/test_tax_mail.py` (guide saved and amount said; unreadable amount asks;
subject and guide month disagree asks; second guide asks to replace, both answers; differing typed amount asks, both
answers; a restart between claim and filing loses nothing; five failures end it).

## Step 5: the proof `[inline: worker unavailable]`

Files: `modules/tax/mail.py`, `kernel/mail_watch.py`, `kernel/registry.py`, `tests/integration/test_tax_mail.py`.
`TaxMail.message` handles a registered thread: a company-sent mail with a PDF, JPG or PNG is saved as the proof of
the month of the thread's latest guide row received before it (R-TX15); a received mail from an R-TX13 sender is
claimed as in step 3. The handler may say "not mine" and `MailWatch._deliver` then passes the mail on to the inbox
keeper, so a registered thread no longer swallows other mail.
Test: `uv run pytest -q tests/integration/test_tax_mail.py` (own reply image saved as proof of the right month; one
thread with two months: the proof goes to the latest guide before it; same file twice reuses Drive; own reply with no
file ignored; a received mail from an outsider reaches the inbox; another module's thread unchanged).

## Step 6: the proposal port and the held line `[inline: worker unavailable]`

Files: `kernel/wiring.py`, `modules/expenses/line_proposals.py`, `modules/expenses/unknown.py`, `modules/expenses/screens_unknown.py`.
A `LineProposer` Protocol (`propose(conn, line) -> Proposal | None`, `held_keys(conn) -> set[str]`) held in a `ModuleDeps`
slot, like `tax_seams`; nothing registered means today's behavior. `unknown` asks the proposers before
`send_question`, and a periodic `offer_asked` pass offers every line already asked and unanswered; when one proposes,
the old question is closed. Held lines are skipped by `ask_next`, `pending_question`, `month_counts`,
`first_of_month`, `next_in_month`, `_skip`, `unheld` and the receipt candidates (R-G58), and an old button of the
question answers as stale (`_open_line` checks). The open proposal takes the E-D737 slot. Migration: `tax_proposals`
(line key, month, message ref, state open/done/refused) is created in step 7; this step only reads `held_keys`.
Test: `uv run pytest -q tests/integration/test_unknown_proposal.py` (no proposer: as today; proposal sent instead of
the question; an asked line is offered and its old buttons go stale; a held line is not asked, listed, counted or
picked by a receipt; one question slot).

## Step 7: the tax proposer `[inline: worker unavailable]`

Files: `migrations/versions/<next>_tax_proposals.py`, `modules/tax/proposal.py`, `modules/tax/module.py`, `modules/tax/texts_es.py`.
Implements R-TX16: a SUNAT soles outflow line equal to exactly one unpaid month, dated on or after the guide mail
(step 4's stored date), is proposed with IM-123 ("Sí, registrar", "No es eso") under the tax prefix; the stored row
finds the proposal on the tap. A refused line is never proposed again. Registers only while `tax` is on.
Test: `uv run pytest -q tests/integration/test_tax_proposal.py` (one month fits; two fit: nothing proposed; a cent off;
not SUNAT; dollars; inflow; the line before the guide mail; refused never again; module off).

## Step 8: one tap writes the row, the link and the answer `[inline: worker unavailable]`

Files: `modules/expenses/screens_unknown.py`, `modules/expenses/api.py`, `modules/tax/proposal.py`, `tests/integration/test_tax_proposal.py`.
Do not recompose the answer by hand: one expenses door runs the existing answer path (`env.lock`, `after_commit`, then
`ask_next` and `book.append_pending`, so the Sheet row follows) with a hook that calls `records.link_month` in the
same transaction. "Sí, registrar" calls it with `payment_name`; "No es eso" marks the proposal refused and sends the
plain question.
Test: `uv run pytest -q tests/integration/test_tax_proposal.py` (yes writes row, link and answer and the month reads
"falta la constancia" or "completo"; the Sheet row is queued; a double tap writes once; no gives the plain question;
nothing is written before the tap).

## Step 9: either order `[inline: worker unavailable]`

Files: `modules/tax/mail.py`, `modules/tax/proposal.py`, `tests/integration/test_tax_proposal.py`.
After a guide is saved with an amount, offer every open line that fits (asked or not) to the proposer (R-TX17); a line
loaded later is offered by the periodic pass.
Test: `uv run pytest -q tests/integration/test_tax_proposal.py` (guide after the line proposes; a line already asked
and unanswered gets the proposal and its old buttons go stale; nothing fits: no message).

## Step 10: "Buscar en el correo" and the docs `[inline: worker unavailable]`

Files: `modules/tax/search.py`, `modules/tax/screens.py`, `migrations/versions/<next>_tax_searched.py`, `docs/platform-map.md`.
`search_since` (90 days) plus `CompanyMail.read` and `attachments` apply the R-TX13 rule, because `MailSearch.find`
returns no `verified`. It runs as a job outside any transaction and `ask_next`'s lock. A found guide goes through step 4
and step 9, and the thread's later own-sent files become the proof (`thread_messages`). The month card button runs it
for that month; the automatic run is once for each line (a column or table `tax_searched`) when a SUNAT line fits no
month. Nothing found says IM-124. Update `docs/platform-map.md`, the tax part of `docs/manual/turn-on.md` and the
decision-flow table if it names tax.
Test: `uv run pytest -q tests/integration/test_tax_mail.py` (an old mail is found and saved; its thread's later
own-sent image becomes the proof; the found guide proposes against an asked line; nothing found says so; a line that
fits no month searches once; no sender set: nothing runs).

## Changes made while building PR D (steps 6 to 9)

The proposal port of step 6 was not built. A smaller path does the same work: the kernel holds a bank line
(`kernel/line_holds.py`, table `k_line_holds`) and every place that skips a receipt's line now skips a held one
too (`capture_store.taken_lines`); `unknown.ask_next` treats an open hold on an unanswered line as the open
question. The tax module's own periodic pass (`tax_proposals`, every minute) reads the open bank lines and
proposes, which covers step 9's either order within a minute; nothing in expenses names tax. Expenses gives tax
two doors, `answer_line_by_name` (the usual answer path with a hook in the same transaction) and
`ask_line_again`. Migration `0098` holds `k_line_holds` and `tax_proposals`.
