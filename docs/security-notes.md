# Security notes

## Input-surface audit

Open findings (2026-12-14, chat, mail, files, admin, web routes and CLI). A row
leaves when it is fixed.

| Severity | Finding                                                                                                                                                                                                                                                                                                   | Why it is still open                                                                                                                                                                 |
| -------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Low      | The `email_inbox` fetcher (`fetchers/email_inbox.py`) takes the XML and PDF of any mail that matches the search, with no sender check, and a message's only PDF even when its name does not match. Someone who knows an invoice's RUC, series, number and total can mail a matching XML with another PDF. | Needs DMARC or DKIM verdicts for Gmail and Graph as company mail reads them, and a decision on the only-PDF fallback, which real suppliers may rely on.                              |
| Low      | `erp_google/sheets.py` (`_sent`, `_put`) writes text from outside (catalog names from supplier XML, customer names, packing rows) with RAW but without `escape_formula`, which the capture sink applies (R-6.6). Sheets keeps it inert; a CSV download opened in Excel could run it.                      | `escape_formula` puts a visible `'` before a leading `=`, `+`, `-` or `@`, which would change real product names such as `-5mm`. Needs the owner's call on the look of these sheets. |
| Low      | `/health` (`app.py`) is public because the tunnel forwards every path, and under `restarting` it names the crash-looping background tasks. Nothing secret, but it shows internal task names.                                                                                                              | The detail is how the owner sees an outage from the phone; moving it needs a local-only route first.                                                                                 |

## Dependency updates not yet applied

Checked 2026-12-14. `pip-audit` and OSV report nothing for the locked set, but neither sees the native code
inside a wheel, so a bundled library can be old while the audit is clean. These are bigger than a patch and no
PyPI advisory requires them; each needs its own change.

| Update                                 | Why it matters                                                                                           | What to check first                            |
| -------------------------------------- | -------------------------------------------------------------------------------------------------------- | ---------------------------------------------- |
| playwright 1.64.1 to 1.66.0            | Chromium 156 to 160, which loads external portal pages; 1.65 takes Node and `cross-spawn` security fixes | Portal fetches live, not only in CI            |
| cryptography 50.0.2 to 51.0.1 (major)  | OpenSSL 4.0.3 to 4.1.1; no security note in the changelog                                                | It comes in through `pyjwt[crypto]` and `msal` |
| opencv-python-headless 5.0 to 5.1      | Reads photos; 5.1 bundles FFmpeg 9.0.2 (5.0 has 8.1.1); no security note                                 | OCR and QR reading on real photos              |
| fastapi 0.168, uvicorn 0.57, msal 1.40 | Minor releases, no advisory                                                                              | Changelogs                                     |
| setup-uv v10.4.2 (CI only)             | Minor release, no advisory                                                                               | A green CI run                                 |

Other minor updates with no advisory: cyclonedx-python-lib, filelock 4.6.1, grimp, idna, librt,
platformdirs, pytest-xdist, stevedore. `pyee` 14 to 16 is major and follows the Playwright pin.

Rechecked 2026-12-15: `pip-audit` on the exported lock finds nothing; `urllib3` 2.8.0 to 2.8.1 (patch) applied. The
other open minors above are unchanged, and `requires-python` and the image's Python (3.12.16) are the same.
