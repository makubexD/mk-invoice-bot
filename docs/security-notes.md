# Security notes

## Input-surface audit

Open findings (2026-12-14, second pass 2026-12-15, chat, mail, files, admin, web routes and CLI). A row
leaves when it is fixed.

| Severity | Finding                                                                                                                                                                                                                                                                                                                                                                                                                                                         | Why it is still open                                                                                                                                                                 |
| -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Low      | The `email_inbox` fetcher (`fetchers/email_inbox.py`) takes the XML and PDF of any mail that matches the search, with no sender check, and a message's only PDF even when its name does not match. Someone who knows an invoice's RUC, series, number and total can mail a matching XML with another PDF.                                                                                                                                                       | Needs DMARC or DKIM verdicts for Gmail and Graph as company mail reads them, and a decision on the only-PDF fallback, which real suppliers may rely on.                              |
| Low      | `erp_google/sheets.py` (`_sent`, `_put`) writes text from outside (catalog names from supplier XML, customer names, packing rows) with RAW but without `escape_formula`, which the capture sink applies (R-6.6). Sheets keeps it inert; a CSV download opened in Excel could run it.                                                                                                                                                                            | `escape_formula` puts a visible `'` before a leading `=`, `+`, `-` or `@`, which would change real product names such as `-5mm`. Needs the owner's call on the look of these sheets. |
| Low      | Mail text shown in chat without link removal: the subject of an unverified forwarder mail (`exports/mail_in.py` `_ask`, EM-070), a file name (`exports/mail_files.py`, EM-075, EM-082) and, for someone already in the thread, `purchases/mail_events.py` (CP-019, CP-020). A forged From on a forwarder domain without a DMARC reject policy can make the bot post a clickable link to staff. Inbox, expenses mail origin and E-D191 already neutralise links. | The fix moves `inbox/shown.line` into `kernel/` for a third user; the exports module is off until turn-on. Do it before turning exports on.                                          |
| Low      | The "no access" reply to a WhatsApp button pressed by an unknown sender (`api/webhook.py`, `wiring/whatsapp.py`) is sent at once and not limited or stored, so a Meta redelivery sends it again. Telegram answers the same press with a free alert. Only repeated notices to the presser.                                                                                                                                                                       | Needs a per-address answered row, like the join-request limits in `kernel/join_requests.py`.                                                                                         |
| Note     | Anyone holding the `admin` area, not only the owner, can ask for a Google consent link for any configured account (`modules/admin/google_screen.py`). It cannot be used: the sign-in completes only for the pinned mailbox, with PKCE and a one-use state.                                                                                                                                                                                                      | Same open owner question as "Ajustes open to other admins".                                                                                                                          |

## Dependency updates not yet applied

Checked 2026-12-14. `pip-audit` and OSV report nothing for the locked set, but neither sees the native code
inside a wheel, so a bundled library can be old while the audit is clean. These are bigger than a patch and no
PyPI advisory requires them; each needs its own change.

| Update                      | Why it matters                                                                                           | What to check first                 |
| --------------------------- | -------------------------------------------------------------------------------------------------------- | ----------------------------------- |
| playwright 1.64.1 to 1.66.0 | Chromium 156 to 160, which loads external portal pages; 1.65 takes Node and `cross-spawn` security fixes | Portal fetches live, not only in CI |
| fastapi 0.168, uvicorn 0.57 | Minor releases, no advisory                                                                              | Changelogs                          |
| setup-uv v10.4.2 (CI only)  | Minor release, no advisory                                                                               | A green CI run                      |

Other minor updates with no advisory: cyclonedx-python-lib, filelock 4.6.1, grimp, idna, librt,
platformdirs, pytest-xdist, stevedore. `pyee` 14 to 16 is major and follows the Playwright pin.

Rechecked 2026-12-15: `pip-audit` on the exported lock finds nothing; `urllib3` 2.8.0 to 2.8.1 (patch) and
`opencv-python-headless` 5.0 to 5.1 applied (QR decode and OCR preprocessing compared by hash on the 6 sample photos:
same result before and after). The other open minors above are unchanged, and `requires-python` and the image's
Python (3.12.16) are the same.
