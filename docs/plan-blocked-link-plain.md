# The blocked QR link as a plain link (D253)

Owner, 2026-12-24, after live case #107 (the QR was read, its host is not in `qr_url_hosts`): the admins' notice
"🔗 No se pudo seguir el enlace del comprobante #{id}: {link}" (BR-F31) shows the link as
`hxxps://portal[.]example[.]pe/...`. It has to be edited in several places before it can be opened or pasted into
the chat to teach the portal. The owner wants a normal link: fewer things to fix or type, even when the link was
not read fully right. The manual flow to type a link stays as it is.

This is the choice "a tappable link with the preview turned off (a channel change)" of the open question "How
should the admins get an unknown QR link?" in `specs/05-open-questions.md`.

What the code does today:

- `pipeline/fetch.py` `_defanged`: drops non-printable characters, percent-encodes everything outside
  `_URL_SAFE`, then writes `hxxp`, `[.]`, `[@]` and `[:]//`, and cuts at 300 characters with `…`.
- The link is the QR's text. `extract/qr_payload.py` keeps it only when it starts with `http://` or `https://`.
- Telegram: `channels/telegram/transport.py` `_payload` sends plain text with no `parse_mode` and does not turn
  the link preview off, so Telegram's servers would fetch a link in the text to build the preview card.
- WhatsApp: `channels/whatsapp/payloads.py` `text_payload` never sets `preview_url`, and Meta's default is no
  preview. `test_text_payload_matches_meta_shape` already pins the exact payload. Nothing to change there.

Decision D253 (step 1), the owner asked for the plain link and the details below are proposed:

1. The notice shows the link as plain text: the scheme, dots and `://` as read, so both chat apps make it a link
   the admin can tap or copy. Still only the admins get it, once per fetch round, with no state change (BR-F31).
2. Kept from today: non-printable characters are dropped, every character outside the URL set is percent-encoded
   (so the link is one word: no space, no markup, no Unicode dot or look-alike letter), and a link over 300
   characters is cut and ends with `…`.
3. `@` is percent-encoded too (`%40`). A link written `https://known.pe@other.pe/` would open `other.pe` while
   showing `known.pe` first; a browser refuses `https://known.pe%40other.pe/`. In a path or a query `%40` means
   the same as `@`. So a name part cannot disguise the host.
4. A second `://` inside the link is written `%3A//`, as today's `[:]//` did, so no second `://` stays live: an
   inner `https://` or `tg://` cannot be linked on its own. A browser still opens the first host, and in a query
   `%3A` means the same as `:`.
5. Telegram is asked for no preview: every text message of the outbox goes out with
   `link_preview_options: {"is_disabled": true}`. This is meant for every text: the ones that carry a raw link
   today (BR-F14 and the other portal texts in `rules/messages_es.py`, and texts of the partner, exports and
   purchases modules) lose any preview card on Telegram. No code depends on one. Amends D180. No new field on
   `OutboundMessage`, no config key, no migration.

Not chosen: a URL button (D194 `Link`). Its validator refuses `http`, a port and a name part, which are among
the links that get blocked, and a button hides the address until it is opened.

Known limits, accepted:

- A link over 300 characters is cut, so it opens the wrong page; the `…` shows it was cut. 300 is also the longest
  link that can be taught (`MAX_TAUGHT_URL_CHARS`).
- A link with a name and password does not open as written (point 3). Receipt QRs do not carry one. A chat app
  might still link only one side of `%40`, or each side on its own (next point).
- A bare domain inside the link (`https://a.pe/,other.pe`) is left as read; today's `[.]` broke it. It has no
  `://` of its own and sits inside the one word. Finish review, 2026-12-24 (on a port of Telegram's link detection,
  not on a live client): when a character other than a letter, a digit, `.` or `-` sits in the host part
  (`https://known.pe,other.com/x`, or the `%40` of point 3), Telegram may link the two sides as two links.
- The encoding cannot make a host honest: `known.pe.other.pe`, a look-alike or punycode host, and a host with
  `%2e` or another encoded character in it open what a browser makes of them. The admin reads the host before
  trusting the page, as with any link.
- The link can be tapped but not always taught: teaching refuses `http`, a port and a fragment
  (`taught_url_refusal`).
- The two direct sends outside the outbox (`wiring/telegram.py`, `api/telegram_webhook.py`) carry fixed texts
  with no link and are not changed.
- Tapping the link opens an unknown site on the admin's phone (a `t.me` or `wa.me` link opens in Telegram or
  WhatsApp itself, and a link to a host of the admin's own network is asked from there). That is the owner's
  choice; the bot still never follows it.

Out of scope, from the same talk: the Choza Nautica store file and host, and finding a printed link by its shape.

The worker is off: every step is inline (`Route: inline:worker unavailable`).

Plan review, 2026-12-24 (Opus, high; the encoding run in Python and the results through a WHATWG URL parser): one
High, the inner `://` was left live (now point 4). Also from it: the host claim of point 3 was too wide, the
amended text is BR-F31 and not D250, the texts that lose a preview card are named, the first test uses a link a
QR can make, and two more known limits. Not checked by it: how the two apps detect links, and the Bot API and
Meta documents (the field name and Meta's default are from knowledge); the live check after the merge covers
Telegram.

## Step 1: the decision and the spec `[inline: spec text, worker off]`

Files: `specs/05-open-questions.md`, `specs/06-business-rules.md`, `docs/platform-map.md`.

- `05-open-questions.md`: add row D253 after D252 with the five points above, the choice not taken and the known
  limits in one or two sentences, and "amends BR-F31 (the link is no longer written so it cannot be tapped) and
  D180 (no link preview)". In "Open (2026-12-23)" remove the bullet "How should the admins get an unknown QR link?"
  (answered by D253).
- `06-business-rules.md` BR-F31, the outcome cell: "The admins get one notice per fetch round with the link as
  plain text they can tap or copy, percent-encoded and with no preview (D253); no state change, and the sender's
  messages do not change". The trigger and the message text do not change.
- `docs/platform-map.md`, "A QR link not followed (BR-F31)": "the admins get the link as plain text, to tap or
  copy; no chat app previews it (D253)".

Test: `uv run pytest -q tests/unit/test_rules_parity.py`, then `npx prettier --check` on the three files.

## Step 2: Telegram never asks for a link preview `[worker]`

Files: `src/invoicebot/channels/telegram/transport.py`, `tests/unit/test_telegram_transport.py`.

- `_payload`: the payload is `{"chat_id": chat_id, "text": text, "link_preview_options": _NO_PREVIEW}`, with a
  module constant `_NO_PREVIEW = {"is_disabled": True}` commented "Telegram's servers never fetch a link in a text
  (D253)". `sendDocument` is not changed: a caption gets no preview.
- Module docstring: after "plain text with no `parse_mode`" add "and no link preview (D253)".

Test cases (`uv run pytest -q tests/unit/test_telegram_transport.py`):

- New `test_a_text_with_a_link_asks_for_no_preview`, docstring starting `D253:`. A row whose text is
  `"ver https://portal.example.pe/doc"` sends a payload whose `link_preview_options` is `{"is_disabled": True}`.
- The three exact payload checks (`test_plain_text_sends_no_reply_markup_and_no_parse_mode`,
  `test_a_row_with_a_template_still_sends_its_plain_text`, `test_a_text_at_the_utf16_cap_is_sent`) expect the same
  dict plus `"link_preview_options": {"is_disabled": True}`. No other assertion changes; if another test fails,
  stop and say which.

## Step 3: the notice shows the plain link `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

- Rename `_defanged` to `_shown_link`. Body: drop the non-printable characters, `quote(..., safe=_URL_SAFE)`,
  keep the partition on the first `://` and write every later `://` as `%3A//` (today `[:]//`), cut at
  `_LINK_SHOWN_MAX` with `…`. The `hxxp`, `[.]` and `[@]` replacements go. Docstring: "Return the untrusted
  `link` as one word an admin can tap or copy (BR-F31, D253)", then why: the link comes from a QR code, so
  everything outside the characters of a URL is percent-encoded, `@` included, so that a name part cannot
  disguise the host, and an inner `://` is encoded so that the word holds one link; the channels build no preview.
- `_URL_SAFE` loses `@`: `":/?#[]!$&'()+,;=%"`. Its comment names D253 and the reason for `@`.
- `_LINK_SHOWN_MAX` comment: "The longest link an admin notice carries (BR-F31)".
- `_report_blocked_link` docstring: "Send the admins the QR link that was not followed, as plain text (BR-F31,
  D253)." It calls `_shown_link`.
- Remove `import re` (line 508 is its only use).

Test cases (`uv run pytest -q tests/integration/test_pipeline_fetch.py -k "qr_link or link_notice"`), docstrings
starting `BR-F31:`:

- `test_blocked_qr_link_reaches_each_admin_defanged` becomes `test_blocked_qr_link_reaches_each_admin_as_plain_text`:
  link `https://portal.example.pe/doc?id=1` (a QR link always starts in lower case, `qr_payload.py`); one alert
  per admin, `alerts[0]` ends with `f"#{invoice_id}: https://portal.example.pe/doc?id=1"`, state `FETCHING_DOCS`.
- One parametrized test `test_blocked_qr_link_is_shown_as_one_plain_word` replaces
  `test_blocked_qr_link_loses_its_control_characters` and
  `test_blocked_qr_link_cannot_carry_text_a_mention_or_another_link`. Each case: `alerts[0]` ends with `": "` plus
  the shown form.
  - `https://portal.example.pe/a\nb\u202ec` → `https://portal.example.pe/abc`
  - `https://a.pe/ *x* @bot tg://resolve evil\u3002com` →
    `https://a.pe/%20%2Ax%2A%20%40bot%20tg%3A//resolve%20evil%E3%80%82com`
  - `https://a.pe/,https://b.pe/` → `https://a.pe/,https%3A//b.pe/`
  - `https://portal.example.pe@other.example.pe/x` → `https://portal.example.pe%40other.example.pe/x`
  - `http://portal.example.pe:8080/doc?a=1&b=2#f` → the same text, unchanged
- Unchanged and still passing: `test_qr_link_that_was_not_blocked_sends_no_notice`,
  `test_long_blocked_qr_link_is_cut` (301 characters, ends `a…`),
  `test_later_job_of_the_round_sends_no_second_link_notice`,
  `test_blocked_qr_link_notice_does_not_hide_an_admins_question`.
- No test in the repo expects `hxxp` any more: `grep -rn "hxxp\|\[\.\]" src tests` finds nothing.

## Finish

- Checks: the two test commands above, `uv run ruff check src tests scripts migrations`,
  `uv run ruff format --check src tests scripts migrations`, `uv run mypy src`, `uv run lint-imports`. The full
  suite runs in CI only (owner, 2026-12-14).
- Review: full tier (untrusted input shown to a person, user-facing): `py-code-reviewer` and `py-security-auditor`,
  Opus, high, on the whole diff.
- `docs/plan-receipt-download.md`, after "Phase 1 is built (...)": one sentence, "The link of BR-F31 is plain
  text since D253 (`docs/plan-blocked-link-plain.md`)".

## After merge (host steps)

1. `git log <live tag>..origin/main`: a deploy must add only this plan's PR. Otherwise tell the owner the list first.
2. Deploy.
3. Ask the owner to send again the photo of case #107 (its host is still unknown). Expected on Telegram: the notice
   with the whole `https://` link, blue and tappable, and no preview card under it. If a card shows, or the link is
   not tappable, say so: step 2 or 3 does not do what this plan claims.
