# Security notes

Open findings of the input-surface audit (2026-12-14, chat, mail, files, admin, web routes and CLI). A row
leaves when it is fixed.

| Severity | Finding | Why it is still open |
| -------- | ------- | -------------------- |
| Low | The `email_inbox` fetcher (`fetchers/email_inbox.py`) takes the XML and PDF of any mail that matches the search, with no sender check, and a message's only PDF even when its name does not match. Someone who knows an invoice's RUC, series, number and total can mail a matching XML with another PDF. | Needs DMARC or DKIM verdicts for Gmail and Graph as company mail reads them, and a decision on the only-PDF fallback, which real suppliers may rely on. |
