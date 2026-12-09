# Security notes: the input surface (audit of 2026-12-09)

Two read-only audits (Opus, high effort) covered every path that takes untrusted input: the WhatsApp and Telegram
webhooks and buttons, inbound mail and attachments, file names and Drive paths, admin forms, and the CLI loaders
(`catalog-import`, `catalog-load`). The chat side had no Critical, High or Medium finding: signatures, body caps,
per-record rights on every button, SQL, Drive queries and media limits all held. No secrets are in this repo.

## Fixed in this change

| Severity | Finding                                                                                                                           | Fix                                                                             |
| -------- | --------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| Medium   | A mailed invoice XML's supplier name replaced SUNAT's name and the supplier was saved "verified" (`catalog-load`, mailbox source) | The name from a mailed XML is a claim: for a RUC SUNAT knows, SUNAT's name wins |
| Low      | Text from XML and sheets reached product and supplier names without the unsafe-character cleaning (R-12.8)                        | `replace_unsafe_chars` on the description and supplier name in the load         |
| Low      | A zip's XML members were held together with no total cap                                                                          | A total cap of 4 × `MAX_XML_BYTES` per zip, then the zip is one problem file    |
| Low      | `catalog-import` errors printed an unknown key as the file wrote it (terminal escape codes)                                       | Each part of the place is cleaned with `replace_unsafe_chars`                   |
| Low      | `catalog-import` accepted any text with an `@` as a supplier address                                                              | The same `is_mail_address` check as the chat                                    |

## Open

| Severity | Finding                                                                                                                                                                                                                                    | Suggested fix                                                                                                                                                                   |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Medium   | `catalog-load` reads mail without checking who sent it. Gmail's `from:` matches the unauthenticated header, so a forged sender can still add a supplier's fake prices and products (its name is now SUNAT's, but the price history is not) | Read the message's `Authentication-Results` as `company_mail._verified` does and skip a message without a DMARC or DKIM pass. Until then, review the dry run before a mail load |
| Low      | `GET /health` is public through the tunnel and uses the webhooks' small database pool: a flood slows the webhooks                                                                                                                          | Cache the ping for about 5 seconds, or answer without the database                                                                                                              |
| Low      | Join requests are limited in total (10 waiting, 20 a day), not per sender: a few throwaway accounts can fill them for up to 7 days. It is how R-K32 is written                                                                             | A product decision: a cap per channel, or no join-by-message on Telegram when invite links are enough                                                                           |
| Low      | `requires-python` allows 3.12.4, where an encoded-word subject could add a header to a reply (CVE-2024-6923). The deploy image's 3.12.16 has the fix, and Gmail's raw metadata may not expose it                                           | Raise the floor to `>=3.12.5`                                                                                                                                                   |
