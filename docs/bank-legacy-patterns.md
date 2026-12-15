# The EECC folder's legacy statement names (R-G33, E-D047)

Scanned 2026-12-15, names only, nothing opened or changed. All three bank and currency folders hold 2026 only (2024
and 2025 are empty). Account digits below are invented; use each account's own `last4`.

| Folder        | Name found                           | `legacy_pattern` for that account                             |
| ------------- | ------------------------------------ | ------------------------------------------------------------- |
| IBK / DOLARES | `2026_EC_IBK_1111_04_042026_DOL.pdf` | `(?P<year>\d{4})_EC_IBK_1111_(?P<month>\d{2})_\d{6}_DOL\.pdf` |
| IBK / SOLES   | `2026_EC_IBK_2222_04_042026_SOL.pdf` | `(?P<year>\d{4})_EC_IBK_2222_(?P<month>\d{2})_\d{6}_SOL\.pdf` |
| BCP / SOLES   | `2026_EECC_BCP_05_SOL.pdf`           | `(?P<year>\d{4})_EECC_BCP_(?P<month>\d{2})_SOL\.pdf`          |

In the bank config write each pattern in single quotes: in a double-quoted YAML string `\d` is an invalid escape.
The BCP pattern has no last4, so it fits only while there is one BCP soles account (the first account that matches wins).

Each folder follows one pattern. With these in the owner's bank config, the month check reads every existing file, so
no rename is needed (E-D047: nothing is renamed by the bot). `tests/unit/test_bank_names.py` proves each pattern.

Renames to the standard `YYYY-MM_CODE_CUR_last4.pdf`, only if the owner wants them (not done):

- IBK: `2026_EC_IBK_<last4>_MM_MMYYYY_<DOL|SOL>.pdf` becomes `2026-MM_<code>_<USD|PEN>_<last4>.pdf`.
- BCP: `2026_EECC_BCP_MM_SOL.pdf` has no last4 in its name, so the rename needs the account's last4 from the config.
