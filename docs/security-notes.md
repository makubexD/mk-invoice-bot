# Security notes

## Input-surface audit

Open findings (2026-12-14, second to thirteenth pass 2026-12-15, chat, mail, files, admin, web routes and CLI). A row
leaves when it is fixed.

| Severity | Finding                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  | Why it is still open                                                                                                                                                                                                   |
| -------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Low      | The `email_inbox` fetcher (`fetchers/email_inbox.py`) takes the XML and PDF of any mail that matches the search, with no sender check, and a message's only PDF even when its name does not match. Someone who knows an invoice's RUC, series, number and total can mail a matching XML with another PDF.                                                                                                                                                                                                                                                                                | Needs DMARC or DKIM verdicts for Gmail and Graph as company mail reads them, and a decision on the only-PDF fallback, which real suppliers may rely on. Owner question 53, mock-up in `mockups-email-inbox-sender.md`. |
| Note     | Anyone holding the `admin` area, not only the owner, can ask for a Google consent link for any configured account (`modules/admin/google_screen.py`). It cannot be used: the sign-in completes only for the pinned mailbox, with PKCE and a one-use state.                                                                                                                                                                                                                                                                                                                               | Same open owner question as "Ajustes open to other admins".                                                                                                                                                            |
| Note     | `pipeline/chat_docs.py` `keep_documents`: the name `..` passes the `(folder / name).parent` check; the write then fails on the directory, so nothing escapes. `Path(name).name == name and name not in {".", ".."}` would say what it means.                                                                                                                                                                                                                                                                                                                                             |
| Note     | `inbox_mail` rows are never purged: a stranger's sender, subject and snippet stay in the database. The inbox spec says so on purpose; it is a retention question for the owner.                                                                                                                                                                                                                                                                                                                                                                                                          |
| Low      | `admin/handler.py` (`_ask_email`, `_take_email`) and `admin/person_email.py`: any holder of the `admin` area can set the Correo of the owner or a config admin, without the `may_link` check the chat-link paths use. That address is copied on the person's company mail (`kernel/mail_send._with_copy`) and joins the staff trust list (`store.people_emails`), so a supplier's replies or bounces on it are filed as ours. The owner gets one AD-033 notice. Owner question: did E-D212 mean non-owners may set the owner's address?                                                  |
| Low      | `sinks/mail_bounce.py` `parse_bounce` / `find_bounce` (Outlook path, `pipeline/bounce_watch.py`) accepts a `multipart/report` from any sender that carries the right `X-Microsoft-Original-Message-ID`; the Gmail path trusts only `mailer-daemon@googlemail.com` with DMARC pass. A recipient can fake a bounce (owner told the invoice did not arrive, resend drafted). About 50 junk mails after a send also push a real report off the single page read (`_INBOX_TOP`). Fix: keep only the Microsoft system sender and filter by it.                                                 |
| Note     | `modules/sales/mail_events.py` `_is_staff` and `modules/purchases/mail_events.py` (about line 219): a message in a quotation or request thread whose From is one of our people's addresses is only recorded as sent, with no DMARC check and no announcement. A customer or supplier already in the thread could forge a staff From so their own message is filed silently. It gives no trust and changes no state. Fix if wanted: require `mail.verified` before treating the sender as staff.                                                                                          |
| Note     | `pdfunlock/unlock.py` with `modules/bank/intake.py`: every configured statement password is tried on any PDF a `bank`-area holder sends, and the bot says whether it opened. A bank-area user could test password guesses with a PDF they encrypted. The area is trusted staff. Fix if wanted: try only the password of the account the statement names.                                                                                                                                                                                                                                 |
| Note     | `cli.py` `run()` installs the redaction filter at entry, so CLI logs get the token and callback patterns only. Secret values a command loads later are not registered with it; the code on those paths logs type names only.                                                                                                                                                                                                                                                                                                                                                             |
| Low      | No per-person limit on the bot's replies, and one sequential outbox. `kernel/front_door.py` `_answer_db_person` (K-005, K-006, K-009), `_refuse` (K-002, K-006) and `kernel/summary.py` `answer_pending` queue an answer for every message or press; `queue/outbox.py` sends one row at a time for everyone. A guest-area customer or receipt user sending thousands of texts can delay staff notices.                                                                                                                                                                                   | Needs a once-per-period check like `_help_once_a_day` (`outbox.queued_today`) in both functions, and maybe a per-recipient pending cap in the outbox. Owner question 52.                                               |
| Note     | `wiring/whatsapp.py` `_answer_stale_press` and `kernel/join_requests.py` `claim_press`: the claim of the "no access" answer is keyed on the message id only, so it stops Meta redeliveries but not repeat presses; each tap of an old button by someone who lost access costs one Graph send inside the webhook request and one row (purged daily). Same family as the row above. Fix: also claim once per sender and period (`sender_hash(code_key, f"pressed:{address}")`, 24 h).                                                                                                      |
| Note     | `channels/whatsapp/parse.py` `_identify` and `store/whatsapp_ids.py` `bind`: when a message's phone number matches a profile, a different WhatsApp user id is learned and every other id of that profile, a code-linked one included, is deleted, with no owner notice. Needs a staff number reassigned by the carrier.                                                                                                                                                                                                                                                                  | Fix: do not rebind when the profile already has another id; hold the message and tell the owner once.                                                                                                                  |
| Low      | Stranger's mail text still shown with links, after the strip of subjects, snippets and file names: `sales/screens_pay.py` mail-attachment file names, as VE-068 button labels (line 306) and in VE-059 `{file}` (`_with_reply_file` copies `file["name"]` into `proof["name"]` at line 335, `show()` prints it at line 432; `reply_files.clean_name` only strips the path and cuts the length). The VE-037 `reply_subject` and the EM-077 reply-all addresses and file names now go through `shown.line`, `address` and `file_name`. Senders are verified customers or thread addresses. | Run both through `kernel/shown` (`file_name`, or `reply_files.shown_name`).                                                                                                                                            |
| Low      | `sinks/google_drive.py` `put_file` (about lines 122-133) reuses any file with the same name and uploads nothing. The capture name template has no `tipo`, so an invoice and a credit note of one issuer, date and serie-numero share one file: the second PDF or XML is not filed and its completion message links to the first.                                                                                                                                                                                                                                                         | Compare md5 as `expenses/drive.save_file` does, or add `{tipo}` to the template. Needs the owner's pick of the two.                                                                                                    |
| Medium   | `kernel/mail_watch.py` `tick` / `_handle`: a mail whose parse never ends (the header cap in `mime.py` now refuses the known cases) stalls the 900 s tick, and a cancel never reaches `_count_failure`, so the mail is not given up. A timeout cannot cut a synchronous parse, so the header cap is the only guard; a parse that runs in a worker thread with a deadline would be the fix. (Audit 2026-12-15, 2026-12-15 pass 10)                                                                                                                                                         |
| Note     | `channels/telegram/parse.py` `_parse_callback` and `channels/base.py`: the Telegram button id and the message and reply ids of both channels have no length check at parse (WhatsApp checks the button id). Telegram caps callback data at 64 bytes and only signed or secret-headed calls get here, so it is theoretical. Fix: one `max_length` on the `InboundMessage` fields. (Audit 2026-12-15)                                                                                                                                                                                      |
| Note     | Pass 10 (2026-12-15) read line by line the screen files of sales, purchases, exports and catalog, `purchases/{thread_mail,mails,pay_mail}.py`, `exports/{mail_in,mail_out,mail_text}.py` and `fetchers/{portal,perunio,sunat_sol}.py`; three Low findings, all fixed. Page numbers of a button id reach SQL OFFSET with no cap in `purchases/screens_supplier.py`, `sales/screens_card.py`, `sales/screens_owed.py`, `exports/screens_home.py`: a forged huge number fails that one message only, from staff.                                                                            |
| Note     | `expenses/screens_unknown.py` `_undo`: Deshacer is offered only for a pick outside the 3-day window, but the handler does not enforce that, has no time limit and writes no audit row. A forged button id from a bank-area user removes any `answer='sale'` link; the line returns to pending. Fix if wanted: refuse inside `within_auto_window` and audit both pick and undo. (Audit 2026-12-22)                                                                                                                                                                                        |

Closed without a change (owner, 2026-12-15): the ERP Sheets writes stay RAW and unescaped (R-G15), so names such as
`-5mm` stay clean; RAW keeps a leading `=` as text. The bot makes no CSV to download (`catalog_load` only reads CSV, and the
capture xlsx escapes its cells, R-6.6), so there is no download boundary to guard. Add the quote-on-non-numbers rule there
if a CSV export is ever built.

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

| Severity | Item                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Note     | `modules/tax/search.py` lists mail with `search_from`, which narrows by `from:` terms (`erp_google/company_mail.py` `_from_terms`; `@domain` becomes `from:domain`), then keeps the newest 300 (`MAX_MESSAGES`). Gmail's `from:` also matches display names and, for a domain, subdomains (Gmail behaviour, not tested here), so about 300 crafted mails could still fill the window. `tax_mail_verdict` stops them being taken, not being listed. |     |
| Note     | `tax/settings.py` `mail_senders` accepts `@gmail.com` and other free-mail domains; a verified sender there with "impuesto" in the subject and a PDF is taken unasked. The setting is owner-only. Fix: refuse `@domain` for a short list of free-mail domains.                                                                                                                                                                                      |
| Note     | `tax/mail.py` caps open sender proposals at 3 across all senders; a spoofed domain without DMARC can keep the slots full (availability only, E-D881).                                                                                                                                                                                                                                                                                              |
| Fixed    | `kernel/line_holds.py` `hold()` did not retake a lapsed hold (`ON CONFLICT DO NOTHING`). `held()` already ignored it and the only caller never reached it, so no line was blocked; `hold()` now matches `held()`. When a second holder is added, `release()` must also match the holder.                                                                                                                                                           |

## Weekly audit 2026-12-29 (evening)

Scope: the resent-PDF correction (D264, #838) and the bare-PDF follow-ups (D262, #836). No Critical, High or Medium
finding; no formula injection (every written cell goes RAW through `escape_formula`). Open items:

| Severity | Item                                                                                                                                                                                                                                                                                                                                                                                                               |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Low      | `pipeline/resend_fix.py`: a resent PDF read from its text layer is an equal source to the stored one, so with the same key and total it can still re-split base, IGV and charges inside R-2.4's tolerance. Bounded by: same profile, same total, no negative amount, none above the total, the old values kept in `correct_row.before`. Fix if it matters: keep a fix to one resend per receipt, or ask the owner. |
| Note     | `pipeline/correct_row.py`: the handler trusts `correct_row.receipt` in the copy's flow data and does not compare profiles. Only `_resend_fix` writes it, so channel input cannot reach it today. Fix: compare `profile_id` before writing.                                                                                                                                                                         |
| Note     | `amend_row` reads the row number from `keys()`, then writes only the corrected cells of it; an owner sorting or inserting rows in that window makes the update land on another receipt's row. `upsert_row` has the same gap; `amend_row` writes only the corrected cells, so the damage stays small.                                                                                                               |
| Low      | `store/fetch_attempts.py` `perunio_tries`: "this round" compares an attempt's `at` with `fetch_round_at`, both transaction-start `now()` values, so a write that straddles a round start counts for one side or the other. Effect: one round more or less keeps Perunio, never a missed attempt. Accepted, see D268 (R-S5). Found in the review of #858.                                                           |

## Weekly audit 2026-12-30 (afternoon)

Scope: main since a8a01732: the payment-proof question (#885, #887), the typed-link `https` upgrade (#888), the person-only
portal (#891) and the PDF folds into a receipt that still fetches (D269, D271; #889, #890, both audited by an Opus
auditor in their reviews). No Critical or High finding. #888 only turns `http://` into `https://` before the same request
guard (`check_taught_url`), so no link reaches the network that the guard did not check; #891 adds no input path.

| Severity | Item                                                                                                                                                                       |
| -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Note     | `extract/url_strip.py` `find_enlarged_anchor`: defence in depth. `load_gray` shrinks every photo to `extraction.max_image_px` (2000) first, so with the shipped config the enlarged copy stays under 20 M elements and the new `ENLARGED_MAX_PIXELS` cap (40 M) never fires; it matters only if `max_image_px` is raised above about 8000. A failed resize now returns `None`. Tests added. |
| Low      | `pipeline/upload_choice.py`: a BR-D14 button acts on the profile's newest waiting upload, not the one its question was about (D263); with fetching receipts (D271) a stale tap can hand a newer PDF to the receipt it names. Needs the pending upload's id in the button id. |
| Note     | `pipeline/intake.py` quote path (D271): the flow's `manual_uploads` is not checked (intake has no config), so a quoted PDF for a flow with no PDF upload stays linked and is skipped by `attach_upload`, with no reply. |
| Note     | `pipeline/bare_pdf.py` BR-D14 still lists a `MANUAL_REQUIRED` receipt whose flow takes no PDF; a tap links the PDF and `attach_upload` skips it. |

## Weekly audit 2026-12-30 (evening)

Scope: whole input surface, first the D272 PDF text read, the D273 probe on a saved receipt and the bare-PDF code (Opus auditor).
No Critical or High. `pip-audit`: only the pillow advisory CI already ignores (id confirmed, GHSA-rr9w-vmjp-9cg9).

| Severity | Item |
| -------- | ---- |
| Fixed    | `extract/ocr_parse.py` `LAST_AMOUNT` ran over a whole joined text: a line of 80 000 grouped digits took about 20 s (a 4 KB, 5-page PDF 35 s) while it held the single extraction slot. The label is looked for first and the last amount only on lines of at most `MAX_AMOUNT_LINE_CHARS` characters. Test added. |
| Fixed    | `_buyer_values_end` was quadratic in the number of `:CLIENTE`-style lines (6000 lines about 9 s). One backward pass now. Test added. |
| Fixed    | `pipeline/portal_probe.py`: a look at a saved receipt saved a `worked` entry for a link nobody approved, which the fetch then used for every profile. It learns only for an approved link or a receipt that waited (D273). Test added. |
| Fixed    | `extract/pdf.py` `document_pages` stops reading pages once the text budget is spent. |
| Low      | `extract/__main__.py` `_pdf_reading` parses the joined pages in full a second time and keeps only the amounts; bounded by the page cap and the helper timeout. Calling `_read_amounts` alone would halve the cost. |
| Note     | `store/invoices.py` `probe_invoice`: a proposed (unapproved) link is probed on the issuer's newest waiting receipt of any profile (D193, D273); only the filed fallback is limited to the proposer. |
