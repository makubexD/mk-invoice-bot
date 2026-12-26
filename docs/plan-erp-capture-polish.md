# A captured company receipt opens its expense: five fixes from the first live run

Roadmap: `docs/plan-erp-capture-gastos.md`, whose six phases are merged and live. On 2026-12-26 the owner sent one
real receipt through the whole flow (capture #110, a restaurant factura paid by card with a tip) and it ended well.
The run showed five things to fix, and the owner took all five. This plan builds the four that are code. The fifth
is a host step.

1. A typed vendor name was saved at once. The owner mistyped it and had no step to correct it.
2. The receipt's currency was not read, so a receipt of this issuer can never open with no question (R-G60).
3. "¿En qué categoría?" names no receipt and does not say what to do.
4. The closing message shows two raw links.
5. The test category "PRUEBA" is first in the live list (host step 3).

## Design notes

- **Why the currency was not read.** Capture gives no currency for a receipt read from its QR, so Gastos reads the
  kept PDF (`candidates.pdf_currency`, R-G58). That uses the reader that files a PDF with no XML
  (`pdf_invoice.read_pdf`, R-9.16), which refuses anything it cannot read whole. The PDF of #110 is a ticket: the
  title has the issuer's name, RUC and address, so "FACTURA" and the number come on lines 9 and 10, after the
  eight lines that reader takes as the title, and it ends `PdfUnreadable("number")`. The totals carry no symbol
  ("IMPORTE A PAGAR 112.80"), so the total would fail next. The only place that names the currency is the amount
  in words: "SON: CIENTO DOCE CON 80/100 Soles". Measured with the app's own reader on the live file, which stays
  outside the repo.
- **A second, narrow reading, only for the currency.** The filing reader is not loosened: it decides alone what is
  filed on an expense, and its rules are there for that. `pdf_currency` asks a different question, about a receipt
  capture already holds and SUNAT confirmed: issuer, number and total are known, only the currency is missing. So
  when the strict reading finds no invoice, a new function `pdf_invoice.stated_currency` answers, and only when the
  text holds the issuer's RUC, the company's RUC, the receipt's number (zeros before the number allowed) and its
  total, and names exactly one currency. A currency is named by the amount in words (a line that starts with
  "SON"), by a "moneda" line, or by the symbol of the total itself (the finish review changed this from "any
  amount": see E-D861). Two currencies anywhere in the text, as a word or a symbol, or none named, is no answer, and the receipt is asked about as today. A strict reading that finds this issuer's invoice with another
  number or total still answers None, and so does the text of a credit or debit note: a kept file of another
  receipt must not name this one's currency.
- **The second reading stays linear on a crafted text.** The number is found with the pattern the module already
  has (`reading.DOC`, which needs the hyphen), not with a new one: "an optional hyphen with spaces around it"
  written as a pattern took seconds on a few thousand spaces (plan review, 2026-12-26), and a PDF's text may be
  256 KB.
- **What a wrong currency would cost.** The receipt would look for its payment in the other currency's accounts,
  find none and wait at GA-623 or GA-615, where a person picks the payment. It cannot open a wrong expense by
  itself: that needs a line of the exact total in that currency's account within three days.
- **The typed name is confirmed, the proposed one is not.** "Usar ese nombre" shows the name on the message it is
  under, so the tap is the confirmation. A typed name is repeated back (GA-659) with "Sí, guardar" (GA-660) and
  "Después". To change it the person writes another name: the text says so, and each name written is repeated
  back again. No "Cambiar" button: it would only ask the same question again. Each confirmation has its own
  token (`new_token`), so the "Sí, guardar" under an earlier name is an old button and saves nothing: a draft's
  token is otherwise made once, when the flow starts.
- **The confirmation is a third step of the same flow** (`capconfirm`, after `capcategory` and `capname`). The draft
  keeps the typed name as `typed`. Text written at this step is read as another name. A button of the earlier
  name question shows the confirmation again (`stale` asks the open step again). "Después", "No es un gasto" and a
  receipt that stopped being asked end it as they end the name question: `caplater`, `close_flow` and
  `_still_asked` look at the flow and the receipt, not at the step.
- **The category question names the receipt (GA-661).** GA-007 stays as it is for `/gastos`, where the person has
  just typed what the expense is. The captured flow asks GA-661, "¿En qué categoría registro la {kind} {doc} de
  {issuer}? Elige una." `go_on` has the receipt's row, so it puts `kind`, `doc` and `issuer` in the draft before
  either question. A category question that was open before the deploy has a draft without them and is asked
  GA-007 once more.
- **Links as buttons, as capture's own closing has them.** GA-617, GA-618 and GA-652 lose "Carpeta: {folder_url}
  Libro: {book_url}" and carry two links, "Abrir carpeta" (GA-662) and "Abrir libro" (GA-663). Telegram shows a
  link as a button under the text; WhatsApp writes it as a line, "Abrir carpeta: https://…"
  (`channels/whatsapp/transport.py`), so there the gain is the label and the line break.
- **"Abrir libro", not "Abrir fila".** The link opens the spreadsheet; the text keeps "Fila {row} del libro". A link
  to the row needs the tab's numeric id, which Gastos does not keep: it would be one more call to Google while the
  notice is written, with its own failure to handle. Left out.
- **A task's notice with links is a method of its own.** A module's answer can already carry one link
  (`reply_link`, D194). The closing message is sent by a task, after the commit, and `TaskContext.notify` takes
  only buttons. The task context gains `notify_links`, beside `notify`, as `reply_link` is beside `reply`. A
  keyword `links` on `notify` itself was the first idea and fails `mypy src` in eight files: every caller that
  passes its values as `**values` could then fill `links` with one (plan review, 2026-12-26).
- **No migration, no config key, no new dependency.**
- **Still left out.** `/gastos` asks its own short name for a new vendor (GA-028) and saves what is typed with no
  confirmation: it is not part of this flow and the owner did not ask. A vendor saved under a wrong name is still
  renamed in the catalog. The link to the exact row. A ticket whose amount in words is on a line that does not
  start with "SON" is asked about as today.

## Texts (proposals, built as written; the owner may overrule any)

| Id     | Text                                                                                                                                                                    | Buttons or links               |
| ------ | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------ |
| GA-659 | Voy a guardar a {issuer} como "{name}". Si está bien, toca "Sí, guardar". Si no, escribe otro nombre.                                                                   | "Sí, guardar", "Después"       |
| GA-660 | Sí, guardar                                                                                                                                                             | (button title)                 |
| GA-661 | ¿En qué categoría registro la {kind} {doc} de {issuer}? Elige una.                                                                                                      | the categories, "Después"      |
| GA-662 | Abrir carpeta                                                                                                                                                           | (link title)                   |
| GA-663 | Abrir libro                                                                                                                                                             | (link title)                   |
| GA-617 | Registré la {kind} {doc} de {vendor} en {path}. Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}.                                                   | "Abrir carpeta", "Abrir libro" |
| GA-618 | Registré el gasto de {vendor} en {path}. Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}. La factura quedó sin adjuntar: adjúntala desde el gasto. | "Abrir carpeta", "Abrir libro" |
| GA-652 | Registré la {kind} {doc} de {vendor}, de {total}, en {path}. Pago: {account} el {paid}: {amount}. Fila {row} del libro: {concept}.                                      | "Abrir carpeta", "Abrir libro" |

GA-660 is 11 characters, GA-662 is 13 and GA-663 is 11; a button title holds 20.

## Questions for the owner (the plan builds the defaults)

The owner asked on 2026-12-25 for the recommended answer to be taken for a plan's questions. Each default below is
built; the last step records them in the roadmap, and the final message lists them so one can be overruled.

1. **Which name is confirmed.** Only a typed one. "Usar ese nombre" saves at once, because the button is under the
   name it saves. Default: yes.
2. **How the name is changed.** By writing another one; there is no "Cambiar" button. Default: yes.
3. **The texts** GA-659 and GA-661 as written above. Default: yes.
4. **"Abrir libro"** opens the book, and the text names the row. A link to the row itself is left out. Default: yes.
5. **The currency** is also read from the amount in words, only when the PDF's text holds both RUCs, the number
   and the total and names one currency. Default: yes.
6. **To tell:** `/gastos` still saves a typed short name with no confirmation.
7. **To tell:** the learned link of an issuer becomes a file in the ops repo only when it is approved, which takes a
   second receipt of that issuer with another number: the same receipt sent again is no second proof
   (`store/learned_links.record_proof`). And live cannot open that file yet: its `config.yaml` has no `gaps`
   section, so no issue reaches the ops repo, where the workflow is installed. Turning it on needs the GitHub App
   of D45 (its id, its installation id and the secret `GITHUB_APP_PRIVATE_KEY`), which only the owner can create.
   Host step 6.

## Step 1: the rules and the new texts `[inline: spec wording and user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`tests/unit/test_expenses_texts.py`.

In the spec:

- R-G58 gains, after "with the currency unknown, any account": the currency is capture's; when capture has none it
  is read from the kept PDF, by the reading that files a PDF with no XML (R-9.16) and, when that finds no invoice,
  from what the text itself states: only when the text holds the issuer's RUC, the company's RUC, the receipt's
  number and its total, and names exactly one currency, in the amount in words (the line that starts with "SON"),
  in a "moneda" line or in the symbol of an amount.
- R-G60: the category is asked with GA-661, which names the receipt. A new vendor's short name: "Usar ese nombre"
  saves the proposed one; a typed one is repeated back with GA-659 and saved by "Sí, guardar" (GA-660); a name
  written at GA-659 takes its place and is repeated back; "Después" ends GA-659 as it ends the two questions.
  GA-617 and GA-618 carry the links "Abrir carpeta" (GA-662) and "Abrir libro" (GA-663) in place of the two
  addresses.
- R-G67: GA-652 carries the same two links.
- New decision E-D861, dated 2026-12-26, in a sentence each: the design notes "A second, narrow reading, only for
  the currency", "The typed name is confirmed, the proposed one is not", "Abrir libro, not Abrir fila" and "A
  task's notice with links is a method of its own".
- Section 4: the rows GA-659 to GA-663. The rows of GA-617, GA-618 and GA-652 change in step 6, with the catalog.

In the catalog: the five texts; GA-660, GA-662 and GA-663 join the ids given `LABEL`; `PIECES` gets
`capture_save` (GA-660), `open_folder` (GA-662) and `open_book` (GA-663). In `test_expenses_texts.py`,
`CAPTURE_IDS` runs to 663 and `CAPTURE_TITLES` gets the three pieces. `test_text_style.py` is run, not changed.

Cases (R-G60): each id from GA-612 to GA-663 is in the catalog and equals its spec row; `capture_save`,
`open_folder` and `open_book` fit 20 characters.

Test: `uv run pytest -q tests/unit/test_expenses_texts.py tests/unit/test_text_style.py`

## Step 2: the currency a ticket states `[worker]`

Files: `src/invoicebot/modules/expenses/pdf_invoice.py`, `src/invoicebot/modules/expenses/candidates.py`,
`tests/unit/test_pdf_invoice.py`, `tests/unit/test_expenses_first_pdf.py`.

- `pdf_invoice.stated_currency(text: str, issuer: str, buyer: str, doc: str, total: Decimal) -> Literal["PEN",
"USD"] | None`, public, with a docstring that cites R-G58 and says what it is not (it files nothing). It answers
  None unless all of these hold:
  - the text is no credit or debit note (`_is_credit_note`);
  - `issuer` and `buyer` are both among the `_RUC` matches of the text;
  - one `reading.DOC` match of the upper-cased text gives `doc` (`doc_text` of its series and number, as
    `_is_credit_note` walks them): `FF02-2830` is found in `FF02-00002830` and in `FF02 - 2830`, not in
    `FF02-00012830` or `XFF02-2830`. No new pattern for the number;
  - the text holds the total with two decimals, with or without commas between thousands (`1234.50` and
    `1,234.50`), with no digit or comma right before it, no digit and dot right before it (`S/.112.80` counts,
    `1.112.80` does not) and no digit right after it;
  - the currencies named are exactly one. Named means: `_SOLES` or `_DOLARES` found in a folded line
    (`reading.fold`) that starts with the word `son`, an optional colon after it; the same two patterns in the
    value of a `moneda` line (`_MONEDA_VALUE`, as `_currency_disagrees` reads it); and every `_MONEY` match with
    no letter right before it, whose symbol `S/` is soles and any other is dollars (`MESAS/12` and `R$ 5` name
    nothing). A line or value that names both counts as both.
- `candidates.pdf_currency`: when `_from_text` returns None, answer
  `pdf_invoice.stated_currency(text, ruc, company.ruc, doc, total)`, in the same thread call as the strict reading
  (a crafted text can make either slow). When `_from_text` finds an invoice, the answer is as today: its currency
  when number and total are the receipt's, else None, with no second reading. `_from_text` is also None for an
  invoice of another issuer; the second reading then finds no RUC of the one asked and answers None. The
  docstring says both readings.
- `candidates.py` keeps its six-argument limit: a private helper takes what the thread call needs.

The fixture is a synthetic ticket in `test_pdf_invoice.py`, with the layout that failed and no real value: the
issuer's trade name and legal name on lines 1 and 2, `: <issuer RUC>` on line 3, four address lines, a phone
line, `FACTURA` on line 9, `FF02-00002830` on line 10, the date line, `CLIENTE: <name>`, `: <buyer RUC>`, three
item lines, `SUB TOTAL 112.80`, `OP. GRAVADA 102.08`, `IGV 10.5% 10.72`, `IMPORTE A PAGAR 112.80`,
`SON: CIENTO DOCE CON 80/100 Soles`, `TARJETA 112.80`. The RUCs are the test files' own synthetic ones.

Cases (R-G58), in `test_pdf_invoice.py`, each on that ticket unless said:

- as written, asked FF02-2830 and 112.80: PEN. `read_pdf` on the same text is `PdfUnreadable("number")`, which
  pins why the second reading exists.
- the words line "SON: CIENTO DOCE CON 80/100 DOLARES AMERICANOS": USD.
- asked FF02-2831, or the ticket's number written `FF02-00012830`: None.
- asked 112.90: None. The ticket's only amounts written `1112.80` or `112.805`: None.
- a total of 1234.50 found in a ticket that writes `1,234.50`, and in one that writes `1234.50`: PEN.
- the issuer's RUC missing from the text: None. The buyer's RUC missing: None.
- no words line: None.
- a words line with no currency word ("SON: CIENTO DOCE CON 80/100"): None.
- the words line in soles and a line "MONEDA: DOLARES": None.
- the words line in soles and the total written "S/ 112.80": PEN.
- the words line in soles and an item line with "$ 5.00": None.
- no words line and the total written "S/ 112.80": PEN (the symbol alone names it).
- no words line and the total written "S/.112.80": PEN (the dot of the symbol is not a digit's).
- no words line and an item line "MESAS/12": None. The words line in soles and an item line "R$ 5.00": PEN.
- the ticket with a line "NOTA DE CREDITO" added: None.
- `FF02`, 20,000 spaces and no number after it, added to the ticket: PEN, answered in under a second (a text
  made to be slow).

Cases (R-G58), in `test_expenses_first_pdf.py`, beside the `_Ask` cases:

- `pdf_currency` for the ticket, asked its number and total: PEN.
- `pdf_currency` for the ticket asked another total: None.
- the existing `test_pdf_currency_of_anything_else_is_none` cases still pass unchanged: a text the strict reading
  reads as another receipt names no currency.

Test: `uv run pytest -q tests/unit/test_pdf_invoice.py tests/unit/test_expenses_first_pdf.py`

## Step 3: the category question names the receipt `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py`, `tests/integration/test_expenses_capture_flow.py`,
`tests/integration/test_expenses_capture_channels.py`, `tests/integration/test_expenses_capture_pick_flow.py`,
`tests/integration/test_expenses_capture_other_flow.py`, `tests/integration/test_expenses_capture_drop_flow.py`.

- `go_on` adds `kind`, `doc` and `issuer` (`row.issuer_name or row.ruc`) to the draft before it asks the category
  or the name; `_ask_name` is given that draft and no longer adds `issuer` itself.
- One private function sends the category question for a draft and a first row: GA-661 with the draft's `kind`,
  `doc` and `issuer`, or GA-007 when the draft has no `doc` (a question opened before this change).
  `_ask_category` and `_category_list` both call it, so the next page of categories repeats the same text.
- The module docstring's second paragraph says the category question names the receipt.
- In the five test files every assertion that the captured flow asked `GA-007` becomes `GA-661`. Nothing else in
  them changes.

Cases (R-G60), in `test_expenses_capture_flow.py`:

- the category question of the worked example is GA-661 and its text holds the receipt's kind, number and issuer;
  its last row is still "Después".
- the second page of the categories (the `capcats` button) is GA-661 with the same three values.
- text written at the category question asks GA-661 again.
- a category focus whose draft has no `doc` (set by the test, as a question opened before the change) is asked
  GA-007, and a category picked from it goes on to the name.

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py
tests/integration/test_expenses_capture_channels.py tests/integration/test_expenses_capture_pick_flow.py
tests/integration/test_expenses_capture_other_flow.py tests/integration/test_expenses_capture_drop_flow.py`

## Step 4: a typed name is confirmed `[inline: conversation design]`

Files: `src/invoicebot/modules/expenses/screens_captured.py`, `tests/integration/test_expenses_capture_flow.py`,
`tests/integration/test_expenses_capture_channels.py`.

- A new step `_CONFIRM_STEP = "capconfirm"`.
- `_typed_name` is the text handler of both `_NAME_STEP` and `_CONFIRM_STEP`. A text that
  `names.clean_short_name` refuses asks the name again (`_ask_name`), as today. A name goes to the confirmation
  and is not saved: `_confirm_name` is given `{**draft, "typed": name, "ask": new_token()}` (`new_token` from
  `screens_proof`), so each name written has its own buttons.
- `_confirm_name(ctx, seams, draft)`: `ask_at(ctx, _CONFIRM_STEP, draft)`, then GA-659 with the draft's `issuer`
  and `typed`, and the buttons `choice("capsave", "si", draft["ask"], <capture_save>)` and the flow's "Después".
  It is the `REASK` of the step, so it never renews the token itself.
- A new screen `capsave`: stale unless `pressed(ctx, _CONFIRM_STEP, arg)` answers and the draft has `typed`; then
  `_add_vendor` with that name, which ends as today (the expense, or GA-619 for a RUC SUNAT refuses).
- `_use_proposed` is unchanged: it answers only at `_NAME_STEP`, so its button pressed during the confirmation is
  an old one and shows the confirmation again.
- The module docstring names the confirmation.

Cases (R-G60), in `test_expenses_capture_flow.py`, each from the worked example up to the name question:

- a name is written: the answer is GA-659 with the issuer and that name, its buttons are "Sí, guardar" and
  "Después", the catalog has no party of that RUC, and the receipt is still `asked`.
- "Sí, guardar": the vendor is in the catalog under the typed name and the expense is opened (GA-617).
- another name written at the confirmation: GA-659 again with the second name; "Sí, guardar" saves the second.
- the "Sí, guardar" of the first confirmation pressed after the second name was written: the second confirmation
  is shown again and nothing is saved.
- text that is no name written at the confirmation ("Resto (Lima)", refused for its parentheses): the name
  question again (GA-614), nothing saved.
- the receipt stops being asked during the confirmation (as the existing test of the name question does it), then
  "Sí, guardar": the answer that test expects, and no vendor saved.
- "Usar ese nombre" of the name question pressed during the confirmation: GA-659 again, nothing saved.
- "Después" at the confirmation: GA-601, nothing saved, the receipt still `asked`, and text written next is not
  read as a name.
- "No es un gasto" of the first question pressed during the confirmation: the receipt is `dropped`, and text
  written next is not read as a name.
- a receipt whose issuer has no proposed name (GA-028): a name written there is confirmed the same way.
- "Usar ese nombre" with nothing typed still opens the expense with no GA-659 (the worked example, unchanged).

In `test_expenses_capture_channels.py`, `test_a_typed_name_is_taken_once_it_can_be_a_folder_name` changes, on both
channels: "Resto Lima" is answered GA-659, and "Sí, guardar" pressed on it opens the expense (`OPENED`) with the
vendor "Resto Lima".

Test: `uv run pytest -q tests/integration/test_expenses_capture_flow.py
tests/integration/test_expenses_capture_channels.py`

## Step 5: a task's notice can carry links `[worker]`

Files: `src/invoicebot/kernel/registry.py`, `src/invoicebot/kernel/daily.py`,
`tests/integration/test_kernel_daily.py`.

- `TaskContext` (the `Protocol` in `registry.py`) and `KernelTaskContext` (`daily.py`) gain
  `notify_links(self, conn, profile_id, text_id, links: tuple[Link, ...], *, record: str | None = None,
**values: object) -> None`, after `notify`. The docstrings say the links travel with the message, as one does
  with `reply_link` (D194, E-D861).
- `KernelTaskContext.notify_links` builds the same headed body as `notify` and queues
  `outbound(to, fit(body, ()), rule_id=text_id, links=links)` with `queue_outbound`, as `ModuleContext.reply_link`
  does.
- `notify` does not change, and neither does any of its callers.

Cases (E-D861), in `test_kernel_daily.py`, beside `test_notify_carries_the_buttons_into_the_outbox_row`:

- a notice with two links: the outbox row holds both, title and address, in the order given, no button, the
  text id as its rule and the area's heading with the record over the text.
- the existing test still passes unchanged.

Test: `uv run pytest -q tests/integration/test_kernel_daily.py`, then `uv run mypy src`

## Step 6: the closing messages carry two links `[inline: user-facing copy]`

Files: `specs/erp/mvp4a/spec.md`, `src/invoicebot/modules/expenses/texts_es.py`,
`src/invoicebot/modules/expenses/capture_open.py`, `tests/integration/test_expenses_capture_open.py`,
`tests/integration/test_expenses_capture_other_flow.py`.

- Spec section 4 and the catalog: GA-617, GA-618 and GA-652 as in "Texts" above. The catalog's samples
  `folder_url` and `book_url` go: no text uses them any more.
- `capture_open._told`: `task.notify_links` in place of `task.notify`, with no `folder_url` and `book_url`
  values and two `Link`s, the folder's first, with the titles `task.texts[PIECES["open_folder"]]` and
  `task.texts[PIECES["open_book"]]` and the two addresses `drive_links` gives today. Its docstring says the two
  links.
- The tests that compare the closing text drop its last sentence and compare the message's links.

Cases (R-G60, R-G67):

- `test_expenses_capture_open.py`: GA-617's text ends with the book row's concept and holds no "http"; its links
  are ("Abrir carpeta", the expense's folder address) and ("Abrir libro", the book's address), in that order. The
  same for GA-618 (the expense with no PDF) and for an expense whose book row is on another spreadsheet (the
  row's own spreadsheet is the one linked).
- `test_expenses_capture_other_flow.py`: GA-652 has the same two links and no "http" in its text.
- `test_expenses_texts.py` and `test_text_style.py` still pass (run, not changed).

Test: `uv run pytest -q tests/integration/test_expenses_capture_open.py
tests/integration/test_expenses_capture_other_flow.py tests/unit/test_expenses_texts.py
tests/unit/test_text_style.py`

## Step 7: the platform map and the roadmap `[inline: doc wording]`

Files: `docs/platform-map.md`, `docs/plan-erp-capture-gastos.md`.

- Platform map, "Captured company receipts": the currency is capture's, else the kept PDF's by either reading;
  the category question names the receipt; a typed name is confirmed; the closing message carries two links.
- Roadmap: a section "After the first live run (2026-12-26)" that names this plan, the five fixes and the
  defaults taken for "Questions for the owner" (the owner asked for the recommended answer). "Still open after
  phase 6" gains the design note "Still left out".

Test: `npx prettier --check docs/platform-map.md docs/plan-erp-capture-gastos.md`

## After merge (host steps)

The session operator runs these, each with the owner's GO. Every removal is named to the owner before it is made.

1. `git log <live tag>..origin/main` adds only what is expected; deploy the merge commit from a temporary export
   (`deploy/deploy-live.sh <tag>`); `/health` is 200 and the journal has no warning.
2. A dump of the live database, named `pre-undo-110-<UTC time>.sql.gz`, in the live backups folder.
3. The category "PRUEBA": count the live expenses that use it. With none, hide it with the catalog's own "Ocultar"
   so the list starts with a real category; with any, tell the owner which before anything is changed.
4. Undo the run of capture #110, so the same photo can be sent again. Expense G-2026-10-07 (id 6) is cancelled
   with the module's own cancel (`changes.cancel`) if that frees its payment, its book row and its bank line; what
   it leaves is removed by hand and listed first: the Drive folder of the expense, book row 853 on the sheet
   and its `expenses_book_rows` row, the link on bank line BCP-S 2026/10 nn 57, the catalog vendor of the issuer
   (so the name is asked again), the `expenses_captured` row 110, capture invoice #110
   (`invoice forget 110 --purge --yes`), row 2 of the capture sheet's "Compras" tab and the two files in
   `Comprobantes/2026/10`. The learned link of the issuer stays: it does no harm, and removing it only makes the
   next receipt of that issuer learn it again.
5. The owner sends the same photo. Expected: the receipt is saved with currency `PEN`; GA-613 (the payment has a
   tip, so it is asked); GA-661 names the factura; the name question; a typed name is repeated back by GA-659 and
   saved by "Sí, guardar"; GA-617 has two buttons and no address in its text.
6. The learned link's repo file (question 7): with the owner, create or find the GitHub App of D45, add `gaps` to
   the live `config.yaml` and its key to the secret store, and reload. Until then no learned link reaches the ops
   repo. It still needs a second receipt of the issuer to be approved.

## Changed by the finish review

Full tier, `py-code-reviewer` and `py-security-auditor` on the whole diff: no Critical, no High, 2 Medium, 2 Low,
1 Optional and 1 Nit. One Medium and one Low were the same finding and were fixed; the re-review of that fix found
1 Medium of the same kind, fixed too, and its own re-review found nothing to fix. No new decision: E-D861 says what
changed.

- Fixed (Medium, and the audit's Low): step 2 let the symbol of any amount name the currency, so a deduction or an
  exchange rate in soles named soles for a total in dollars written "(USD)", "USD:" or in words on a line that does
  not start with "SON". A wrong currency costs more than the design note says: a cash receipt is offered one
  button, in that currency, and a payment picked by hand files the invoice in it. Now, of the symbols, only that of
  an amount equal to the total names a currency, and any other currency in the text leaves no answer: a word
  anywhere, or a symbol with an amount or without one. This replaces step 2's rule "the symbol of any amount" and
  its design note; R-G58 and E-D861 are reworded.
- Fixed (Medium): the plan's host step 4 named the vendor's folder. It no longer does, in this file and in the
  branch's commits, which were not pushed yet.
- Left open, in the roadmap's "Still open": a "sí" or "ok" written at GA-659 is taken as another name (Optional;
  it is what R-G60 says), and a tab pasted into the label GA-662 or GA-663 holds the closing messages until the
  label is fixed (Low, admin only; the fix belongs in `kernel/text_check.check_edit`).
- Not changed (Nit): the one-second limit of the slow-text test.
