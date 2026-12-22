# Missing statement months, what to do per case (2026-12-22)

Stage 5 of the guided reconciliation. Read-only: nothing was imported or written to the book. Account digits and file
names below are invented.

## What the check found

The latest list is `reports/recon-live-run-2-1221.md` (the `reconcile-exceptions` run of 2026-12-21). It covers
2025-01 to 2026-11, so it covers 2026-01 to today; it was reused, not rerun.

- **No month lacks a statement file**: every month from 2025-01 to 2026-11 has a file for BCP soles, IBK soles and IBK
  dólares (inventory of the original `Empresa/EECC` tree).
- The counts that looked bad (`missing_statement` 37, `unparsed_statement` 70) are one gap: the files carry the old
  names and the bank config has no `legacy_pattern` for them, so the bot reads the months as empty.
- December 2026 has no statement yet; it exists after the bank closes the month.
- Not checked: which files are password-protected, and which were never imported. The 12-21 run only listed names.
  The owner expected BCP September to November to be protected; the steps below cover that.

## Case 1: file exists with an old name (the 37 and 70)

No file is renamed (E-D047). Add the pattern to each account in the bank config, as in `docs/bank-legacy-patterns.md`:

| Account       | Name found                              | `legacy_pattern` (single quotes in YAML)                      |
| ------------- | --------------------------------------- | ------------------------------------------------------------- |
| BCP soles     | `2025_EECC_BCP_01_SOL.pdf`              | `(?P<year>\d{4})_EECC_BCP_(?P<month>\d{2})_SOL\.pdf`          |
| IBK soles     | `2025_EC_IBK_2222_01_012025_SOL.pdf`    | `(?P<year>\d{4})_EC_IBK_2222_(?P<month>\d{2})_\d{6}_SOL\.pdf` |
| IBK dólares   | `2025_EC_IBK_1111_01_012025_DOL.pdf`    | `(?P<year>\d{4})_EC_IBK_1111_(?P<month>\d{2})_\d{6}_DOL\.pdf` |

The year is part of the pattern, so one pattern covers 2024, 2025 and 2026. Use each account's own last four digits.
After the config reload, run `reconcile-exceptions` again: both counts should fall to 0 and `missing_statement` becomes
a real signal. The 2024-08 to 2024-12 files (15) are read the same way.

## Case 2: month really missing

1. In Telegram or WhatsApp open **Admin → Estados de cuenta**. The list **Pendientes (n)** names each account and
   month still missing (BA-001, BA-003).
2. Download that month's PDF from the bank's site or the bank's statement mail.
3. Send it to the bot as a PDF, or several at once in a `.zip`, in any order (BA-001). The bot checks that it belongs
   to one of the accounts, that the period is a full month and that the currency matches, files it in the statements
   folder and answers with the new "Por enviar" count (BA-002).
4. If the statement mail already arrives in the bank mailbox with the sender saved in **Correo de estados**, nothing
   needs sending: the bot files it by itself (BA-032). Mail that arrived before the sender was saved is ignored.
5. A month with no statement at all can be closed without one (BA-020 to BA-022). Its ITF stay "sin verificar".

## Case 3: file exists but is password-protected (BCP September to November)

1. The bot opens a PDF with the passwords stored for the account (`password_secret`). If they work, nothing is needed.
2. If it answers "No pude abrirlo con las claves guardadas. Envíamelo sin clave." (BA-005 or BA-035 for mail), the
   owner opens the PDF in a PDF reader with the bank's password, saves a copy without password and sends that copy to
   the bot as in Case 2. Only the unlocked copy reaches Drive.
3. If the password itself changed, update the stored secret for the account, then send the file again.

## Case 4: file in Drive, but its lines were never imported

1. Send the same PDF again from **Admin → Estados de cuenta**. The bot answers "Ya tenía {name}. Ahora leí sus
   movimientos: {count}." (BA-023) and reads the lines without duplicating the file.
2. If it says the lines do not add to the statement's totals (BA-027, BA-030), nothing is written to the book. Keep
   the message and bring it to the reconciliation session.

## Order

Case 1 first (config, no sending), then Case 3 for BCP September to November, then Cases 2 and 4 for whatever
`reconcile-exceptions` still lists.
