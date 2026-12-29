# Plan: tax month from the accountant's mail and the bank line

Brief: `backlog/1228-2359-expenses-1228-2355-tax-month-from-mail-and-bank-line.md`. Spec: `specs/erp/tax/spec.md`
(R-TX2 amended, R-TX13 to R-TX19, E-D874, E-D875). Every name, address and amount in code, tests and specs is
synthetic (`config/example.yaml`). The DeepSeek worker is off: every step is inline. Own tests, ruff, mypy,
lint-imports; CI runs the suite. Reviews: `py-code-reviewer` on each PR; `py-security-auditor` on steps 3 to 6
(untrusted mail and PDF). No deploy. Texts IM-120 to IM-139 are new, in `modules/tax/texts_es.py`.

Order of PRs: A (spec and plan), B (steps 1 to 3: settings, rule, month and guide), C (steps 4 to 5: proof),
D (steps 6 to 8: the bank proposal), E (steps 9 to 10: either order and the search, docs).

## Step 1: the three settings `[inline: worker unavailable]`

Files: `modules/tax/settings.py`, `modules/tax/module.py`, `modules/tax/texts_es.py`, `tests/unit/test_tax_settings.py`.
Add `mail_senders` (tuple of bare addresses or `@domain`, default empty), `mail_subject_words` (default
`("Impuesto",)`) and `payment_name` (default "Pago impuestos SUNAT"); register them as /admin settings with IM-120+
texts. A bad address is refused by the validator the bank sender uses (`is_mail_address`).
Test: `uv run pytest -q tests/unit/test_tax_settings.py` (defaults; a bad address; domain form; empty senders).

## Step 2: read a guide: month and amount `[inline: worker unavailable]`

Files: `modules/tax/guide_read.py`, `tests/unit/test_tax_guide_read.py`.
Before fixing the patterns read a real guide's text locally and read-only (PRIVATE.md samples; never copied into the repo); "Total" and "Importe a pagar" are guesses. Pure functions: `month_of_subject(subject)` returns `(year, month)` or None; `amount_of_text(text)` reads one
`Decimal` after "Total" or "Importe a pagar" under a strict pattern and returns None unless exactly one distinct
value fits; `month_of_text(text, name)` finds a month in text or file name.
Test: `uv run pytest -q tests/unit/test_tax_guide_read.py` (every month name; two years; no month; one amount;
two different amounts gives None; thousands separator; no number; letters in the number).

## Step 3: the mail claimer `[inline: worker unavailable]`

Files: `modules/tax/mail.py`, `modules/tax/module.py`, `modules/tax/texts_es.py`, `tests/integration/test_tax_mail.py`. A replacement guide (R-TX14) asks IM-125.
`TaxMail.claim(task, conn, mail)` implements the kernel `MailClaimer` (R-TX13): sender in the settings, `verified`,
not sent or spam/trash, a PDF, a subject word. It saves nothing in the claim itself: it registers the thread in
`k_mail_threads` and queues a job. The job reads the PDF's text through `deps.reading` (`filetext.HelperReader`, the sandboxed helper; tax `build` refuses to start without it) with a size cap, takes month from
step 2, uploads with `api.upload_mail_files` (no transaction open), then records the file, the month and the
amount in one transaction and notifies the admin (IM-121, IM-122 or the month question IM-120). Month in subject
and in the guide disagree: ask (IM-120), save nothing.
Test: `uv run pytest -q tests/integration/test_tax_mail.py` (right sender and subject saves guide and month; wrong
sender; unverified; no PDF; no subject word; subject and guide month disagree asks; amount read and said;
unreadable amount asks; a second guide asks to replace; module off: not claimed; the same mail twice records once).

## Step 4: register the thread for our own replies `[inline: worker unavailable]`

Files: `modules/tax/mail.py`, `kernel/mail_watch.py` (only if needed), `tests/integration/test_tax_mail_proof.py`.
Registering the thread in step 3 lets `handlers[tax].message` see the company's own sends (the mail watch hands a
known thread to its module). Confirm this and add only what is missing.
Test: `uv run pytest -q tests/integration/test_tax_mail_proof.py` (an own-sent reply on a tied thread reaches tax;
a reply on an unknown thread stays dropped).

## Step 5: the proof `[inline: worker unavailable]`

Files: `modules/tax/mail.py`, `tests/integration/test_tax_mail_proof.py`.
`TaxMail.message` saves, for a company-sent mail, a PDF, JPG or PNG of a company-sent reply as the month's proof and tells the admin (R-TX15).
A received mail from an R-TX13 sender is run through step 3 (a replacement guide); any other received mail goes to the inbox as today. A reply with no file is ignored.
Test: `uv run pytest -q tests/integration/test_tax_mail_proof.py` (image saved as proof; no file ignored; a mail
from outside ignored; the same file twice reuses the Drive file).

## Step 6: the proposal port in the bank question `[inline: worker unavailable]`

Files: `modules/expenses/unknown.py`, `modules/expenses/line_proposals.py`, `tests/integration/test_unknown_proposal.py`.
A small `Protocol` and a registry in expenses: before `send_question`, each registered proposer may return a
proposal for the open line (text, buttons, a confirm callback) or None. Nothing registered: the question is as
today. A line with an open proposal is held (not asked again). Needs an expand-only migration: the proposal's state (line key, month, message) in one table; name it in this step. A line already asked and unanswered is also offered to the proposers; when one proposes, the old question is closed so its buttons answer as stale and the pending list drops it (spec: amends R-G45; grep the R-G rules first and stop if one forbids it).
Test: `uv run pytest -q tests/integration/test_unknown_proposal.py` (no proposer asks as today; a proposer's text
is sent instead; the line is not asked twice).

## Step 7: the tax proposer `[inline: worker unavailable]`

Files: `modules/tax/proposal.py`, `modules/tax/module.py`, `modules/tax/texts_es.py`, `tests/integration/test_tax_proposal.py`.
Implements R-TX16: a SUNAT soles outflow line whose amount equals exactly one unpaid month dated on or after the
guide's mail gets IM-123 with "Sí, registrar" and "No es eso". Registers itself only while `tax` is on.
Test: `uv run pytest -q tests/integration/test_tax_proposal.py` (one month fits proposes; two fit asks plain with
tax months first; a cent off asks plain; not SUNAT; dollars; inflow; line before the guide mail; module off).

## Step 8: one tap writes the row, the link and the answer `[inline: worker unavailable]`

Files: `modules/tax/proposal.py`, `modules/expenses/screens_unknown.py`, `modules/expenses/api.py`, `tests/integration/test_tax_proposal.py`.
Do not recompose the answer by hand: add one expenses door that runs the existing answer path (`env.lock`, `after_commit`, then `ask_next` and `book.append_pending`, so the Sheet row follows) with a hook that calls `records.link_month` in the same transaction. "Sí, registrar" calls it with `payment_name`. A second tap is a stale button. "No es eso" sends the plain question.
Test: `uv run pytest -q tests/integration/test_tax_proposal.py` (yes writes all three and the month reads "falta la
constancia" or "completo"; a double tap writes once; no is the plain question; nothing is written before the tap).

## Step 9: either order `[inline: worker unavailable]`

Files: `modules/tax/mail.py`, `modules/tax/proposal.py`, `tests/integration/test_tax_proposal.py`.
After a guide is saved with an amount, look for an open line that fits and propose (R-TX17).
Test: `uv run pytest -q tests/integration/test_tax_proposal.py` (guide after the line proposes; an unmarked book row
fits too; a line already asked and unanswered gets the proposal and its old buttons go stale; nothing fits: no message).

## Step 10: "Buscar en el correo" and the docs `[inline: worker unavailable]`

Files: `modules/tax/screens.py`, `modules/tax/mail.py`, `docs/platform-map.md`, `docs/manual/turn-on.md`. The search uses the existing `MailSearch.find` / `CompanyMail.search_since` and `thread_messages`, not `fetchers/`. "Once for each line" needs a column or table (expand-only migration) naming the line searched.
The month card button runs one search with the R-TX13 rule through `CompanyMail`; the proposer runs it once for a
line that fits no month (R-TX18). The search also reads the later messages of a found guide's thread and saves a company-sent file as the proof. Nothing found says IM-124. Update the platform map (a flow changes), the tax part
of the manual and the decision-flow table if it names tax.
Test: `uv run pytest -q tests/integration/test_tax_mail_search.py` (an old mail is found and saved; its thread's later own-sent image becomes the proof; nothing found
says so; a line fitting no month triggers the search once).
