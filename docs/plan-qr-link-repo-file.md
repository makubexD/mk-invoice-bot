# Learned links are also kept as files in the ops repo (D255)

Owner, 2026-12-24: every learned link (D254, table `learned_links`) is also kept as a file in a repo, arriving by an
issue and a pull request that merges by itself when nothing is in doubt, so a lost or corrupted database can be
rebuilt from the files. The database stays the home (D254, answer 3); the files are the copy to rebuild from.

No migration, no new dependency, no new config key.

## Design

**Where the files live.** The private ops repo, one file per issuer, `learned_links/<ruc>.json`. This repo is public
and CI refuses a real RUC in it (D47). The bot's App is already installed on the ops repo and keeps "Issues only"
(D45): the process that reads untrusted photos gets write access to no repo, least of all the one that builds it. A
workflow in the ops repo does the writing, from typed text it validates again. This is what makes the automatic
merge acceptable.

**Which links.** An approved link and a veto. A link with one proof (`worked`) is not filed: one of its values kept
as read can be a token of that one receipt, and git history is permanent. An approved link's kept values were equal
on two receipts.

**The file.** JSON, so the ops repo needs only the Python standard library. Sorted keys, 2 spaces, ASCII, one
trailing newline:

```json
{
  "changed_at": "2026-12-24T22:20:00.123456Z",
  "format": 1,
  "last_receipt": "01-F001-119",
  "proofs": 2,
  "ruc": "20000000001",
  "state": "approved",
  "template": {
    "base": "https://portal.example.pe/doc",
    "params": [{ "fmt": "serie", "literal": null, "name": "s" }]
  }
}
```

`changed_at` is the row's `updated_at` (the database clock), always in this one UTC form, so two values compare as
text. `template` is null exactly when `state` is `rejected`. A vetoed row may still hold a template in the database
(the veto does not clear it); nothing reads it, so the file drops it.

**Bot side.** An approval, an approved link written another way, and the veto each queue one outbox row, channel
`github`, op `learned_link`, in the same transaction. It is a new op and not `create_issue`: that one is bound to a
gap (fingerprint, `IssueFields`, the gap row's callback, the `gap` label search). The issue has the label
`learned-link`, the title `learned link <ruc>: <state>` and this body:

````text
<!-- learned-link:<ruc> -->

```json
<the file>
```
````

The write counts in the daily budget (D117). A row over it is put back for an hour without counting an attempt, so
issues can arrive out of order; `changed_at` is what orders them.

**Ops repo side.** The source of truth is `deploy/ops-repo/` here: a workflow and two scripts. The workflow runs when
the App's bot opens an issue with the label. One script validates the body and answers one of:

| Verdict     | When, the first that holds                                                                       | What happens                                      |
| ----------- | ------------------------------------------------------------------------------------------------ | ------------------------------------------------- |
| `invalid`   | the body does not validate                                                                       | comment, label `invalid`, no pull request         |
| `merge`     | no file yet                                                                                      | pull request, squash merge, close the issue       |
| `unchanged` | the file already says this                                                                       | close the issue                                   |
| `merge`     | the issue is a veto                                                                              | as above                                          |
| `in_doubt`  | the file does not validate                                                                       | pull request left open, label `needs-owner`       |
| `stale`     | the file is a veto ("the veto stands"); or the issue's `changed_at` is not later than the file's | close the issue                                   |
| `merge`     | the file's own template                                                                          | as above                                          |
| `in_doubt`  | another template                                                                                 | pull request left open, `needs-owner`, both shown |

An approved issue over a file that does not validate says in its comment "check the file's history for a veto before
merging": that file may have been one.

The other script runs the verdict with `git` and `gh`. It keeps at most one open pull request per issuer, the latest
change. Changes are ordered by `changed_at`, then by issue number. An issue earlier than a waiting pull request of
its issuer is `stale`, and a pull request that merges or opens closes the issuer's earlier ones with their issues. A
veto closes them all. Two runs at once are covered by looking again after the pull request is created (step 12).

**Rebuild.** `invoicebot learned-links-load <dir>`, after the nightly dump (R-9.11) is restored. It inserts the
issuers the dump lacks, applies every file's veto (the veto is the owner's own answer and the database never lifts
one), and leaves any other existing row as it is, naming it when its file differs. A named row whose query or format
changed is learned again from the next receipt (D254). One on another base, or with another value kept as read, is
not (D254 leaves an approved link alone there): delete that row and run the command again to take the file's link.

## Known limits

- An issuer whose RUC starts with `10` (a natural person), or a link holding such a RUC, is not filed: database
  only.
- A link with a value kept as read that holds a run of exactly 8 digits (it can be a buyer's DNI, D233) or an `@`
  (a mail address) is not filed: database only. These and a person's RUC are also looked for percent-decoded (finish review, 2026-12-25). A DNI or a mail address in the path of the base or in a parameter's name is not detected: only a person's RUC is looked for there.
- A person's name or phone number in a value kept as read is not detected. It is filed when the same person is the
  buyer on both receipts that approve a link whose address carries it. Open for the owner (`05`, "Open
  (2026-12-25)"), to be answered before the deploy.
- A link with one proof is not filed. After a rebuild it is learned again from the issuer's next receipt.
- Proofs and last receipt that grow on an approved link are not filed: the file keeps those of the last change.
- An approved link that starts again as `worked` with another query keeps its old file until the new one is
  approved, which then waits as `needs-owner`.
- Rows approved before the deploy, or while GitHub is off, have no file until they change. A veto never changes
  again, so one pressed in that time is never filed: write its `rejected` file by hand, by pull request (the deploy
  guide shows it).
- A link whose file would pass the size limit (60,000 characters) is not filed.
- A link whose value is written in two ways from one receipt to the next (a short total: `118.5`, then `118.25`)
  changes format each time: a `needs-owner` pull request, closed by itself when the first form comes back.
- A link with an explicit `:443` in its base is followed (`qr_url.py`) and not filed.
- GitHub's answer 4xx other than 401 and 403 (422, 429) marks the outbox row `dead`: that change is not filed, and
  nothing sends it again before the link's next change. For a veto there is none: file it by hand as above. There
  is no resend command (the owner's answer, 2026-12-24).
- Learned link issues share the daily write budget (20) with the gap issues and can delay them by a day.
- `changed_at` is the start of the row's transaction, not the write. Two changes of one issuer whose transactions
  overlap can carry it in the other order; the later one is then closed as `stale` and the file waits for the next
  change. A veto is not affected: it merges whatever its time.
- A workflow run that fails leaves the issue open: re-run the job from the Actions tab.
- A `needs-owner` pull request can show a conflict when an earlier change of its issuer merged in the same seconds:
  re-run its job, which builds the branch again on the new `main`.
- An approved link's issue that arrives while a veto's pull request of its issuer is still open (its merge failed)
  is closed with "a veto of this issuer waits": merge the veto's pull request.
- The runner tells a pull request by its branch name only. One opened from a fork with a branch in the runner's
  form would count as waiting, and one titled as a veto would close that issuer's approved links unfiled. It
  cannot be merged by the runner (`--match-head-commit`). The ops repo has no outside collaborator.
- The `needs-owner` comment that shows both links is not cut to GitHub's comment limit (65,536 characters). Two
  files near the size limit would pass it, and the run would then fail on every try. A link read from a QR code
  is far shorter.
- A veto whose row holds a `last_receipt` the file's rules refuse is not filed (only logged). No read path writes
  such a value today.

## Threats

| Threat                                             | Control                                                                                                                                                                                                                                                                                                          |
| -------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A hostile QR link inside a learned template        | The file is data and nothing runs it. Both validators require a plain https host and path. A restored link is filled and fetched only through `qr_link`'s own checks (R-5.10).                                                                                                                                   |
| A token or a person's data in a value kept as read | Only approved links are filed: their kept values were equal on two receipts, so they are the issuer's constants or the buyer's own data. A natural person's RUC, a run of exactly 8 digits (a DNI) and an `@` are refused by both sides, also percent-encoded. A name or a phone is not detected (Known limits). |
| A forged issue by another account with repo access | The workflow runs only for the App's bot login (repo variable; unset means no run) and only on `opened`, so a later edit changes nothing. An account with write access could commit anyway.                                                                                                                      |
| Script injection through the issue                 | The body reaches Python through `env`; no `run:` block holds `${{`; no shell runs its text (argument lists only); the title is not read; branch, commit and titles are built from checked digits.                                                                                                                |
| A file that overwrites another issuer's            | The path is built from a checked 11-digit RUC equal to the marker's; the load command requires the file name to be that RUC.                                                                                                                                                                                     |
| The merged commit is not the judged one            | `gh pr merge --match-head-commit` with the commit the script made.                                                                                                                                                                                                                                               |
| A veto undone by a late issue or by a rebuild      | Over a vetoed file every other issue is `stale`; the load applies a file's veto over any row. Two gaps, both in Known limits and the guide: a veto that was never filed, and a vetoed file that no longer validates.                                                                                             |
| A flood of issues                                  | Only an approval, an approved link's change or a veto queues one, an approval needs two receipts SUNAT knows, the daily write budget caps them, and a run has a time limit.                                                                                                                                      |
| A stale or repeated message                        | `stale` and `unchanged`, ordered by `changed_at`.                                                                                                                                                                                                                                                                |
| A compromised bot                                  | At most it gets validated JSON merged under `learned_links/` of the ops repo. It can already change the database those files copy.                                                                                                                                                                               |

After a wipe the files are trusted: whoever can write to the ops repo decides what is restored. A new issuer's first
file merges with no doubt; that is D254's own open question (two crafted receipts approve a link), not a new one.

## Step 1: the decision and the spec lines `[inline: spec wording and a security decision]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/03-design.md`,
`docs/plan-qr-link-autolearn.md`.

- Take D255 and R-5.11 after checking they are still free here and in the sibling worktrees.
- `05-open-questions.md`: add row D255 with the Design and Known limits above (where the files live and why, the bot
  keeps "Issues only", which links are filed and why, the verdicts, the automatic merge and why it is acceptable,
  the veto is permanent in the files too). Say that a first file merging by itself inherits D254's open question on
  two crafted receipts. Delete the open bullet "the owner also wants a learned link as a repo file". In D254's row
  add that the link is also kept as a file (D255). In D255's row record the owner's three answers of 2026-12-24,
  each the plan's default, as decided and not as open: a link with one proof is not filed (its kept values can hold
  a receipt's token); a format-only change does not merge by itself, it waits as `needs-owner`; there is no command
  that files the rows approved before D255 or sends a lost one again.
- `02-requirements.md`, after R-5.10: **R-5.11 (S)** WHEN a learned link is approved, an approved link's template
  changes, or the owner vetoes an issuer's links, THE SYSTEM SHALL queue, in the same transaction, an issue in the
  ops repo holding the link's file (format, RUC, state, proofs, last receipt, time of the change, template), unless
  GitHub is off or the file's rules refuse it (a natural person's RUC, a port in the base, over the size limit). The
  database is the home; `invoicebot learned-links-load` restores missing rows
  and every veto from the files. This issue is not a gap issue, so R-11.12's list of fields does not apply: it
  carries the query values kept as read and the receipt number.
- `03-design.md` §13: one bullet "Learned link files (D255)" naming `github/learned_link_file.py`, the op
  `learned_link`, `deploy/ops-repo/` and `learned_links_load.py`.
- `plan-qr-link-autolearn.md`: answer 3 and the "Not in this plan" sentence point to this plan.

Test: `npx prettier --check specs/05-open-questions.md specs/02-requirements.md specs/03-design.md docs/plan-qr-link-autolearn.md`

## Step 2: the file's format in the bot `[worker]`

Files: `src/invoicebot/github/learned_link_file.py` (new), `tests/unit/test_github_learned_link_file.py` (new).

The module's one job: the learned link file and its issue text. It imports `LinkTemplate` and `is_learnable`
(`fetchers/link_template.py`), `has_person_ruc` (`gaps/privacy.py`) and `is_valid_ruc` (`ruc.py`). It never imports
`store` or `pipeline` (`.importlinter`, D117).

- Constants: `FORMAT_VERSION = 1`, `LEARNED_LINK_LABEL = "learned-link"`, `STATES = ("approved", "rejected")`,
  `MAX_FILE_CHARS = 60_000`, `MAX_PROOFS = 1_000_000`, `CHANGED_AT_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"`.
- `class LinkFile(BaseModel)`, `extra="forbid"`, frozen, strict, all seven keys required: `format` (only 1),
  `ruc: str` (`[0-9]{11}`, `is_valid_ruc`), `state` (one of `STATES`), `proofs: int` (0 to `MAX_PROOFS`),
  `last_receipt: str | None` (`[0-9A-Za-z-]{1,40}`), `changed_at: str`, `template: LinkTemplate | None`. Every
  pattern is checked with `re.fullmatch` (`$` alone accepts a trailing newline).
- Rules on the model, each raising `ValueError`:
  - `changed_at` fullmatches `[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z` and
    `datetime.strptime(changed_at, CHANGED_AT_FORMAT)` reads it;
  - `template` is None exactly when `state` is `rejected`;
  - `approved` has `proofs >= 1` and a `last_receipt`;
  - the base fullmatches `https://[A-Za-z0-9.-]+(/[!-~]*)?` and holds no `?`, `#` or backslash (`LinkTemplate` alone
    allows user info and a port);
  - `is_learnable(template)`;
  - a template read from JSON has exactly the keys `base` and `params`, and each parameter exactly `name`, `literal`
    and `fmt`;
  - `has_person_ruc(file_text(self))` is False;
  - `len(file_text(self)) <= MAX_FILE_CHARS` (non-ASCII values grow when escaped).
- `changed_at_text(moment: datetime) -> str`: `moment.astimezone(UTC).strftime(CHANGED_AT_FORMAT)`;
  `changed_at_moment(text: str) -> datetime`: the reverse, aware, UTC.
- `file_text(link: LinkFile) -> str`: `json.dumps(link.model_dump(mode="json"), sort_keys=True, indent=2)` plus
  `"\n"` (ASCII by default).
- `parse_file(text: str) -> LinkFile | None`: None when `text` is longer than `MAX_FILE_CHARS`, is not JSON, holds a
  duplicate key or `NaN`/`Infinity`, is nested too deep (`RecursionError`), holds a string that does not encode as
  UTF-8 (a lone surrogate) or fails the model.
- `render_link_issue(link: LinkFile) -> tuple[str, str]`: the title and body of the Design section.

Cases (RUC `20000000001`, base `https://portal.example.pe/doc`):

- the same link built twice gives the same text, which ends with one newline and has its keys sorted.
- `parse_file(file_text(link)) == link` for `approved` and for `rejected` (template None, proofs 0, no receipt).
- `changed_at_text` of `2026-12-24 17:20:00.5-05:00` is `2026-12-24T22:20:00.500000Z`, and `changed_at_moment`
  gives the same instant back.
- the title is `learned link 20000000001: approved`; the body's first line is the marker and its one `json` block is
  `file_text(link)`.
- RUC `10000000006`, and a literal parameter holding `10000000006`: `LinkFile(...)` raises.
- RUC `20000000002` (bad check digit): raises.
- state `worked`: raises.
- `rejected` with a template, and `approved` without one: raise.
- `changed_at` without the fraction, with `+00:00`, of month 13: raise.
- `last_receipt` ending in `"\n"`: raises.
- base with `user@`, with `:8443`, with a backslash: raise.
- a template without the serie, or without the number: raises.
- a `serie`, a `numero` and 18 literal parameters of 300 characters `"\U0001F600"` (64,800 characters once
  escaped): raises, and the same with 10 such literals does not.
- `parse_file` of a duplicate key, of `NaN`, of `"[" * 50000`, of a text over `MAX_FILE_CHARS`, of a literal written
  `"\ud800"`: None.

Test: `uv run pytest -q tests/unit/test_github_learned_link_file.py`

## Step 3: the transport opens a learned link's issue `[worker]`

Files: `src/invoicebot/github/transport.py`, `tests/unit/test_github_transport.py`.

- `_transport` accepts op `learned_link`, payload `{"op": "learned_link", "file": <file text>}`. The budget check
  stays first, one write. `parse_file(_payload_text(row.payload, "file"))`; None raises
  `PermanentSendError("github learned link file is invalid")` before any token or request.
- Extract from `_create_issue` a `_post_issue(client, token, title, body, labels) -> str` (the `html_url`, with
  today's `SendLater` when it is missing) and use it in both.
- `_create_link_issue(client, token, link) -> str`: `render_link_issue`, labels `[LEARNED_LINK_LABEL]` only (not the
  configured gap labels), returns the issue number. No search before the create and no `on_issue`: a repeated issue
  is closed by the workflow as `unchanged`.
- Docstring of `make_github_transport`: name the new write.

Cases:

- a valid row: one POST to `/repos/<repo>/issues` with that title, body and `labels == ["learned-link"]`; the number
  is returned; `on_issue` is not called.
- an invalid file text, and a payload without `file`: `PermanentSendError`, no request, no token asked.
- over the budget: `SendLater`, no request.
- the answer has no `html_url`: `SendLater`.
- the existing tests stay green.

Test: `uv run pytest -q tests/unit/test_github_transport.py`

## Step 4: the store gives the last receipt and the time, and restores a row `[worker]`

Files: `src/invoicebot/store/learned_links.py`, `tests/integration/test_store_learned_links.py`.

- `LearnedLinkRow` gets `last_receipt: str | None` and `updated_at: datetime` as its last fields; `GET_SQL` selects
  them. Its readers use field names, so no caller changes.
- `async def restore(conn, row: LearnedLinkRow) -> bool`: `INSERT INTO learned_links (ruc_emisor, template, state,
proofs, last_receipt, updated_at) VALUES (%s, %s::jsonb, %s, %s, %s, %s) ON CONFLICT (ruc_emisor) DO NOTHING`; True
  when it inserted. Does not commit.

Cases:

- `get` after two proofs returns the second receipt and the database's time of that proof; after a veto with nothing
  learned it returns None for the receipt.
- `restore` into no row: True, and `get` returns the row given (`approved`; then `rejected` with no template,
  proofs 0). The template is compared as parsed JSON: the database gives its text back with other spacing.
- `restore` over an existing row: False, the row unchanged.
- a restored `approved` row, then `record_proof` with another receipt and the same template: `NONE`, one more proof.
- a restored `rejected` row, then `record_proof`: `NONE`.
- a restored `approved` row, then `reject`: True, the row is `rejected`.

Test: `uv run pytest -q tests/integration/test_store_learned_links.py`

## Step 5: an approved or vetoed row is queued for the ops repo `[worker]`

Files: `src/invoicebot/pipeline/link_learning.py`, `tests/integration/test_pipeline_link_learning.py`.

- `mirror_repo(gaps: Gaps) -> str | None`: `gaps.github.repo` when `gaps.github.enabled`, else None.
- `record_found(conn, profiles, found, repo: str | None = None)` and
  `handle_press(conn, msg, owner_profile, repo: str | None = None)`: None means GitHub is off.
- `_mirror(conn, repo, ruc_emisor)`: returns when `repo` is None. Reads `learned_links.get`, builds a `LinkFile`
  (template from `LinkTemplate.model_validate_json`, None for `rejected`; `changed_at_text(row.updated_at)`) and
  calls `outbox.add(conn, "github", repo, {"op": "learned_link", "file": file_text(link)})`. On `ValidationError`
  it logs `learned link not mirrored` at warning with the error class only (no RUC) and queues nothing.
- `record_found` mirrors when `record_proof` answered `APPROVED`; `handle_press` when the owner's press made
  `reject` return True. `LEARNED`, `OTHER`, `NONE` and a link with no template queue nothing. The chat notices are
  as today.

Cases, `repo="owner/ops"`, each payload read back with `parse_file`:

- first proof: no `github` row.
- second receipt: one row, `to` the repo, state `approved`, 2 proofs, that receipt, `changed_at` equal to the row's
  `updated_at`.
- third receipt on the approved link, the same receipt again, a token link (`OTHER`), a link with no template: no
  new row.
- the approved link written another way (another format): one row, `approved`, the new template.
- another query on the approved link (it starts again as `worked`): no row.
- the owner's veto after a learn: `rejected`, template None, proofs and receipt kept.
- the veto with nothing learned: `rejected`, proofs 0, no receipt.
- a second veto, and a press by another profile: no row.
- issuer `10000000006`, approved: the database row and the chat notice exist, no `github` row.
- no `repo`: no `github` row (the existing tests, unchanged).
- the caller's transaction rolls back: neither the row nor the message remains.

Test: `uv run pytest -q tests/integration/test_pipeline_link_learning.py`

## Step 6: the fetch step passes the repo `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

`_prove_followed_link` calls `record_found(conn, inputs.cfg.profiles, found, mirror_repo(inputs.cfg.gaps))`.

Cases, beside the `qr_link` tests near line 3105:

- files from a followed link on its second receipt, GitHub enabled: one `github` row with op `learned_link`.
- the same with `gaps.github.enabled` false: none.
- an existing test that counts outbox rows and now sees this one: count by channel; drop no assertion.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py`

## Step 7: the veto press passes the repo `[worker]`

Files: `src/invoicebot/pipeline/intake.py`, `src/invoicebot/pipeline/intake_config.py`,
`tests/unit/test_intake_config.py`, `tests/integration/test_intake.py`.

`IntakeRoles` gets `mirror_repo: str | None = None` (documented as None when GitHub is off); `_handle_press` passes
`roles.mirror_repo` to `handle_link_press`; `intake_settings` sets `mirror_repo=mirror_repo(cfg.gaps)`.

Cases:

- `intake_settings` of the example config: `roles.mirror_repo` is its `gaps.github.repo`.
- the same with `gaps.github.enabled` false: None.
- the owner's `q<ruc>:no` press through `intake` with a `mirror_repo`: the row is `rejected` and one `github` row is
  queued.

Test: `uv run pytest -q tests/unit/test_intake_config.py tests/integration/test_intake.py`

## Step 8: rows are restored from a folder of files `[worker]`

Files: `src/invoicebot/learned_links_load.py` (new), `tests/integration/test_learned_links_load.py` (new).

- `read_link_files(folder: Path) -> tuple[list[LearnedLinkRow], list[str]]`: every `*.json` in name order. A file's
  name goes to the invalid list when it is a symlink or not a file, is over `MAX_FILE_CHARS` bytes (checked with
  `stat` before reading), is not UTF-8, fails `parse_file`, or its stem is not its `ruc`. Otherwise its row:
  `int(ruc)`, `template.model_dump_json()` or None, state, proofs, last receipt, `changed_at_moment(changed_at)`.
- `async def run_load(database_url: str, folder: Path, show: Callable[[str], None]) -> int`: reads with
  `asyncio.to_thread`, then, in one transaction, for every row: `restore`; when it did not insert, `get` the kept
  row and
  - the file is `rejected` and the row is not: `learned_links.reject` (the veto is applied);
  - else the states differ, or both are `approved` and the templates differ as parsed `LinkTemplate`s (never as
    text): the RUC is named;
  - else it was already there. A vetoed row's leftover template is not compared: the file of a veto has none.
- It shows `loaded: N`, `already there: M`, `vetoed from its file: V`, `invalid: K` followed by the file names, and,
  when there is one, `kept, not as in its file:` and those RUCs. A folder with no `*.json` shows
  `no learned link files in the folder`. Returns 1 for that and for any invalid file, else 0.

Cases:

- two files into an empty table: `loaded: 2`, both rows as the files say (`updated_at` included, templates compared
  as parsed), 0.
- a `rejected` file over a `rejected` row that still holds a template: `already there: 1`, nothing named.
- one issuer already there with another template: the row unchanged, `loaded: 1`, `already there: 0`, the RUC named
  under `kept, not as in its file:`, 0.
- a second run of the same folder: `loaded: 0`, `already there: 2`, nothing named.
- a `rejected` file over an `approved` row: the row is `rejected`, `vetoed from its file: 1`, 0; a second run:
  `already there`, `vetoed from its file: 0`.
- an `approved` file over a `rejected` row: the row stays `rejected`, the RUC is named, 0.
- an `approved` file over a `worked` row with the same template: the row stays `worked`, the RUC is named.
- beside one good file: bad JSON, a file named for another RUC, a `10000000006` file, an oversized file and a
  symlink: five names listed, the good row loaded, 1.
- an empty folder, and one holding only `notes.txt`: the message, 1.

Test: `uv run pytest -q tests/integration/test_learned_links_load.py`

## Step 9: the command `learned-links-load` `[worker]`

Files: `src/invoicebot/cli.py`, `README.md`, `tests/integration/test_learned_links_load.py`.

- `_add_load_parsers`: subparser `learned-links-load`, help "load learned links from the ops repo's files: missing
  rows and every veto (D255)", one positional `folder` (`type=Path`).
- `main` routes it to `_database_command`, which calls `_learned_links_load(parser, settings, args, show)`:
  `parser.error` when `DATABASE_URL` is not set or `folder` is not a folder, else
  `asyncio.run(run_load(settings.database_url, args.folder, show))`. The CLI only delegates.
- `README.md`: add the command to the command table (`tests/unit/test_docs.py` requires every subcommand).

Cases, through `cli.main` with a copy of `config/example.yaml`:

- a folder with one good file: 0, `loaded: 1`.
- a folder with one bad file: 1.
- a folder that does not exist: exit 2.
- `database_url=None`: exit 2.

Test: `uv run pytest -q tests/integration/test_learned_links_load.py tests/unit/test_docs.py`

## Step 10: the ops repo's rules script `[worker]`

Files: `deploy/ops-repo/scripts/learned_link_pr.py` (new), `tests/unit/test_learned_link_pr.py` (new),
`.github/workflows/ci.yml`.

Standard library only: it cannot import the bot. Its one job: read an issue body and decide; it runs nothing. The
test loads it by path as `tests/unit/test_check_fixtures.py` does, under the name `learned_link_pr`, and also sets
`sys.modules[spec.name] = module` before `exec_module` (a dataclass in a module loaded by path needs it). In `ci.yml` add `deploy/ops-repo` to the two
`ruff` commands. `mypy` does not check this folder (it is outside `src`); annotate every signature all the same.

- Constants, the bot's limits again: `FORMAT_VERSION`, `STATES`, `FORMATS` (the 13 `LinkFormat` values),
  `CHANGED_AT_FORMAT`, `MAX_FILE_CHARS = 60_000`, `MAX_PROOFS = 1_000_000`, `MAX_PARAMS = 20`,
  `MAX_NAME_CHARS = 80`, `MAX_VALUE_CHARS = 300` (base and literal), `MAX_BODY_CHARS = 65_536`.
- `canonical(link: dict[str, Any]) -> str`: sorted keys, 2 spaces, ASCII, final newline.
- `validate(text: str) -> dict[str, Any] | None`: every rule of step 2 and of `LinkTemplate`: exact keys at each
  level; `type(x) is int` for `format` and `proofs`; RUC check digit; every pattern with `re.fullmatch`; every
  string encodes as UTF-8; each parameter has exactly one of `literal` and `fmt`; `name` is 1 to 80 characters; no
  control character in `name`, `literal` or base; a `serie` parameter and a `numero` or `numero_8` one; and, on
  `canonical(link)` (not on the text as received, where a digit can hide as `\u0031`): at most `MAX_FILE_CHARS`
  and no person's RUC (copy the two patterns of `gaps/privacy.py`: any `10` plus 9 digits not after a digit, and
  the split form when its check digit is right).
- `read_body(body: str) -> dict[str, Any] | None`: None over `MAX_BODY_CHARS`. Turns CRLF into LF. Exactly one line
  is ` ```json ` and exactly one other line starts with three backticks: the later line that is just those.
  Exactly one line is `<!-- learned-link:<11 digits> -->`, and its RUC equals the file's. Then `validate`.
- `decide(body: str, existing: str | None) -> Decision`, pure. `Decision` is a frozen dataclass: `verdict`
  (`merge`, `unchanged`, `stale`, `in_doubt`, `invalid`), `ruc`, `state`, `changed_at`, `text` (`canonical` of the
  new file) and `comment`; the last five are None for `invalid`. The order is the Design table's, top to bottom.
  "The file already says this" is `existing == text`; "the file's own template" is equal `template` values.
- Comments are fixed sentences; the veto's `stale` says "the veto stands". `in_doubt` adds two `json` blocks, "in
  the file" and "in this issue", of the two `template` values, and the two `changed_at`. A file that does not
  validate is named, not copied, and the comment says "check the file's history for a veto before merging".
  `invalid` copies nothing from the issue.

Cases (file `approved`, 2 proofs, `changed_at` T1; T0 < T1 < T2):

- no file: `merge`, `text` is the body's file.
- the same file: `unchanged`.
- the same template at T2 with 3 proofs: `merge`; at T0: `stale`; at T1 with another receipt: `stale`.
- another `base`, another literal, another `fmt`, each at T2: `in_doubt`, and the comment holds both templates and
  both times; each at T0: `stale`.
- `rejected` at T2 and at T0 over the `approved` file: `merge`, `template` null.
- `approved` at T2 over a `rejected` file: `stale`, and the comment says the veto stands.
- `rejected` at T2 over a `rejected` file of T1: `merge`.
- an existing file that is not JSON, `approved` in the issue: `in_doubt`, and the comment tells to check the
  history for a veto; `rejected` in the issue: `merge`.
- body with no block, two blocks, no marker, a marker of another RUC, over the size limit, a bad file, state
  `worked`: `invalid`, `text` None, and the comment holds nothing of the body.
- a CRLF body: read as its LF form.
- a RUC like `../x` in the marker and the file: `invalid`.

Test: `uv run pytest -q tests/unit/test_learned_link_pr.py && uv run ruff check deploy/ops-repo && uv run ruff format --check deploy/ops-repo`

## Step 11: the two validators agree `[worker]`

Files: `tests/unit/test_learned_link_rules_parity.py` (new).

One table of named texts with the expected verdict, fed to the bot's `parse_file` and the script's `validate`; each
case asserts both. Where they disagree, fix the validator, not the table.

- accepted: `approved`; `rejected` with proofs 0 and no receipt; `rejected` with proofs 2; a literal parameter;
  `numero_8`; a non-ASCII literal.
- refused: not JSON; a list; an extra key; a missing key; a duplicate key; `format` 2, `true`, `1.0`; RUC of 10
  digits, bad check digit (`20000000002`), as a number, `10000000006`; a person's RUC inside a literal, plain and
  written with `\u0031\u0030` for its first digits; state `other` and `worked`; proofs -1, `true`, `"1"`, over the
  maximum; `approved` with proofs 0 or no receipt; a receipt with a space, and one ending in a newline; `changed_at`
  missing, without the fraction, with `+00:00`, of month 13, ending in a newline; `approved` with a null template;
  `rejected` with one; base `http`, with a query, a fragment, user info, a port, a backslash, a non-ASCII
  character, 301 characters; no serie; no number; a parameter with both, with neither, without the `literal` key,
  with an unknown `fmt`; 21 parameters; a name of 81 characters; a literal of 301; a control character in a
  literal; a literal written `"\ud800"`; a `serie`, a `numero` and 18 literals of 300 `\U0001F600` (the same with
  10 literals is in the accepted list); `NaN`; a text over `MAX_FILE_CHARS`; `"[" * 50000`.

And:

- the shared constants are equal; the script's `FORMATS` equals `{f.value for f in LinkFormat}`; both `STATES` are
  the store's `APPROVED` and `REJECTED`.
- for each accepted text, the script's `canonical(validate(text))` equals the bot's `file_text(parse_file(text))`.
- the body from `render_link_issue` gives `decide(body, None)`: `merge`, with `text == file_text(link)`.

Test: `uv run pytest -q tests/unit/test_learned_link_rules_parity.py`

## Step 12: the ops repo's runner `[inline: the commands of a merge that runs by itself]`

Files: `deploy/ops-repo/scripts/learned_link_run.py` (new), `tests/unit/test_learned_link_run.py` (new).

Standard library only. Its one job: carry out a verdict with `git` and `gh`. Python and not a shell block: every
command is an argument list, and the tests see each one. It imports `learned_link_pr` from its own folder (the
workflow runs it as a file, so that folder is on the path; the test loads `learned_link_pr` first, as step 10 does,
so the import finds it in `sys.modules`). What happened is in the comments it leaves; the run's log holds only
the commands that failed.

- Constants: `MERGE_TRIES = 3`, `RETRY_WAIT_S = 10`, `OWNER_LABEL = "needs-owner"`, `INVALID_LABEL = "invalid"`,
  `GIT_AUTHOR = ("github-actions[bot]", "41898282+github-actions[bot]@users.noreply.github.com")` (a runner has no
  git identity, so every commit passes both as `-c user.name=` and `-c user.email=`).
- `Run = Callable[[list[str]], subprocess.CompletedProcess[str]]`: never a shell, output captured, no exception on
  a non-zero exit.
- `run_command(args: list[str]) -> subprocess.CompletedProcess[str]`: the `Run` that `main` passes, a wrapper of
  `subprocess.run`: the file's one `# noqa: S603`, with its reason on the line (argument lists of fixed words and
  checked digits). On a non-zero exit it writes one line to stderr with `sys.stderr.write` (lint bans `print`
  here): the command's first three words, the exit code and the command's own stderr. The issue body is never an
  argument, so it is never in that line.
- `branch_of(decision, issue) -> str`: `learned-link/<ruc>/<the 20 digits of changed_at>-<issue>`.
- `issuer_pulls(run, ruc) -> list[Pull] | None`:
  `gh pr list --state open --limit 200 --json number,headRefName,title`, kept when the branch fullmatches
  `learned-link/<ruc>/([0-9]{20})-([0-9]+)`. A `Pull` (frozen dataclass) is the number, the branch, the issue
  ending the branch, `order = (digits, issue as int)` and `veto` (the title is exactly
  `learned link <ruc>: rejected`). This issue's own pull request is left out. None when the command fails.
- `handle(body: str, issue: int, repo: Path, run: Run, sleep: Callable[[float], None]) -> int`. An `invalid` body
  is known before any `git`: comment on the issue, add `INVALID_LABEL`, return 0 (1 when either failed). Otherwise up to `MERGE_TRIES`
  tries. A try that fails calls `sleep(RETRY_WAIT_S)` and the next one starts at point 1. A command that exits
  non-zero fails the try at once, before any merge, unless the point says it is ignored. "Earlier" and "later"
  compare `order` with this issue's `(digits, issue)`. `handle` stays inside the lint limits (complexity 10, six
  arguments) by being split: `attempt(job) -> int | None` is one try (None: it failed), `settle(job, comment)`,
  `close_pull(job, pull)` and `give_up(job)`, where `Job` is a frozen dataclass of the decision's inputs, the
  issue, the repo folder, `run` and `sleep`.
  1. `git fetch origin main`, keep `git rev-parse origin/main`,
     `git checkout --force --no-track -B <branch> origin/main`, `git clean -fdq -- learned_links` (a try that
     failed between the write and the commit leaves its file there, and it would read as `unchanged`), read
     `learned_links/<ruc>.json` if it is there (`encoding="utf-8", errors="replace"`, so a file that is not UTF-8
     is one that does not validate), `decide`.
  2. `unchanged` or `stale`: settle (below).
  3. Not a veto: `issuer_pulls`. A veto's pull request among them: settle, with the comment "a veto of this
     issuer waits in a pull request". A later one: settle, with the comment "a later change of this issuer waits
     in a pull request".
  4. Create `learned_links/` when it is missing, write the file, `git add learned_links/<ruc>.json`, commit with
     the title `learned link <ruc>: <state>`, `git push --force origin HEAD:refs/heads/<branch>`, keep
     `git rev-parse HEAD`. Then `gh pr list --state open --head <branch> --json number`. Empty:
     `gh pr create --base main --head <branch> --title "learned link <ruc>: <state>" --body "Closes #<issue>"`
     (`--no-track` and `--head` keep `gh` from reading the head off a branch that tracks `main`), and the pull
     request's number is the digits after the last `/` of what it prints; no digits there fails the try. Not
     empty: the number is the listed one, and the push went over an open pull request. Every later command on
     this pull request names it by number, never by branch.
  5. Not a veto, look again, since two runs at once can both pass point 3: `issuer_pulls`; a veto's or a later
     one: settle with point 3's comment. For `in_doubt` also `git fetch origin main` and
     `git diff --quiet <the commit kept in point 1> origin/main -- learned_links/<ruc>.json`: anything but 0 (the
     file changed meanwhile) fails the try.
  6. `in_doubt`: `gh pr edit <number> --add-label needs-owner` (every time, also when an earlier try created the
     pull request), `gh pr comment <number> --body <text>` and `gh issue comment <issue> --body <text>`, close the
     issuer's earlier pull requests; return 0.
  7. `merge`: when the push went over an open pull request, `sleep(RETRY_WAIT_S)` first: GitHub may not have moved
     its head yet, and the merge would refuse the new commit. Then
     `gh pr merge <number> --squash --delete-branch --match-head-commit <the commit of point 4>`; non-zero fails
     the try. After a merge no new try starts. `gh issue comment`, `gh issue close <issue>`, then `issuer_pulls`
     again and close the earlier ones, for a veto every one; each is attempted once. Return 0, or 1 with no label
     and no failure comment when the comment, the issue close or the listing failed: a re-run of the job decides
     `unchanged` and settles the rest.
  - Settle: close this issue's own pull request (`gh pr close <branch> --delete-branch`, non-zero ignored: there
    may be none). For `unchanged`, also close the issuer's earlier pull requests, for a veto every one: an earlier
    try may have merged and stopped before closing them. Comment on the issue, close it, return 0.
  - Closing another pull request: `gh pr close <number> --delete-branch --comment "superseded by #<issue>"` and
    `gh issue close <its issue> --comment "superseded by #<issue>"`; non-zero ignored (another run may have closed
    it). A run that is not a veto never closes a veto's pull request (`Pull.veto`): the veto is the owner's own
    answer, and its time can be the earlier one (Known limits).
  - After the last failed try (`give_up`): first point 1 once more; `unchanged` settles and returns 0 (the third
    merge can exit non-zero although it merged). Otherwise look for the own pull request with point 4's listing
    (none when it is empty or fails), add `OWNER_LABEL` to it, comment on it and on the issue; the label and both
    comments are each attempted, non-zero ignored. For a `merge` verdict with its pull request open the comment is
    "nothing is in doubt: the merge failed. Re-run the job, or merge this pull request. Do not close it". In every
    other case (`in_doubt`, no verdict because the fetch failed, no pull request) it is "the run failed before
    this change was filed. Re-run the job". Return 1.
- `main() -> int`: `ISSUE_BODY` and `ISSUE_NUMBER` from the environment; returns 2, running nothing, when the
  number is not 1 to 12 digits; else `handle` with the current folder, `run_command` and `time.sleep`.

Cases, with a fake `run` that records every argument list and answers from a script. The repo folder is a
`tmp_path`; on each `git checkout` the fake puts `learned_links/<ruc>.json` there as that try's scripted `main` has
it (a text, or no file), so a second try reads what a real checkout would give and not the file the first try wrote:

- an invalid body: one issue comment and the `invalid` label; no `git` command; 0.
- no file: fetch, checkout of `learned-link/20000000001/<digits>-7` with `--force --no-track`, the clean, add, a
  commit carrying both `-c user.` values, the forced push to that branch, `pr create` with `--head` that branch,
  the title and `Closes #7`, `pr merge 9 --squash --delete-branch --match-head-commit <the rev-parse answer>`
  (`pr create` printed a URL ending in `/pull/9`), the issue commented and closed; 0; no `needs-owner`; `sleep`
  never called.
- `pr create` prints no number: no `pr merge` in that try.
- `unchanged`, and `stale`: no push, no `pr create`, no `pr merge`; the issue commented and closed.
- `unchanged` for an approved link closes the issuer's earlier pull request and leaves a later one; for a veto it
  closes both.
- `in_doubt`: push, `pr create`, `pr edit 9 --add-label needs-owner`, a comment on both; no `pr merge`.
- `in_doubt` when the branch's pull request is already open: no second `pr create`; the label is still added.
- an open pull request of this issuer with later digits: no push, no merge; the issue is closed with that comment.
  One of another issuer with later digits, and a branch `learned-link/20000000001/x`: ignored.
- an open pull request of this issuer with earlier digits, issue 5: after the merge, `pr close` on it with
  `--delete-branch` and issue 5 closed.
- an approved link while a veto's pull request of this issuer is open, with earlier digits, and again with later
  ones: no push, no `pr merge`, no `pr close` on the veto's; the issue closed with "a veto of this issuer waits".
- an approved link whose listing after the merge shows a veto's pull request with earlier digits: it is not
  closed.
- the same number of digits and a later issue number: it counts as later.
- `in_doubt`, and the second listing shows a later pull request the first did not: the own one is closed, the
  issue closed with the "later change" comment, no label; 0.
- `merge`, and the second listing shows a later pull request the first did not: the own one is closed, the issue
  closed with the "later change" comment, no `pr merge`; 0.
- `in_doubt`, and the second listing shows an earlier one the first did not: that one and its issue are closed, the
  own one stays and gets the label.
- `in_doubt`, and `git diff --quiet` answers 1 after the push: no label in that try; the next try's `main` holds
  a later file, so it decides `stale`: the own pull request closed, the issue closed; 0.
- a veto while pull requests of the issuer with later and with earlier digits are open: merged without listing
  first, and both are closed with their issues after the merge.
- a veto whose merge fails once because `main` moved: the second try merges; 0.
- the merge fails once: a second fetch and decision, no second `pr create`, a second `pr merge`; `sleep` called
  twice with 10 (after the failed try, and before the merge of a push over an open pull request); 0.
- a re-run with the branch pushed and its pull request open, verdict `merge`: no `pr create`, one `sleep`, one
  `pr merge`; 0.
- `gh pr merge` answers non-zero although it merged, and the second try's `main` holds this file, so it decides
  `unchanged`: the own pull request closed, the issuer's earlier one closed with its issue, the issue closed, one
  `pr merge` in all; 0.
- the merge fails three times: exactly three `pr merge`, the label `needs-owner`, the comment says nothing is in
  doubt and not to close it; 1.
- the third `pr merge` answers non-zero although it merged (the look after the last try finds this file on
  `main`): settled, no `needs-owner`, no failure comment; 0.
- the listing after a merge fails: 1, no `needs-owner`, no failure comment, no further `pr merge`.
- the issue comment after a merge fails: the issue close and the closings are still attempted; 1.
- `git fetch` fails every time: no push, no `pr create`, no `pr merge`; three tries; the issue's comment is "the
  run failed before this change was filed"; 1.
- `in_doubt` whose label command fails three times: that same comment, not the "nothing is in doubt" one; 1.
- `gh pr list` fails at point 3: no push, no `pr merge` in that try.
- `gh pr list` fails at point 5: no `pr merge` and no label in that try.
- `git push` fails: no `pr create`, no `pr merge` in that try.
- `pr create` fails: no `pr merge` in that try.
- one parametrized test over a script of each verdict (`merge`, `unchanged`, `stale`, `in_doubt`, `invalid`):
  `pr merge` is among the commands only for `merge`.
- `run_command` on `git rev-parse --verify no-such-ref` in an empty repo: non-zero, and stderr holds
  `git rev-parse --verify`, the exit code and git's message. On a command that succeeds: nothing on stderr.
- `main` with `ISSUE_NUMBER="7; rm"`: 2, no command.
- with real `git` (a bare `origin` with a `main`, a clone, `GIT_CONFIG_GLOBAL` set to an empty file and
  `GIT_CONFIG_NOSYSTEM=1`, `gh` answered by the recorder): after the no-file case the bare repo has the branch, one
  commit over `main` by `github-actions[bot]`, changing only `learned_links/20000000001.json`, and
  `learned_links/` did not exist before it.
- with real `git`, `git commit` fails on the first try (the recorder answers 1 for it and runs nothing): the
  second try still commits and pushes, and reaches `pr merge`; it does not answer `unchanged`.

Test: `uv run pytest -q tests/unit/test_learned_link_run.py && uv run ruff check deploy/ops-repo && uv run ruff format --check deploy/ops-repo`

## Step 13: the ops repo's workflow `[inline: a workflow that merges by itself]`

Files: `deploy/ops-repo/.github/workflows/learned-link.yml` (new), `tests/unit/test_ops_repo_workflow.py` (new).

- `on: issues: types: [opened]`. No other trigger.
- `permissions:` exactly `contents: write`, `pull-requests: write`, `issues: write`.
- One job, `runs-on: ubuntu-latest`, `timeout-minutes: 10`, and this `if`, on one line:

  ```yaml
  if: contains(github.event.issue.labels.*.name, 'learned-link') && github.event.issue.user.login == vars.LEARNED_LINK_BOT
  ```

- No `concurrency` group: GitHub keeps only one pending run per group and would drop issues. The runner's tries are
  what lets two issues run at once.
- Steps: `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1` (the pin of `ci.yml`), then one step,
  `run: python3 -E -s scripts/learned_link_run.py`, with `env:` `GH_TOKEN: ${{ github.token }}`,
  `ISSUE_BODY: ${{ github.event.issue.body }}`, `ISSUE_NUMBER: ${{ github.event.issue.number }}`.

Cases (the YAML loaded with `yaml.safe_load`; `on` loads as the key `True`):

- the trigger is exactly `issues` / `opened`, and the text has no `pull_request_target`.
- the permissions are exactly those three.
- the job's `if` equals, character for character, the line above built with `LEARNED_LINK_LABEL`.
- every `uses:` ends with `@` and 40 hex characters.
- there is one `run:`, exactly that command, and it holds no `${{`; `ISSUE_BODY` is
  `${{ github.event.issue.body }}`.

Test: `uv run pytest -q tests/unit/test_ops_repo_workflow.py`

## Step 14: the platform map, the deploy guide and the lint command `[inline: docs]`

Files: `docs/platform-map.md`, `deploy/README.md`, `CLAUDE.md`.

- `platform-map.md`: under "An unknown QR link (D254)" and in §4, the new sink: the ops repo's
  `learned_links/<ruc>.json`, written by the ops repo's workflow from the bot's issue, read back only by
  `learned-links-load`.
- `deploy/README.md`, "Install the ops repo workflow": copy `deploy/ops-repo/` to the ops repo's root by pull
  request (again after any change here), the three labels, the variable `LEARNED_LINK_BOT` (its value is what
  `gh api repos/<ops repo>/issues/<a gap issue's number> --jq .user.login` prints, ending in `[bot]`; the name
  `gh issue list` shows is another one, and a wrong value skips every issue without a sign), "Allow GitHub Actions
  to create and approve pull requests", squash merge allowed.
- `deploy/README.md`, what the labels ask. `needs-owner` has three reasons, and the pull request's comment says
  which. (1) An issuer's link changed: the bot already uses the new one, and the pull request only decides what the
  copy says. Merge to file the new link; close it, and its issue, to keep the old one in the file. There is at most
  one per issuer. When the comment says the old file does not validate, look at the file's history first: if it
  was a veto, close. (2) A merge failed with nothing in doubt: re-run the job or merge. (3) The run
  failed before the change was filed (the comment is on the issue when there is no pull request): re-run the job;
  the run's log names the command that failed and why. Never close a pull request whose title ends in `rejected`:
  that is the owner's veto, and while it is open every approved link of its issuer is closed unfiled, so merge it.
  A `needs-owner` pull request that shows a conflict: re-run its job. `invalid`: the bot sent something the rules
  refuse; the comment copies nothing, so read the issue's body against `scripts/learned_link_pr.py`. A veto is
  final in the files: to lift one, delete the file and the row by hand.
- `deploy/README.md`, "A veto that was not filed" (pressed before the deploy or while GitHub was off, or its issue
  was lost): write `learned_links/<ruc>.json` by hand, by pull request, with `state` `rejected`, `template` null,
  `proofs` 0, `last_receipt` null, `format` 1 and `changed_at` now in the file's form; show the full text.
- `deploy/README.md`, "Rebuild the learned links": restore the nightly dump first; then, before the next receipt,
  clone the ops repo, `podman cp <clone>/learned_links invoicebot-live-app-1:/tmp/learned_links`,
  `podman exec invoicebot-live-app-1 invoicebot learned-links-load /tmp/learned_links`; read the counts. An issuer
  under `kept, not as in its file` whose query or format changed needs nothing (it is learned again). For one on
  another base or with another kept value, delete its row and run the command again. Delete the copy and the
  clone.
- `CLAUDE.md`, Commands: add `deploy/ops-repo` to the two `ruff` paths.

Test: `npx prettier --check docs/platform-map.md deploy/README.md CLAUDE.md && uv run pytest -q tests/unit/test_docs.py`

## Changed by the finish review (2026-12-25)

Full tier, `py-code-reviewer` and `py-security-auditor`: 0 Critical, 0 High.

- Both validators refuse a value kept as read that, percent-decoded, holds a run of exactly 8 digits or an `@`. A person's RUC is also looked for in the percent-decoded base, names and values. Before, a buyer's DNI or mail address
  equal on two receipts could be filed, and `%31%30…` hid a person's RUC.
- The parity table has the split form of a person's RUC, the delete character and the new rule's cases. The
  runner has tests for an issue that does not close after a merge, the earlier pull request closed after a third
  merge that merged, a `stale` issue that closes nothing else, and a file on `main` that is not UTF-8 or has
  other line ends.
- The deploy guide says never to delete a `rejected` row named under `kept, not as in its file`, and removes a
  leftover folder before the copy.
- R-5.11 says "written another way" where it said "template changes": a change of query files nothing until it is
  approved again.
- Not changed, now in Known limits: a name or a phone in a kept value (open for the owner), a pull request from a
  fork, the size of the `needs-owner` comment, a veto whose `last_receipt` breaks the rules.

## Finish

- Checks: each step's test command, `uv run ruff check src tests scripts migrations deploy/ops-repo`,
  `uv run ruff format --check src tests scripts migrations deploy/ops-repo`, `uv run mypy src`,
  `uv run lint-imports`, `uv run python scripts/check_fixtures.py`. The full suite runs in CI only (owner,
  2026-12-14).
- Review: full tier (an outbound write, untrusted input, a workflow that merges by itself): `py-code-reviewer` and
  `py-security-auditor`, Opus, high, on the whole diff. Points for the auditor: every row of Threats; can any issue
  body make a script write outside `learned_links/` or reach a shell; can the two validators differ; can a value
  the bot files hold a person's RUC or a secret; can the merge path take a file the verdict did not see; can any
  order of issues lift a veto.

## After merge (host steps)

Done by the session operator, not a worker. The ops repo is `gaps.github.repo` of the live config. The workflow goes
in before the bot: an issue opened before it exists never runs.

1. In the ops repo, a pull request with the files of `deploy/ops-repo/` at its root; merge it.
2. `gh label create <name> --force -R <ops repo>` for `learned-link`, `needs-owner` and `invalid` (`invalid` is
   already one of GitHub's default labels there).
3. Turn on "Allow GitHub Actions to create and approve pull requests" (off on 2026-12-24). Check that squash merge
   is still allowed (it was). The repo's plan has no branch protection, so nothing else holds a merge.
4. Rehearse with a synthetic RUC: set the variable `LEARNED_LINK_BOT` to your own login and open issues by hand with
   the label: a new file (merged, issue closed), the same body (closed as unchanged), the same link with an earlier
   `changed_at` (closed as stale), another template (`needs-owner` pull request with both), a third template with a
   later time (a new pull request, the first one closed with its issue), a veto (merged, the open pull request
   closed), an approved link after it (closed, "the veto stands"), a broken body (`invalid`). Remove the synthetic
   file.
5. Set `LEARNED_LINK_BOT` to the App's bot login: what
   `gh api repos/<ops repo>/issues/<a gap issue's number> --jq .user.login` prints.
6. `git log <live tag>..origin/main`: a deploy must add only this plan's PR, otherwise tell the owner the list first.
   Deploy and read the journal for a clean start.
7. Count the rows of the live `learned_links` (read only). An approved or vetoed row from before the deploy has no
   file: tell the owner.
8. Live proof: the second receipt of an issuer whose link was learned gives an issue, a merged pull request and
   `learned_links/<ruc>.json`, and the issue closes. One receipt alone gives no issue.
9. Rebuild rehearsal, against a scratch database only, never the live one: create `invoicebot_drill` on the dev
   Postgres, `uv run alembic upgrade head` and `uv run invoicebot learned-links-load <clone>/learned_links` with
   `DATABASE_URL` set to it and `CONFIG_PATH=config/example.yaml`. Compare `ruc_emisor, state, proofs, last_receipt,
template` with a read of the live table. Expected differences only: the Known limits, and no template on a
   rejected row. Drop the scratch database and the clone.
