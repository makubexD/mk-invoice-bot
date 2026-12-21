# Partner desk: limited partners prepare quotations, the owner approves

Source: `docs/mockups-partner-desk.md` and the owner's six decisions of 2026-12-21. Draft: the owner reviews the
mock-ups before any build brief. No plan or code yet. Every name, number and address here and in the tests is
invented. New requirement IDs `R-PD1..`, decisions `E-D790..`, texts `PD-`.

## What exists, what is missing

Exists: area grants (R-K18), "Dejar a cargo" (R-K20), "Copiar para otro" and "Nueva versión" (R-Q36), quotations
scoped by creator (R-Q49), margin and rate frozen per version but never printed (R-Q26, R-Q27, E-D135), USD selling
rate (R-Q15), PDF export and thread reply for the customer (R-Q30..R-Q33), mail send switch (R-Q9), payments per
quotation (R-Q40..R-Q44).

Missing: a limit by company (`socio`), a start-point choice, a markup method per quotation, a printed rate and
markup, an approval step, thread search, inbound partner quotation filing, a read-only catalog list for non-catalog
holders.

## Requirements

- **R-PD1** A new area `socio` and a table `partner_companies` (id, name, active). Permisos can `Dar socio` with a
  company; one person has at most one company. The owner and config admins only. A `socio` person holds no other
  area unless granted separately; invites never grant `socio`. Grants are audited (R-K13).
- **R-PD2** A partner sees and touches only quotations, operations and files whose `partner_company_id` is theirs
  (a new nullable column on `sales_quotes`, set when a partner creates one or when the owner assigns the
  operation). Every screen, button and notice checks it; a stale button on a foreign record answers PD-070.
- **R-PD3** A partner never sees bank data, settings, the inbox, other customers' payments, or any area they do
  not hold. A partner may open a read-only list of products and suppliers with their cost prices (decision 1); no
  create or edit.
- **R-PD4** A partner may create, edit and delete drafts, and submit one with `Enviar al dueño`. A partner can
  never approve, send, change a quotation after approval, or press any send button; `Enviar` is owner-only for a
  partner's quotation.
- **R-PD5** A new quotation starts from blank, a past quotation of the partner company (default) or a supplier
  quote received for the operation (PEN). Copying keeps description, quantity and supplier cost in PEN, never the
  old markup or rate.
- **R-PD6** Markup is chosen per quotation: `per_line` (a % per line) or `on_total` (one %). Valid range 0 to 99.9
  with at most one decimal; anything else answers PD-034. The method and %s are stored on the version.
- **R-PD7** Customer prices are USD: `price = cost_pen × (1 + margin) ÷ rate`, rounded to 2 decimals per line,
  total the sum of rounded lines. A preview before approval uses `SunatPort.exchange_rate(today)` and is marked
  not final.
- **R-PD8** `Aprobar` (owner only) freezes the rate: it reads `exchange_rate(approval day)` once and stores rate and
  date on the version; the figures are recomputed with it. If `SunatUnavailable`, nothing is approved and PD-046
  offers a retry or a typed rate. An approved version is read-only; a change makes a new version needing a new
  approval. `Devolver con nota` returns it to the partner as a draft with the note; `Rechazar` closes it.
- **R-PD9** The PDF prints the method and %, the rate and its date, and the USD prices. It never prints supplier
  cost or the PEN amounts. This changes E-D135 only for the rate and markup (decision E-D790).
- **R-PD10** After approval the bot looks for the operation's formal thread: a thread already registered for the
  operation, else the mailbox thread of the customer's request found by its stored thread id (never by guessing
  from text). It writes a Gmail draft reply with the PDF attached (R-Q33 mechanics) and asks the owner (PD-050).
  Only the owner's `Enviar` sends it, through the existing send policy and `X-Invoicebot-Send` retry safety. With no
  thread: PD-051. The thread, the quotation and payments received on that thread (R-Q38) stay linked.
- **R-PD11** A quotation mail from a partner company's registered address is saved in the operation's sale folder
  (`5_Correos`, kernel/sale_folder.py), its PDF/image attachments kept, and a draft reply is made for the owner
  (PD-060). A mail that matches no operation is held for the owner (PD-061). The bot sends nothing by itself and
  never guesses the operation.
- **R-PD12** All partner screens and notices go through the outbox and the kernel's menus; partner text, subject
  and file names are untrusted (R-I5 rules). A deactivated partner or company ends access at once (R-K34).
- **R-PD13** The module `partner` ships off (`modules.enabled`), with its texts editable in /admin.

## Texts

PD-010 to PD-080 as in `docs/mockups-partner-desk.md` section by section; PD-001 is the area label. Final Spanish
copy is settled with the owner at the mock-up review.

## Data (expand-only)

- `partner_companies(id, name, active)`.
- `people.partner_company_id` (nullable), `sales_quotes.partner_company_id` (nullable).
- `sales_versions`: `markup_method`, `markup_lines` (json), `rate_date`, `approved_by`, `approved_at`,
  `returned_note`. The existing `margin_pct` and `rate` keep their meaning; `rate` is now also set by approval.

## Decisions

- **E-D790** Markup and rate print on the partner-built PDF (reverses E-D135 only for these two); supplier cost does
  not print.
- **E-D791** Approval is only for partner quotations; the owner's own quotations keep today's flow (R-Q32).
- **E-D792** The rate is the day of approval, frozen; a later new version takes a new rate.
- **E-D793** One company per partner, one area `socio`; no per-customer grant.
- **E-D794** No automatic bank match to a quotation (not in this phase).

## Test cases (each docstring starts with its ID)

| ID | Case | Expected |
| --- | --- | --- |
| R-PD1 | Owner gives `socio` with a company | person holds only `socio`, company set, audit row |
| R-PD1 | A partner tries `Dar socio` | refused |
| R-PD1 | Invite for `socio` | refused |
| R-PD2 | Partner opens a quotation of another company by a stale button | PD-070, nothing shown |
| R-PD2 | Partner lists operations | only own company's |
| R-PD3 | Partner opens bank, settings, inbox | not offered; typed command answers PD-070 |
| R-PD3 | Partner opens the catalog | read-only list with costs; no add or edit button |
| R-PD4 | Partner presses `Enviar` or `Aprobar` on own quotation | PD-070, nothing sent |
| R-PD4 | Partner submits a draft | state `pending_approval`, owner gets PD-041 |
| R-PD5 | Start from blank, from a past quotation, from a supplier quote | lines copied in PEN; old markup and rate dropped |
| R-PD6 | Margin 12 on total; margin per line; `-1`, `100`, `abc`, `12,55` | valid, valid, PD-034 x3, PD-034 |
| R-PD7 | cost 3 100 PEN, margin 15 %, rate 3.75 | 950.67 USD, total is sum of rounded lines |
| R-PD8 | Owner approves with rate available | rate and date frozen, figures recomputed, read-only |
| R-PD8 | `SunatUnavailable` at approval | not approved, PD-046; typed rate works |
| R-PD8 | Approved version edited | refused; new version needs new approval |
| R-PD8 | Devolver con nota | back to draft with note, partner notified |
| R-PD9 | PDF text of an approved version | has %, rate, date; has no PEN or supplier cost |
| R-PD10 | Registered thread exists | draft reply with PDF in that thread, owner asked; nothing sent |
| R-PD10 | No thread | PD-051, draft without thread |
| R-PD10 | Owner taps Enviar twice / send switch off | one mail / stays a draft with the SEND_OFF text |
| R-PD10 | Payment arrives on the thread | linked to the quotation (R-Q38) |
| R-PD11 | Partner mail with a PDF | saved in `5_Correos` of the operation, draft reply, PD-060 |
| R-PD11 | Mail matching no operation | held, PD-061, nothing filed |
| R-PD12 | Partner deactivated | next tap answers PD-070 |
| R-PD13 | Module off | no partner command or notice |

## Open questions (from the mock-ups)

1. Area name in menus: "Socio" or "Socios"?
2. May a partner see amounts received on the linked quotation, or only that it is linked?
3. A partner gets a chat notice on `Devolver con nota`, or sees it only on the next open?
