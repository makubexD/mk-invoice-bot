# A learned link the bot wrote whole is approved at its first proof

Follows `docs/plan-qr-link-autolearn.md` (D254) and `docs/plan-qr-link-repo-file.md` (D255), both live. After the
live proof of 2026-12-26 (capture #112) the owner asked to see the issue or pull request of the newly learned
store. There was none: the link had one proof, and a link is approved and filed only at its second.

The owner then decided (2026-12-26): when the learned link opened and the files were downloaded with every field
filled into the URL by the bot, that one success is the proof. The issue is opened in the ops repo then and its
pull request merges by itself, with no call to the owner. The owner is needed only when not every field could be
filled, the store is not clear, or something needs a manual look. From the second receipt on the bot goes by the
RUC straight to the known link: the reading gives the fields and the known link is filled.

This changes the owner's answer 2 of D254 ("approved by itself after two receipts") and D255's "a link with one
proof is not filed". It is recorded as D256.

## What was found (2026-12-26)

- **"Every field filled by the bot" has an exact meaning in the code.** A template holds each query parameter
  either as the format of a receipt value (`fmt`: the type, series, number, date, total, a RUC) or as a value kept
  as read (`literal`), which the bot cannot write for another receipt. A template with no value kept as read is one
  the bot writes whole. The live template of the issuer of capture #112 is such a one: six parameters, six formats.
- **The two-receipt rule lives in one place,** `store/learned_links.py` (`PROOFS_TO_APPROVE`, `record_proof`,
  `_change`). The notices and the ops repo's issue follow the `Proof` it returns (`pipeline/link_learning.py`).
- **The ops repo already takes a link with one proof.** Both copies of the file's rules accept `approved` with
  `proofs >= 1`, and a new issuer's first file gets the verdict `merge` (`learned_link_pr.py`). No rule under `deploy/ops-repo/` changes (step 5 edits one comment there), so the ops repo is not
  installed again.
- **"By the RUC straight to the known link" is how an approved link already works.** `qr_link` tries the approved
  template first, filled with the receipt's values, for every receipt of the issuer, with a QR or without, and stops
  at the first try that gets the files. Only a `worked` link is held back to receipts whose own QR is on its host.
  So approving at the first proof gives the second receipt this path, and nothing in the fetcher changes.
- **The database is what the bot reads.** The file in the ops repo is the copy to rebuild from
  (`invoicebot learned-links-load`, D255); a merged pull request needs no deploy.

## Design notes

- **The rule.** A template is `approved` at its first proof when the bot wrote the link whole. That is three
  things: no parameter is kept as read; the link that got the files is exactly the one the bot writes from the
  template; and the base's path holds no run of four or more digits and no part of sixteen or more characters. Only
  the query is read for values, so a path can carry a token or a person's document, and such a path must not reach
  the ops repo, where history is permanent (D255). Any other template is saved as `worked` and approved by a second
  receipt, as today: only a second receipt can tell a constant from a token of one receipt.
- **Widened by the finish review (2026-12-27).** The third thing now reads the whole link outside the query's
  values: the base has no port (the ops repo's file refuses one, so the link would be approved and never filed);
  its host, its path and every parameter's name hold no run of four or more digits and no `@`, percent-escaped or
  not; and no name has thirty-two or more characters. And one receipt is one proof: sent again with other
  parameters, the receipt that saved a `worked` row starts the new template as `worked`.
- **Where a template takes another's place.** On the same base with other parameters, in either state, the new one
  starts by the same rule. On another base it replaces a `worked` one as `worked` with one proof, as today, so one
  photo cannot put another host in an issuer's row and have it approved at once.
- **A new `Proof`, `APPROVED_FIRST`,** so the first-proof approval has its own notice. The second-proof text says
  "también sirvió", which would be false here.
- **The admins are told once, with [Rechazar].** The notice is not a question and nothing waits for it. It is the
  only place the owner sees the host before the link serves every receipt of the issuer.
- **A link already `worked` with one proof** (the live one) is not changed by the deploy. Host step 2 removes it,
  so the next receipt of that issuer is a first proof under the new rule.
- **Steps 3 and 4 go in one pull request.** Between them a first approval sends no notice and
  `test_pipeline_link_learning.py` is red; each step's own test command passes.

## What this gives up

D254's review made a proof need a second receipt so that one crafted photo could not get a host approved. With this
plan one photo can: a real receipt of the issuer (SUNAT's code 1 proves the receipt, not the link) carrying another
QR, whose link holds only receipt values and whose host answers with a PDF that names them. That host would then
be asked about every later receipt of the issuer, with its series, number, date and total, and its files would be
filed as the receipt's. The buyer's document goes too when the link carries it, as the link of capture #112 does
(added by the finish review, 2026-12-27; the owner has not read this sentence yet). Before, this took two such
photos (D254's open point, default "automatic").

- **What still stands.** The host must be public and `https` (the guarded client). The admins get the notice with
  the host and [Rechazar]. The link is filed in the ops repo, where it can be read. An issuer whose link is already
  approved is not moved to another host by a photo, and a `worked` link replaced from another host stays `worked`.
- **The file check is weak against this.** A PDF passes when it holds the issuer's RUC, the series and number and
  the total, all printed on the receipt, so a forged PDF cannot be told apart (accepted in D254).
- **[Rechazar] is not a way back to the good link.** It stops every QR link of that issuer, and it is lifted only
  in the database, with the ops repo's file corrected by hand.
- **A wrong first link sticks.** An approved row is left alone by a link on another base: the real link then gets
  the files, is reported each time (BR-S12_found) and is never learned. The way out is to delete the row in the
  database and correct the ops repo's file.

The owner decided with the first paragraph known; D256 records all of it and the finish review's security audit
reads this section.

## Known limits

- **One receipt cannot always tell the format.** A total of 118.25 is written the same with two decimals and in its
  short form, and an eight-digit number the same padded or not; the first format that matches is kept. A later
  receipt without a QR can then fail on the approved link. One with a QR corrects the formats, but that change
  arrives at the ops repo as `in_doubt` and waits for the owner there. The same holds when an approved link takes
  other parameters on its base. These are the cases that still call the owner.
- **Digits split by a separator are not seen.** A path such as `/456-789-12/` holds no run of four digits, so a
  document written that way does not keep its link at `worked` (finish review, 2026-12-27). Nor is a token of
  letters in the host, which has no length check, or in a name of under thirty-two characters.
- **"Straight to the known link" has conditions,** unchanged: SUNAT's code 1 is stored, the issuer has no store
  file and no veto, and the reading has every value the link needs.

## Left out

- **The fetchers' order.** `qr_url` and `portal_registry` still run before `qr_link` (a review's point in D254);
  for an issuer with a learned link both end at once.
- **A command to approve a row by hand.** The next receipt does it.

## Questions for the owner (the plan builds the defaults)

1. **The notice at the first proof.** Default: the admins get one text with [Rechazar], and nothing waits for an
   answer. The other answer is no text at all, which leaves the ops repo as the only place to see a new host.
2. **Its words.** Default: "✅ Seguí por mi cuenta el enlace del QR de {razon_social} (RUC {ruc_emisor}) y con él
   encontré los archivos del comprobante #{id}. Todos sus datos los escribo yo desde el comprobante, así que el
   enlace de {host} queda aprobado: lo usaré para sus comprobantes, tengan QR o no."
3. **A link with a value the bot cannot write.** Default: as today, saved at the first receipt and approved by the
   second.

## Step 1: the rules and the text `[inline: spec wording]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/06-business-rules.md`,
`src/invoicebot/rules/messages_es.py`.

- `05`: new row D256 (owner, 2026-12-26; changes D254's answer 2 and D255's "which links"): the owner's words, the
  rule, "What this gives up" and "Left out" above, and the three defaults as "owner asked for the recommended
  answer". D254 and D255 are merged decisions: add to each only "changed by D256" where the two-receipt rule and
  "a link with one proof is not filed" are stated. Under "Open (2026-12-24)", the first point (does the approval
  stay automatic) is closed with a pointer to D256.
- `02`: R-5.2, "approved by itself after two receipts" becomes "approved by itself at its first receipt when the bot
  writes every value of its query, else after two receipts"; R-5.11's "WHEN a learned link is approved" is unchanged.
- `06`: the BR-S12 row says the same; the line of BR-S12's other texts gains `BR-S12_first` with question 2's words.
- `messages_es.py`: `"BR-S12_first"` with those words, after `"BR-S12"`.

Test: `uv run pytest -q tests/unit/test_rules_parity.py tests/unit/test_user_text.py`

## Step 2: the fetcher says whether the bot wrote the link `[worker]`

Files: `src/invoicebot/fetchers/link_template.py`, `src/invoicebot/fetchers/qr_link.py`,
`tests/unit/test_fetchers_qr_link.py`.

- `FollowedLink` gains `written: bool`: whether the link that got the files equals `filled(template, invoice)`.
  It is False with no template. Its docstring says so.
- `qr_link._followed` sets it from the URL of the try that got the files.

Cases (D256):

- A variant the bot wrote (the total with a dot) gets the files: `written` is True.
- The receipt's link as read gets the files and equals what the bot writes: True.
- The link as read gets the files but the bot writes it another way (a date with a bare `/`, a lower-case escape):
  False. A fragment cannot get here: `followable` refuses one.
- The files came from a link with no template: False.
- The learned template, filled, gets the files on the receipt's own host: True.

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py`

## Step 3: the store approves at the first proof `[worker]`

Files: `src/invoicebot/store/learned_links.py`, `src/invoicebot/pipeline/link_learning.py`,
`tests/integration/test_store_learned_links.py`, `tests/integration/test_learned_links_load.py`.

- `Proof.APPROVED_FIRST = "approved_first"`: the template is approved on its first receipt.
- `record_proof` gains the keyword argument `written: bool`; `link_learning._proof` passes `found.link.written`
  (its only caller; nothing else of that file changes in this step).
- A private `_first(template: str, written: bool) -> tuple[Proof, str]` returns `(Proof.APPROVED_FIRST, APPROVED)`
  when all three hold, else `(Proof.LEARNED, WORKED)`: `written`; no parameter has a `literal` (tested with
  `is not None`: a blank value kept as read counts); and the path of `base` has no run of `_PATH_DIGITS = 4` or
  more digits and no part between slashes of `_PATH_PART_CHARS = 16` or more characters.
- `record_proof`: the insert takes its state from `_first` and returns its proof.
- `_change` takes the template and `written` too. `differs is _Differs.QUERY`, in either state, returns
  `(*_first(...), 1)`. A `worked` row with any other difference still returns `(Proof.LEARNED, WORKED, 1)`. Its
  other branches are unchanged.
- The comments of `WORKED`, `APPROVED` and `PROOFS_TO_APPROVE` and the docstring of `record_proof` say the rule.

A test that today saves a first proof as `worked` with a template of formats only takes a template with one value
kept as read, so it keeps proving the two-receipt rule; its assertions do not change. That includes the `worked`
case of `test_learned_links_load.py` (its `_seed` and the file it loads), with `_seed`'s docstring corrected.

Cases (D256), each with `written` True unless said:

- First proof, no value kept as read: the row is `approved` with 1 proof; the result is `APPROVED_FIRST`.
- First proof, one value kept as read: `worked`, 1 proof, `LEARNED`. The same with a blank value kept as read.
- First proof, no value kept as read, `written` False: `worked`, `LEARNED`.
- First proof, no value kept as read, a path with a run of four digits: `worked`, `LEARNED`. The same for a path
  part of sixteen characters. A path of short words (`/consulta/cpe`) is `APPROVED_FIRST`.
- A `worked` row, another receipt, the same template: `approved`, 2 proofs, `APPROVED`.
- An `approved` row from a first proof, the same receipt again: `NONE`, still 1 proof.
- That row, another receipt, the same template: `NONE`, 2 proofs, still `approved`.
- A `worked` row and a template on another base with no value kept as read: `worked`, 1 proof, `LEARNED`.
- A `worked` row, other parameter names on the same base, no value kept as read: `approved`, 1 proof,
  `APPROVED_FIRST`.
- An `approved` row, other parameter names on the same base, no value kept as read: `approved`, 1 proof,
  `APPROVED_FIRST`; with a value kept as read: `worked`, 1 proof, `LEARNED`.
- An `approved` row, only formats differ: `APPROVED`, proofs unchanged. Another base: `OTHER`, row untouched.
- Another value in a parameter both keep as read (a token per receipt): `OTHER`, row untouched, in both states.
- A `worked` row with no value kept as read and 1 proof, as on live before this plan: the same receipt is `NONE`;
  another receipt is `APPROVED` with 2 proofs.
- A vetoed issuer: `NONE`, the row untouched.
- Two first proofs at once, two receipts, no value kept as read: one `APPROVED_FIRST` and one `NONE`; the row is
  `approved` with 2 proofs.

Test: `uv run pytest -q tests/integration/test_store_learned_links.py tests/integration/test_learned_links_load.py`

## Step 4: the notice and the ops repo's issue at the first proof `[worker]`

Files: `src/invoicebot/pipeline/link_learning.py`, `tests/integration/test_pipeline_link_learning.py`,
`tests/integration/test_pipeline_fetch.py`.

- `MESSAGE_FIRST = "BR-S12_first"`; `_NOTICES[Proof.APPROVED_FIRST] = MESSAGE_FIRST`.
- `record_found` queues the file (`_mirror`) for `Proof.APPROVED` and `Proof.APPROVED_FIRST`. Its docstring says so.

As in step 3, a test that needs a `worked` link takes a template with one value kept as read.

Cases (D256, R-5.11, BR-S12):

- A first receipt whose link the bot wrote whole: each admin gets BR-S12_first with [Rechazar]; the outbox holds
  one `github` row with `op` `learned_link` whose file says `approved`, 1 proof and that receipt.
- A first receipt whose link keeps a value as read: each admin gets BR-S12; the outbox holds no `github` row.
- A first receipt whose link got the files as read and is not what the bot writes: BR-S12, nothing queued.
- That issuer's second receipt: BR-S12_approved and one `github` row with 2 proofs (as today).
- GitHub off (`repo` None): BR-S12_first is sent and nothing is queued.
- An issuer whose row the file's rules refuse (a natural person's RUC): approved, the notice sent, nothing queued,
  one warning with the error's class only.
- [Rechazar] on a link approved at its first proof: the row is `rejected`, BR-S12_rejected is answered and the veto
  is queued.
- `test_pipeline_fetch.py`: a fetch job whose `qr_link` attempt follows the receipt's own link, written whole, ends
  with the row `approved` and the issue queued in the same transaction as the files.

Test: `uv run pytest -q tests/integration/test_pipeline_link_learning.py tests/integration/test_pipeline_fetch.py -k "link"`

## Step 5: the file's rules are pinned for one proof `[worker:low]`

Files: `src/invoicebot/github/learned_link_file.py`, `deploy/ops-repo/scripts/learned_link_pr.py`,
`tests/unit/test_github_learned_link_file.py`, `tests/unit/test_learned_link_pr.py`.

No rule changes. Only the comment beside the states in each of the two files is edited: it says a link with one
proof is never filed, and now says a link is filed when it is approved, with one proof or more (D256). The ops
repo's installed copy takes that comment at its next install; nothing is installed for this plan.

Cases (D255, D256):

- `LinkFile` with `approved`, 1 proof, a receipt and a template of formats only validates, and its text reads back
  equal.
- `learned_link_pr`: an issue body with that file, for an issuer with no file yet, gets the verdict `merge`.
- The same body when the issuer's file holds another template gets `in_doubt` (as today).
- `approved` with 0 proofs is still refused on both sides.

Test: `uv run pytest -q tests/unit/test_github_learned_link_file.py tests/unit/test_learned_link_pr.py tests/unit/test_learned_link_rules_parity.py`

## Step 6: the log names apiperu when it answers `[worker:low]`

Files: `src/invoicebot/sunat/mk_adapter.py`, `tests/unit/test_sunat_mk_adapter.py`.

Not part of D256: the owner asked which provider validated capture #112, and the log could not say. It was apiperu
(the only path with the validez API off, R-4.4), but only a failure was logged.

In `ApiperuValidator.check`, after the code is known to be one of SUNAT's, log at INFO
`"sunat: apiperu answered code %s"` with the code. Nothing of the receipt is logged.

Cases (R-4.4, R-9.16):

- Each code "0" to "4": one INFO record with that text and the code, and the returned status is unchanged.
- The record holds no RUC, series, number, date or total of the reading.
- An unknown code logs the existing warning and no INFO record.
- A library error and an incomplete reading log no INFO record.

Test: `uv run pytest -q tests/unit/test_sunat_mk_adapter.py`

## Step 7: the docs and the docstrings `[inline: doc wording]`

Files: `docs/platform-map.md`, `deploy/README.md`, `src/invoicebot/fetchers/qr_link.py`,
`docs/plan-qr-link-autolearn.md`.

- Platform map, the learned link's lines: "approved by itself at its first receipt when the bot writes every value,
  else after two"; the ops file is opened at that approval.
- `deploy/README.md`, the learned links' section: a link can arrive with one proof.
- `qr_link._usable_template`'s docstring: a link that only worked is one with a value kept as read (D256).
- `docs/plan-qr-link-autolearn.md`: one line under its title, "its two-receipt rule was changed by D256
  (`docs/plan-qr-link-first-proof.md`)".

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py`

## After merge (host steps, each with the owner's GO)

1. Deploy the merge commit, run the deploy sandbox checks and read the journal.
2. Remove the one live row of `learned_links` (`worked`, 1 proof, learned before this plan). Nothing else of
   capture #112 is touched.
3. The live proof is the next receipt of that issuer, or of any issuer whose QR is on a host the bot does not know.
   Expected: `qr_link` `ok`, the row `approved` with 1 proof, BR-S12_first to the admins, one issue labelled
   `learned-link` in the ops repo and its pull request merged by the workflow, `learned_links/<ruc>.json` on its
   main branch.
4. The receipt after that one: `qr_link` gets the files at its first try with the learned link, and the log shows
   `sunat: apiperu answered code 1` for its validation.
