# Mock-up: the company logo on the proforma

Question 49 in [owner-questions.md](owner-questions.md). Nothing here is built. Names are invented.

## Today

The proforma is your Google Sheet template. On "Nueva cotización" the bot **copies** the template into the
quotation's `1_Cotizacion` folder (R-Q30), writes the number, date, customer, lines, total, terms and validity into
its named ranges as plain values, and exports the proforma tab to PDF through Drive (`sales/drive.py`,
`erp_google/sheets.py`). It draws nothing itself. The logo, header and signature pictures of R-E50 serve the
**packing list** only, because the bot draws that PDF itself.

```text
Template (your Sheet)            Copy per quotation             PDF
┌───────────────────────┐        ┌───────────────────────┐      ┌───────────────────────┐
│ [logo?]  RK BEBIDAS   │  copy  │ [logo?]  RK BEBIDAS   │ export│ [logo?]  RK BEBIDAS   │
│ Proforma  N° ______   │ ─────► │ Proforma  N° 2026-014 │ ────► │ Proforma  N° 2026-014 │
│ Cliente   ______      │        │ Cliente   Frutas SAC  │      │ ...                   │
└───────────────────────┘        └───────────────────────┘      └───────────────────────┘
```

Whatever is in the template, pictures included, comes along in each copy. The bot only fills values.

## Options

**A. The logo lives in your template (nothing built).** You place the logo once in the template (Insertar › Imagen ›
Sobre las celdas) and every copy carries it. A new logo is one edit of the template, which you already control; the
bot never touches it.

- Cost: none. Risk: none for the bot. To confirm on the TRIAL template before you rely on it: that a copy made by
  Drive keeps the picture and that the PDF export prints it (this is how Sheets normally behaves; not yet tried here).
- Limit: the logo changes only where you edit the template, not from /admin.

**B. The bot writes the logo into the copy.** The Sheets API cannot insert a picture over cells. The one way is a
cell formula `=IMAGE("https://…")`, which needs a link that anyone can open, and the bot writes values as RAW
(`valueInputOption`), so it would also need USER_ENTERED for that cell.

- Cost: a public file or link for the logo (against "nothing public" of the security notes), a change in how the
  sheet is written, a named range for the image cell in every template (the template contract), golden tests of the
  PDF. The hand-edit read-back (R-Q31) would have to skip that cell.
- Risk: the picture breaks when the link changes; the export can print a broken-image mark.

**C. The bot draws the proforma PDF itself,** like the packing list (reportlab, the brand files of R-E50).

- Cost: the largest. A new layout to build and keep in step with the legal text, and the Sheet stops being the
  proforma: the hand edit of lines in the Sheet (R-Q31) and the customer's template habits go away.
- Benefit: logo, header, signature from /admin like the packing list.

|                          | A: in the template | B: IMAGE formula | C: bot draws PDF |
| ------------------------ | ------------------ | ---------------- | ---------------- |
| Code to build            | none               | small            | large            |
| Logo changed from /admin | no                 | no (link)        | yes              |
| Needs a public link      | no                 | yes              | no               |
| Keeps editing in Sheet   | yes                | yes              | no               |
| Template contract        | unchanged          | new named range  | dropped          |

## Recommendation

**A.** It costs nothing, keeps the Sheet as the proforma, and does not make a file public. If the TRIAL copy test
shows the picture does not survive copy or export, come back to B. C only if you want the proforma to look like the
packing list and lose the Sheet.

## Decision (owner, 2026-12-15): option A

The logo is a picture placed over cells in the proforma Sheet template. The bot copies the template (R-Q30), fills the named
ranges and exports the tab; it draws no logo and writes no `=IMAGE()` cell. Still to check on the TRIAL copy only: that a
copy through Drive keeps the picture and that the PDF export prints it. The Sheets API cannot insert a picture over cells,
so this is done by hand in the browser. If either fails, report it; do not build B.
