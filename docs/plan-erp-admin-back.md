# "Volver" on a person's Permisos screen

The owner picked the wrong person and had no way back (2026-12-08).

- A person's screen gets "Volver" (`AD-104`, already editable in "Mensajes"). It opens the page of "¿De quién son los
  permisos?" (`AD-003`) that holds that person, found from the person, so a detour (email, a cancelled removal) does
  not lose the page.
- The other `/admin` screens are left as they are: the people lists already fill 10 rows (9 and "Más"), and the
  removal and e-mail screens already have their own way back.

## Step 1: Volver on the person screen `[inline: a few lines in one screen, no worker (owner rule)]`

Files: `src/invoicebot/modules/admin/handler.py`, `specs/erp/admin/spec.md`,
`tests/integration/test_admin_back.py`.

Change: `_show_person` adds "Volver" to the rows that stay on both "Más" halves. Its id carries the person's tag; the
press lists the page of `AD-003` holding them, or the first page when they left. Amend R-A15.

Cases (R-A15):

- A person on the second page of the list: "Volver" shows the second page, also after "Dar" and after a cancelled
  removal.
- A person whose rows do not fit one list: both halves have "Volver", at most 10 rows, and the 8 areas between them.
- A "Volver" of a person who was removed shows the first page.

Test: `uv run pytest -q tests/integration/test_admin_back.py tests/integration/test_admin_remove.py`
