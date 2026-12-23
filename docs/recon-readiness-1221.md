# Reconciliation readiness (audit, 2026-12-21)

## Status refresh 2026-12-22

Live is main commit `1b48143f98e2`, migration head 0087 (deploy tag file `current_tag`). Everything merged up to and
including #699 is live; merged after that and not live: #700, #702 (runbook docs), #703, #704 (docs), #705
(`reconcile-month-done`). Live read-only runs done: `reconcile-inventory` (939 rows), `mailbox-dry-run` (199 rows),
`reconcile-compare` (259 rows). `mailbox_filing_log` has 0 rows, so no live filing yet; `reconcile-exceptions` not
confirmed live.

Read-only audit. Nothing was built or written live. No amounts, names or RUCs appear here.

**Source caveat.** `docs/plan-reconciliation.md` (phases 0 to 6) does not exist on main. The phases below are taken
from the five `docs/plan-reconcile-*.md` / `docs/plan-mailbox-filing.md` plans and their "reconciliation step N"
titles. "Live-deployed" is unproven: the last deploy tag is `live-2026-11-29-*`, and `docs/impuestos-turn-on-1221.md`
says main (migrations 0076, 0077) is "not deployed yet". Treat every row below as **not live** until the owner deploys.

## Status table

| Phase / piece                                                                  |    Built     |                         Merged                          | Live | What a bulk load still lacks                                                                                                                                                                                                     |
| ------------------------------------------------------------------------------ | :----------: | :-----------------------------------------------------: | :--: | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Drive inventory (step 1, `reconcile-inventory`)                                |     yes      |                          #655                           | yes  | Deploy (migration for `reconcile_inventory`). A real run over the old tree: never done. Data: owner's Drive account signed in on the host.                                                                                       |
| Historic flag on the inventory (step 3)                                        |     yes      |                          #658                           | yes  | Deploy. Owner decision: the cut-off that makes a file "historic" (the first-batch page assumes the gap window starts 25 Oct 2026).                                                                                               |
| Mailbox dry run (`mailbox-dry-run`)                                            |     yes      |                          #656                           | yes  | \*Run once (older build): 39 attachments, 2 `ok`, 37 need a person. Code: none. Data: re-run with the current build (amounts, #665).                                                                                             |
| Sheet compare (step 4, `reconcile-compare`, #654)                              |     yes      |                          #654                           | yes  | A real run for more than October; the report shows many old loose files and rows (Aug 2024 to Sep 2026) with no owner rule for them. Owner decision: treat as history or file.                                                   |
| Exceptions list + missing statement months (#660)                              |     yes      |                          #660                           | yes  | **Not run live**; no count of missing EECC months exists. Needs the inventory run first (it reads `reconcile_inventory`).                                                                                                        |
| Live filing tool (step 7, `mailbox-file` / `mailbox-unfile`, #663, #665, #668) |     yes      |                    #663, #665, #668                     | yes  | Dry run first, then `--apply` after the owner approves. Decision page #668 waits for the owner's A/B/C. Only mail with a readable XML is filed: 35 PDF-only mails have no path.                                                  |
| Bank statements gap (EECC months, November BCP row 20/11)                      |    partly    | #660 (report only), #605, #614, #617 (statement intake) | yes  | No repo evidence for the 20/11 row: it is owner data. The book has no bank-line back-fill for it by the tooling here. Needs the exceptions run, then the owner's statement PDFs through the normal statement path (R-G54/R-G55). |
| Phase 5: old quotations and shipments into Ventas / Embarques                  | tooling only |                          #661                           | yes  | #661 loads them into **history tables** (dry run default), not into Ventas / Embarques. Nothing maps history rows to live quotations or shipments, and no screen shows them. Needs an owner decision on the target and a build.  |
| Phase 6: parallel month-end report, archive read-only                          |    **no**    |                          none                           | yes  | Only the spec line R-G38 (GA-030: old book vs new, in the monthly check). No comparison report for a month-end, no read-only archive switch, no plan file.                                                                       |

## Missing pieces, in order

1. **Deploy main** (migrations for inventory, history, filing log, plus 0076/0077). _Blocker for the first live filing._ Owner action.
2. **Re-run `mailbox-dry-run` with the current build** so the report carries issuer, total and currency (#665). _Blocker for the first live filing._ Read-only, minutes.
3. **Owner answers the decision page #668** (A, B or C). _Blocker for the first live filing._ A is the recommended one: the October batch is 2 invoices.
4. **Run `reconcile-inventory`, then `reconcile-compare` and `reconcile-exceptions` live (read-only).** Needed as the "check afterwards" of the first batch (compare for October, exceptions list). _Blocker for the first live filing_ (the stop threshold in #668 reads the exceptions).
5. **A route for the 35 PDF-only mails** (ask senders for the XML, enter by hand, or ignore). Owner decision; no tool will file them. _Blocker for bulk_, not for the first batch of 2.
6. **Two "xml unreadable" files** that travel with the two `ok` invoices: **not a parser gap** (checked read-only in the live container, 2026-12-21; only structure was read). Both are SUNAT `ApplicationResponse` receipts (the CDR, the acceptance answer), not invoices, so `parse_invoice_xml` rejects them as `not_invoice`. The dry run files them under the generic reason "xml unreadable". Nothing to fix; the two real invoices parse. The 25 Oct mails carry the invoice XML and its CDR side by side.
7. **Missing EECC months and the November BCP row 20/11.** Run the exceptions report live, then load statements through the existing intake. _Blocker for bulk_; owner data.
8. **Owner rule for the old loose files and rows (Aug 2024 to Sep 2026)**: history only, or file. _Blocker for bulk._
9. **Phase 5 target:** decide whether history rows become real Ventas / Embarques rows and build the mapping and a read-only view. _Later_ (blocks only the old-quotation part of the bulk load).
10. **Phase 6:** write the plan (parallel month-end report from R-G38, read-only archive switch). _Later_; needed before the old book is retired.
11. **Missing roadmap file** `docs/plan-reconciliation.md`: write it so phases 0 to 6 have one source. _Later_, docs only.

## Follow-up briefs

None queued. Every item above is an owner action, a live read-only run, or needs a design decision first; none is a
small mechanical change that can be briefed without one.
