# Security notes

## Input-surface audit

Open findings (2026-12-14, second to thirteenth pass 2026-12-15, chat, mail, files, admin, web routes and CLI). A row
leaves when it is fixed.
| Low | `kernel/mail_send.py` `_with_copy` and `_recipients` (about lines 305-309, 366-373): a recipient equal to the sending person's current Correo is dropped before `SendPolicy.refusal` checks `send_only_to`, so the rehearsal fence does not hold it. With the Correo row above, an admin can set a person's Correo to a real customer's address and that person's sends to the customer leave during a rehearsal. | Fix: store a `copy` field in `_stored(draft)` when `_with_copy` appends the copy and drop only that entry, never by the current `k_people.email`. Needs its own change and test. |

| Severity | Finding                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | Why it is still open                                                                                                                                                                                                   |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Low      | The `email_inbox` fetcher (`fetchers/email_inbox.py`) takes the XML and PDF of any mail that matches the search, with no sender check, and a message's only PDF even when its name does not match. Someone who knows an invoice's RUC, series, number and total can mail a matching XML with another PDF.                                                                                                                                                                                                                                | Needs DMARC or DKIM verdicts for Gmail and Graph as company mail reads them, and a decision on the only-PDF fallback, which real suppliers may rely on. Owner question 53, mock-up in `mockups-email-inbox-sender.md`. |
| Note     | Anyone holding the `admin` area, not only the owner, can ask for a Google consent link for any configured account (`modules/admin/google_screen.py`). It cannot be used: the sign-in completes only for the pinned mailbox, with PKCE and a one-use state.                                                                                                                                                                                                                                                                               | Same open owner question as "Ajustes open to other admins".                                                                                                                                                            |
| Note     | `pipeline/chat_docs.py` `keep_documents`: the name `..` passes the `(folder / name).parent` check; the write then fails on the directory, so nothing escapes. `Path(name).name == name and name not in {".", ".."}` would say what it means.                                                                                                                                                                                                                                                                                             |
| Note     | `inbox_mail` rows are never purged: a stranger's sender, subject and snippet stay in the database. The inbox spec says so on purpose; it is a retention question for the owner.                                                                                                                                                                                                                                                                                                                                                          |
| Low      | `admin/handler.py` (`_ask_email`, `_take_email`) and `admin/person_email.py`: any holder of the `admin` area can set the Correo of the owner or a config admin, without the `may_link` check the chat-link paths use. That address is copied on the person's company mail (`kernel/mail_send._with_copy`) and joins the staff trust list (`store.people_emails`), so a supplier's replies or bounces on it are filed as ours. The owner gets one AD-033 notice. Owner question: did E-D212 mean non-owners may set the owner's address?  |
| Low      | `sinks/mail_bounce.py` `parse_bounce` / `find_bounce` (Outlook path, `pipeline/bounce_watch.py`) accepts a `multipart/report` from any sender that carries the right `X-Microsoft-Original-Message-ID`; the Gmail path trusts only `mailer-daemon@googlemail.com` with DMARC pass. A recipient can fake a bounce (owner told the invoice did not arrive, resend drafted). About 50 junk mails after a send also push a real report off the single page read (`_INBOX_TOP`). Fix: keep only the Microsoft system sender and filter by it. |
| Note     | `modules/sales/mail_events.py` `_is_staff` and `modules/purchases/mail_events.py` (about line 219): a message in a quotation or request thread whose From is one of our people's addresses is only recorded as sent, with no DMARC check and no announcement. A customer or supplier already in the thread could forge a staff From so their own message is filed silently. It gives no trust and changes no state. Fix if wanted: require `mail.verified` before treating the sender as staff.                                          |
| Note     | `pdfunlock/unlock.py` with `modules/bank/intake.py`: every configured statement password is tried on any PDF a `bank`-area holder sends, and the bot says whether it opened. A bank-area user could test password guesses with a PDF they encrypted. The area is trusted staff. Fix if wanted: try only the password of the account the statement names.                                                                                                                                                                                 |
| Note     | `cli.py` `run()` installs the redaction filter at entry, so CLI logs get the token and callback patterns only. Secret values a command loads later are not registered with it; the code on those paths logs type names only.                                                                                                                                                                                                                                                                                                             |
| Low      | No per-person limit on the bot's replies, and one sequential outbox. `kernel/front_door.py` `_answer_db_person` (K-005, K-006, K-009), `_refuse` (K-002, K-006) and `kernel/summary.py` `answer_pending` queue an answer for every message or press; `queue/outbox.py` sends one row at a time for everyone. A guest-area customer or receipt user sending thousands of texts can delay staff notices.                                                                                                                                   | Needs a once-per-period check like `_help_once_a_day` (`outbox.queued_today`) in both functions, and maybe a per-recipient pending cap in the outbox. Owner question 52.                                               |
| Note     | `wiring/whatsapp.py` `_answer_stale_press` and `kernel/join_requests.py` `claim_press`: the claim of the "no access" answer is keyed on the message id only, so it stops Meta redeliveries but not repeat presses; each tap of an old button by someone who lost access costs one Graph send inside the webhook request and one row (purged daily). Same family as the row above. Fix: also claim once per sender and period (`sender_hash(code_key, f"pressed:{address}")`, 24 h).                                                      |
| Note     | `channels/whatsapp/parse.py` `_identify` and `store/whatsapp_ids.py` `bind`: when a message's phone number matches a profile, a different WhatsApp user id is learned and every other id of that profile, a code-linked one included, is deleted, with no owner notice. Needs a staff number reassigned by the carrier.                                                                                                                                                                                                                  | Fix: do not rebind when the profile already has another id; hold the message and tell the owner once.                                                                                                                  |
| Low      | Stranger's mail text still shown with links, after the strip of subjects, snippets and file names: `sales/screens_pay.py` file names, `sales/mail_events.py` VE-037 `reply_subject`, and `exports/screens_send.py` EM-077 reply-all addresses (the file names and the reply files VE-523, VE-098, VE-190 now go through `shown.file_name`). Senders are verified customers or thread addresses.                                                                                                                                          | Run them through `kernel/shown` (`file_name`, `line`, `address`). `address` shows dots as look-alikes.                                                                                                                 |
| Low      | `sinks/google_drive.py` `put_file` (about lines 122-133) reuses any file with the same name and uploads nothing. The capture name template has no `tipo`, so an invoice and a credit note of one issuer, date and serie-numero share one file: the second PDF or XML is not filed and its completion message links to the first.                                                                                                                                                                                                         | Compare md5 as `expenses/drive.save_file` does, or add `{tipo}` to the template. Needs the owner's pick of the two.                                                                                                    |
| Medium   | `kernel/mail_watch.py` `tick` / `_handle`: a mail whose parse never ends (the header cap in `mime.py` now refuses the known cases) stalls the 900 s tick, and a cancel never reaches `_count_failure`, so the mail is not given up. A timeout cannot cut a synchronous parse, so the header cap is the only guard; a parse that runs in a worker thread with a deadline would be the fix. (Audit 2026-12-15, 2026-12-15 pass 10)                                                                                                         |
| Note     | `channels/telegram/parse.py` `_parse_callback` and `channels/base.py`: the Telegram button id and the message and reply ids of both channels have no length check at parse (WhatsApp checks the button id). Telegram caps callback data at 64 bytes and only signed or secret-headed calls get here, so it is theoretical. Fix: one `max_length` on the `InboundMessage` fields. (Audit 2026-12-15)                                                                                                                                      |
| Note     | Pass 10 (2026-12-15) read line by line the screen files of sales, purchases, exports and catalog, `purchases/{thread_mail,mails,pay_mail}.py`, `exports/{mail_in,mail_out,mail_text}.py` and `fetchers/{portal,perunio,sunat_sol}.py`; three Low findings, all fixed. Page numbers of a button id reach SQL OFFSET with no cap in `purchases/screens_supplier.py`, `sales/screens_card.py`, `sales/screens_owed.py`, `exports/screens_home.py`: a forged huge number fails that one message only, from staff.                            |
| Low      | `expenses/screens_unknown.py` pick (about lines 289-295) with `expenses/unknown.py`: the pick checks the offer and then links with no lock, and `_LINK_LINE_SQL` checks only that the bank line is open, not that the book row is free. Two bank-area users picking the same sale row for two lines of one amount at the same time, or a pick racing the automatic reconcile, link one row to two lines.                                                                                                                                 | Fix: take `book.book_guard` around offer and link, or add a `NOT EXISTS (bank_lines with book_row_id or asked_row_id = row)` guard to the update. (Audit 2026-12-22)                                                   |
| Note     | `expenses/screens_unknown.py` `_undo`: Deshacer is offered only for a pick outside the 3-day window, but the handler does not enforce that, has no time limit and writes no audit row. A forged button id from a bank-area user removes any `answer='sale'` link; the line returns to pending. Fix if wanted: refuse inside `within_auto_window` and audit both pick and undo. (Audit 2026-12-22)                                                                                                                                        |

Closed without a change (owner, 2026-12-15): the ERP Sheets writes stay RAW and unescaped (R-G15), so names such as
`-5mm` stay clean; RAW keeps a leading `=` as text. The bot makes no CSV to download (`catalog_load` only reads CSV, and the
capture xlsx escapes its cells, R-6.6), so there is no download boundary to guard. Add the quote-on-non-numbers rule there
if a CSV export is ever built.

## Outbound flow: a provider's public query page (D267)

A receipt whose link is the Bizlinks public query page (`sfe.bizlinks.com.pe`) is fetched by typing its values into
that page's form, with no question to the sender. This sends receipt data to a host the owner has not used before, so
the owner approves it before the PR merges.

- **What leaves:** the document type's label (Factura or Boleta de Venta), the `serie-numero` (number padded to eight
  digits), the total, the issue date and the issuer's RUC. Nothing else: no buyer data, no photo, no sender identity.
  The page is public and anonymous, and gives the PDF and the XML free when every value matches.
- **The address is a constant:** `BIZLINKS_URL` in `fetchers/provider_portals.py`, never read text. `is_provider_page`
  accepts only https, that exact host (no port, no user part, no look-alike suffix) and that path.
- **Pinned to its host:** while the browser helper fills a provider's page, every request and WebSocket of the
  browser context to a host other than `sfe.bizlinks.com.pe` is aborted (`pin_to_host` in `fetchers/browser/form.py`,
  the pattern of the probe's `guard_site`, with the exact host in place of its registrable site). The page URL must be on
  the host after the load and after the submit, and a blocked top-level navigation ends the attempt as technical. Only
  a provider's page is pinned: a store's own portal keeps loading what it needs.
- **What a match keeps:** a file is kept only when it matches the receipt as any fetcher's files do (BR-F09).

## Dependency audit

The locked set is audited by `pip-audit` on every pull request and push to `main` (`ci.yml`), and weekly
(`.github/workflows/dependency-audit.yml`, also run by hand from the Actions tab). GitHub turns a scheduled workflow off
after 60 days without repository activity on a public repository.

Pillow 13.0.0 has GHSA-rr9w-vmjp-9cg9 (`ImageMath` divide of INT32_MIN by -1 crashes the process) with no fixed release
(audit 2026-12-22). CI ignores it (`ci.yml`, `dependency-audit.yml`). Nothing under `src/` uses `ImageMath`, and the only
`Image.open` (`modules/exports/images.py`) takes a fixed set of formats. Remove both `--ignore-vuln` flags when Pillow ships a
fix, and recheck if `ImageMath` is ever used.

## Dependency updates not yet applied

Checked 2026-12-14. `pip-audit` and OSV report nothing for the locked set, but neither sees the native code
inside a wheel, so a bundled library can be old while the audit is clean. These are bigger than a patch and no
PyPI advisory requires them; each needs its own change.

| Update                          | Why it matters                                                                  | What to check first                        |
| ------------------------------- | ------------------------------------------------------------------------------- | ------------------------------------------ |
| ~~playwright 1.64.1 to 1.66.0~~ | Done 2026-12-15 (pin and lock bumped; `pyee` is no longer a dependency of 1.66) | The live portal fetch is the owner's check |
| ~~msal 1.40~~                   | Done 2026-12-15                                                                 |                                            |

Minor updates applied 2026-12-15 (changelogs read: fastapi 0.167 to 0.168.1 add features only, uvicorn 0.57 adds the opt-in `--timeout-lame-duck`): fastapi 0.168.1, uvicorn 0.57.0, setup-uv v10.4.2 (CI), cyclonedx-python-lib, filelock, grimp, idna, librt, platformdirs, pytest-xdist, stevedore.

Rechecked 2026-12-15 (night): `pip-audit` on the exported lock finds nothing; the only outdated locked package was `pyparsing`
3.3.3 to 3.3.4 (patch, applied). `requires-python` and the image's Python (3.12.16) are the same.

Rechecked again 2026-12-15 (evening): `pip-audit` on the exported lock finds nothing; the only outdated locked package was the
stub-only `types-pyyaml` (patch date bump, applied). `requires-python` and the image's Python (3.12.16) are the same.

Rechecked 2026-12-15: `pip-audit` on the exported lock finds nothing; `urllib3` 2.8.0 to 2.8.1 (patch) and
`opencv-python-headless` 5.0 to 5.1 applied (QR decode and OCR preprocessing compared by hash on the 6 sample photos:
same result before and after). The other open minors above are unchanged, and `requires-python` and the image's
Python (3.12.16) are the same.

Rechecked 2026-12-28: applied the patch python-dotenv 1.2.5. `python:3.12.16-slim` is still the newest 3.12. Not applied
(minor or major): annotated-types 0.9, fastapi 0.169, filelock 4.7, import-linter 2.18, markdown-it-py 4.4, mypy 2.5,
platformdirs 4.16, starlette 1.11, uvicorn 0.58.

Rechecked 2026-12-22: applied the patches fastapi 0.168.4, publicsuffixlist 1.1.2.20261222 and the types-pyyaml stub date
bump, and the newer `python:3.12.16-slim` digest (Debian package updates; 3.12.16 is still the newest 3.12). Not applied
(minor or major): import-linter 2.18, mypy 2.5, pypdfium2 5.16, rapidfuzz 4.0, reportlab 5.2, uvicorn 0.58.

Rechecked 2026-12-19: `pip-audit` and OSV report nothing for the 106 locked PyPI packages (`mk-sunat-api` is a git
dependency at its newest tag, v0.3.0, and neither tool covers it). Applied: the `python:3.12.16-slim` digest (Debian
security updates to OpenSSL, glibc, zstd and shadow; 3.12.16 is still the newest 3.12), uv 0.13.17 in the image, and
the patches fastapi 0.168.3, opentelemetry-api 1.46.2, playwright 1.66.1, publicsuffixlist 1.1.2.20261218, ruff 0.17.8
(pre-commit hook too), soupsieve 4.1.6 and the two type stubs. `requires-python` is unchanged. Minor or major
releases, not applied: filelock 4.7, import-linter 2.18, markdown-it-py 4.4, mypy 2.5, platformdirs 4.16, rapidfuzz
4.0 (major), starlette 1.11, uvicorn 0.58 and uv 0.14 (image).

## Weekly audit 2026-12-23

No Critical, High or Medium finding (receipt-reading phase 1 and the rest of the input surface were swept). Open items:

| Severity | Item                                                                                                                                                                     |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Low      | Kept photos (`pipeline/learning.py` `keep_photo`) have no byte budget or per-sender cap; an admitted abusive sender can fill the disk. Needs a config key: owner's call. |
| Low      | Removing a person (`kernel/removal.py`) leaves their kept photos in `learning/<id>/` until `forget --purge` per invoice.                                                 |
| Low      | `record.json` keeps `num_doc_adq`, a boleta buyer's DNI. R-2.16 promises only no OCR name; owner to confirm or drop it for DNI type.                                     |
| Fixed    | `keep_reading` raised `KeyError` on a malformed reading and could fail the extract job; it now only logs.                                                                |

## Weekly audit 2026-12-28

No Critical, High or Medium finding (everything since the 2026-12-23 audit was swept: QR link fetcher and learned links,
the new Gastos button screens, Drive and Sheets writes, PDF reading, mailbox filing, ops-repo workflows, deploy
scripts). `pip-audit` reports only the pillow advisory already ignored in CI. Open items:

| Severity | Item                                                                                                                                                                                                                                                                                                                                                                                                                   |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Low      | `pipeline/extract.py` `_mark_digital_pdf` and `flow_docs.without_held_pdf` (D261): any PDF with a text layer is kept as the filed document (flow A skips the fetch chain). A sender can build a PDF with real header values so SUNAT passes but other lines or buyer data differ. Accepted by design; fix if wanted: in flow B compare the sent PDF's lines and total with the XML, in flow A trust only some senders. |
| Fixed    | `joinpick`, `joinok` and `ownpay` checked the pressed id with `isdigit()`: a forged `joinok` naming the draft's own expense, a non-ASCII digit or an oversized id raised an uncaught error (one failed message, nothing granted). They now match `ID_ARG` and `joinok` must name the expense the draft confirmed.                                                                                                      |

## Weekly audit 2026-12-29

No Critical, High or Medium finding (everything since the 2026-12-28 audit was swept: tax mail intake and search,
unverified-sender proposals, idle press, line holds). `pip-audit` reports only the pillow advisory; check that the id
CI ignores matches the one pip-audit prints. Open items:

| Severity | Item                                                                                                                                                                                                                                                                                                                                                                                                                            |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Low      | `modules/tax/search.py` lists mail by date only (`-in:draft after:<90 days>`), keeps the newest 300 and downloads each in full before `tax_mail_verdict` checks the sender. About 300 outside mails push the accountant's guide out of the window (IM-124 "nothing found"; the automatic per-line search runs once). Fix: put the senders in the Gmail query, or read headers first. Needs a change to the `search_since` port. |
| Note     | `tax/settings.py` `mail_senders` accepts `@gmail.com` and other free-mail domains; a verified sender there with "impuesto" in the subject and a PDF is taken unasked. The setting is owner-only. Fix: refuse `@domain` for a short list of free-mail domains.                                                                                                                                                                   |
| Note     | `tax/mail.py` caps open sender proposals at 3 across all senders; a spoofed domain without DMARC can keep the slots full (availability only, E-D881).                                                                                                                                                                                                                                                                           |
| Fixed    | `kernel/line_holds.py` `hold()` did not retake a lapsed hold (`ON CONFLICT DO NOTHING`). `held()` already ignored it and the only caller never reached it, so no line was blocked; `hold()` now matches `held()`. When a second holder is added, `release()` must also match the holder.                                                                                                                                        |

## Weekly audit 2026-12-29 (evening)

Scope: the resent-PDF correction (D264, #838) and the bare-PDF follow-ups (D262, #836). No Critical, High or Medium
finding; no formula injection (every written cell goes RAW through `escape_formula`). Open items:

| Severity | Item                                                                                                                                                                                                                                                                                                                                                                                                               |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Low      | `pipeline/resend_fix.py`: a resent PDF read from its text layer is an equal source to the stored one, so with the same key and total it can still re-split base, IGV and charges inside R-2.4's tolerance. Bounded by: same profile, same total, no negative amount, none above the total, the old values kept in `correct_row.before`. Fix if it matters: keep a fix to one resend per receipt, or ask the owner. |
| Note     | `pipeline/correct_row.py`: the handler trusts `correct_row.receipt` in the copy's flow data and does not compare profiles. Only `_resend_fix` writes it, so channel input cannot reach it today. Fix: compare `profile_id` before writing.                                                                                                                                                                         |
| Note     | `amend_row` reads the row number from `keys()`, then writes only the corrected cells of it; an owner sorting or inserting rows in that window makes the update land on another receipt's row. `upsert_row` has the same gap; `amend_row` writes only the corrected cells, so the damage stays small.                                                                                                               |
| Low      | `store/fetch_attempts.py` `perunio_tries`: "this round" compares an attempt's `at` with `fetch_round_at`, both transaction-start `now()` values, so a write that straddles a round start counts for one side or the other. Effect: one round more or less keeps Perunio, never a missed attempt. Accepted, see D268 (R-S5). Found in the review of #858.                                                           |
