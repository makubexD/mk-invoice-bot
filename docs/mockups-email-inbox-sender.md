# Mock-up: who may supply an invoice's files through the mailbox

Draft for the owner, 2026-12-15. No code. Every name and number is invented.

**The gap** (`docs/security-notes.md`, input audit, Low). When an invoice's portal has no PDF yet, capture looks in the
flow's mailbox (`fetchers/email_inbox.py`) for a mail with an XML named like the invoice. It takes the first XML that
matches the invoice's RUC, serie, número and total, and the PDF beside it. It does not look at who sent the mail.
Someone who knows those four facts (they are printed on the invoice) can mail the real XML with a different PDF, and
that PDF is filed as the invoice's.

The XML is safe in practice: its contents must match the invoice already read from the photo. Only the PDF is the
risk, in two ways: a PDF named like the invoice but not the invoice, and the fallback "the mail has exactly one PDF, so
take it even if its name does not match".

**Cast.** Tú (owner). Distribuidora Ejemplo SAC (supplier, RUC 20000000001). `[ ]` is a button.

## 1. What the owner sees today

Nothing different: the invoice is filed, with a PDF from whoever sent the mail.

```text
BR-F10
✅ F001-00004521 archivada en Facturas/2026-12.
```

## 2. Option A: verified sender only

The mail is used only when the mailbox says its sender passed DMARC, or DKIM for the sender's own domain (the same
test the catalog load and the ERP mail use). An unverified mail is skipped as if it were not there, so the invoice
keeps waiting for the portal.

```text
BR-F13_wait (unchanged)
Listo. Sigo revisando tu correo y te aviso cuando llegue el PDF.
```

Cost: a supplier whose own mail server has no DMARC or DKIM is never used from the mailbox. Also to check before
choosing: Graph's message headers must carry an `Authentication-Results` line for the owner's Outlook account. If they
do not, option A cannot be built for this mailbox and B is the only choice.

## 3. Option B: verified, or the XML names the issuer

As A, and an unverified mail is still used when its XML's issuer RUC is the invoice's RUC (it is, by the existing
match) **and** the PDF is taken only if its name matches the invoice, never by the "only PDF" fallback. A forger
then has to guess nothing new but can no longer swap in a PDF with another name; one named like the invoice still
passes.

```text
BR-F10 (unchanged text)
✅ F001-00004521 archivada en Facturas/2026-12.
```

Cost: a forged PDF with the right name from an unverified sender still gets through.

## 4. Option C: keep as is

Documented in `docs/security-notes.md` as accepted. The mailbox is the owner's own, and the attacker needs the
invoice's four facts and the owner's address. The invoice is still checked against the XML.

| Option                    | Stops the forged PDF         | Real suppliers hurt                         |
| ------------------------- | ---------------------------- | ------------------------------------------- |
| A. Verified only          | Yes                          | Those without DMARC or DKIM wait for portal |
| B. Verified, or name rule | Only without a matching name | None whose PDF is named like the invoice    |
| C. Keep                   | No                           | None                                        |

Which suppliers' mail carries a verdict is not known from the repo (no real mail is kept here). The owner can check one
supplier mail in Outlook: "View message source" and look for `dmarc=pass`.
