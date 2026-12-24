# Learned links are also kept as files in the ops repo (D255)

Owner, 2026-12-24: every learned link (D254, table `learned_links`) is also kept as a file in a repo, arriving by an
issue and a pull request that merges by itself when nothing is in doubt, so a lost or corrupted database can be
rebuilt from the files. The database stays the home (D254, answer 3); the files are the copy to rebuild from.

The worker is off (owner, 2026-12-22): every step runs in the main session, `Route: inline:worker unavailable` for
the `[worker]` ones.

No migration, no new dependency, no new config key.

## Design

**Where the files live.** The private ops repo, one file per issuer, `learned_links/<ruc>.json`. This repo is public
and CI refuses a real RUC in it (D47). The bot's App is already installed on the ops repo and keeps "Issues only"
(D45): the process that reads untrusted photos gets write access to no repo, least of all the one that builds it. A
workflow in the ops repo does the writing, from typed text it validates again. This is what makes the automatic
merge acceptable.

**The file.** JSON, so the workflow needs only the Python standard library. Sorted keys, 2 spaces, ASCII, one
trailing newline:

```json
{
  "format": 1,
  "last_receipt": "01-F001-118",
  "proofs": 1,
  "ruc": "20000000001",
  "state": "worked",
  "template": {
    "base": "https://portal.example.pe/doc",
    "params": [{ "fmt": "serie", "literal": null, "name": "s" }]
  }
}
```

`template` is null exactly when `state` is `rejected`. A vetoed row may still hold a template in the database (the
veto does not clear it); nothing reads it, so the file drops it.

**Bot side.** A change of a row's state or template (first learn, approval, a replaced or reformatted template, the
veto) queues one outbox row, channel `github`, op `learned_link`, in the same transaction. It is a new op and not
`create_issue`: that one is bound to a gap (fingerprint, `IssueFields`, the gap row's callback, the `gap` label
search). The issue has the label `learned-link`, the title `learned link <ruc>: <state>` and this body:

````text
<!-- learned-link:<ruc> -->

```json
<the file>
```
````

The write counts in the daily budget (D117). A row over it is put back for an hour without counting an attempt, so it
waits for the next local day and is never dropped. Rows can therefore arrive out of order, which the workflow's
"stale" answer covers.

**Ops repo side.** The source of truth is `deploy/ops-repo/` here: a workflow and one script. The workflow runs when
the App's bot opens an issue with the label. The script validates the body and answers one of:

| Verdict     | When                                                                                        | What the workflow does                                            |
| ----------- | ------------------------------------------------------------------------------------------- | ----------------------------------------------------------------- |
| `merge`     | no file yet; or the change to `rejected`; or the same template with a newer state or proofs | pull request, squash merge, close the issue                       |
| `unchanged` | the file already says this                                                                  | close the issue                                                   |
| `stale`     | same template, the file has a later state or more proofs                                    | close the issue                                                   |
| `in_doubt`  | another template; a rejected file and a link that is not; a file that does not validate     | pull request left open, label `needs-owner`, both templates shown |
| `invalid`   | the body does not validate                                                                  | comment, label `invalid`, no pull request                         |

**Rebuild.** `invoicebot learned-links-load <dir>` inserts the rows that are missing and leaves existing rows as
they are. A restored `worked` link still needs its second proof; a `rejected` one stays vetoed. The nightly dump
(R-9.11) is restored first; the files add what is newer than it.

## Known limits

- An issuer whose RUC starts with `10` (a natural person), or a link holding such a RUC, is not mirrored: database
  only.
- Proofs and last receipt that grow on an approved link are not mirrored: the file keeps those of the last change.
- Rows learned before the deploy, or while GitHub is off, have no file until they change.
- A link whose value is written in two ways from one receipt to the next (a short total: `118.5`, then `118.25`)
  changes format each time and leaves a `needs-owner` pull request each time.
- A workflow run that fails leaves the issue open: re-run the job from the Actions tab.
- A file that says `rejected` does not veto a row that already exists; the load command names such issuers.

## Threats

| Threat                                             | Control                                                                                                                                                                                              |
| -------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A hostile QR link inside a learned template        | The file is data and nothing runs it. Both validators require a plain https host and path. A restored link is filled and fetched only through `qr_link`'s own checks (R-5.10). The veto is mirrored. |
| A forged issue by another account with repo access | The workflow runs only for the App's bot login (repo variable; unset means no run) and only on `opened`, so a later edit changes nothing. An account with write access could commit anyway.          |
| Script injection through the issue                 | The body reaches the script through `env`; no `run:` block holds `${{`; the title is not read; commit and pull request titles are built from checked digits and a state name.                        |
| A file that overwrites another issuer's            | The path is built from a checked 11-digit RUC equal to the marker's; the load command requires the file name to be that RUC and never changes a row.                                                 |
| A flood of issues                                  | Only a change of state or template queues one, each needs a receipt SUNAT knows, the daily write budget caps them, and a run has a time limit.                                                       |
| A stale or repeated message                        | `stale` and `unchanged`.                                                                                                                                                                             |
| A compromised bot                                  | At most it gets validated JSON merged under `learned_links/` of the ops repo. It can already change the database those files copy.                                                                   |

After a wipe the files are trusted: whoever can write to the ops repo decides what is restored.

## Step 1: the decision and the spec lines `[inline: spec wording and a security decision]`

Files: `specs/05-open-questions.md`, `specs/02-requirements.md`, `specs/03-design.md`,
`docs/plan-qr-link-autolearn.md`.

- Take D255 and R-5.11 after checking they are still free here and in the sibling worktrees.
- `05-open-questions.md`: add row D255 with the Design and Known limits above (where the files live and why, the bot
  keeps "Issues only", the verdicts, the automatic merge and why it is acceptable). Delete the open bullet "the owner
  also wants a learned link as a repo file". In D254's row add that the link is also kept as a file (D255). Under
  "Open (2026-12-24)" add, each with its default: merge a format-only change by itself (no); apply a file's veto to an
  existing row on load (no, only name it); a command that mirrors the rows learned before D255 (no); the query values
  kept as read and the receipt number go to the private ops repo (yes).
- `02-requirements.md`, after R-5.10: **R-5.11 (S)** WHEN a learned link's state or template changes, THE SYSTEM
  SHALL queue, in the same transaction, an issue in the ops repo holding the link's file (format, RUC, state, proofs,
  last receipt, template), unless it holds a natural person's RUC. The database is the home;
  `invoicebot learned-links-load` restores missing rows from the files. This issue is not a gap issue, so R-11.12's
  list of fields does not apply: it carries the query values kept as read and the receipt number.
- `03-design.md` §13: one bullet "Learned link files (D255)" naming `github/learned_link_file.py`, the op
  `learned_link`, `deploy/ops-repo/` and `learned_links_load.py`.
- `plan-qr-link-autolearn.md`: answer 3 and the "Not in this plan" sentence point to this plan.

Test: `npx prettier --check specs/05-open-questions.md specs/02-requirements.md specs/03-design.md docs/plan-qr-link-autolearn.md`

## Step 2: the file's format in the bot `[worker]`

Files: `src/invoicebot/github/learned_link_file.py` (new), `tests/unit/test_github_learned_link_file.py` (new).

The module's one job: the learned link file and its issue text. It imports `LinkTemplate` and `is_learnable`
(`fetchers/link_template.py`), `has_person_ruc` (`gaps/privacy.py`) and `is_valid_ruc` (`ruc.py`). It never imports
`store` or `pipeline` (`.importlinter`, D117).

- Constants: `FORMAT_VERSION = 1`, `LEARNED_LINK_LABEL = "learned-link"`, `STATES = ("worked", "approved",
"rejected")`, `MAX_FILE_CHARS = 60_000`, `MAX_PROOFS = 1_000_000`.
- `class LinkFile(BaseModel)`, `extra="forbid"`, frozen, strict, all six keys required: `format` (only 1), `ruc: str`
  (`^[0-9]{11}$`, `is_valid_ruc`), `state` (one of `STATES`), `proofs: int` (0 to `MAX_PROOFS`),
  `last_receipt: str | None` (`^[0-9A-Za-z-]{1,40}$`), `template: LinkTemplate | None`.
- Rules on the model, each raising `ValueError`:
  - `template` is None exactly when `state` is `rejected`;
  - a state other than `rejected` has `proofs >= 1` and a `last_receipt`;
  - the base fullmatches `https://[A-Za-z0-9.-]+(/[!-~]*)?` and holds no `?`, `#` or backslash (`LinkTemplate` alone
    allows user info and a port);
  - `is_learnable(template)`;
  - a template read from JSON has exactly the keys `base` and `params`, and each parameter exactly `name`, `literal`
    and `fmt`;
  - `has_person_ruc(file_text(self))` is False.
- `file_text(link: LinkFile) -> str`: `json.dumps(link.model_dump(mode="json"), sort_keys=True, indent=2)` plus
  `"\n"` (ASCII by default).
- `parse_file(text: str) -> LinkFile | None`: None when `text` is longer than `MAX_FILE_CHARS`, is not JSON, holds a
  duplicate key or `NaN`/`Infinity`, is nested too deep (`RecursionError`) or fails the model.
- `render_link_issue(link: LinkFile) -> tuple[str, str]`: the title and body of the Design section.

Cases (RUC `20000000001`, base `https://portal.example.pe/doc`):

- the same link built twice gives the same text, which ends with one newline and has its keys sorted.
- `parse_file(file_text(link)) == link` for `worked`, `approved` and `rejected` (template None, proofs 0, no
  receipt).
- the title is `learned link 20000000001: worked`; the body's first line is the marker and its one `json` block is
  `file_text(link)`.
- RUC `10000000006`, and a literal parameter holding `10000000006`: `LinkFile(...)` raises.
- RUC `20000000002` (bad check digit): raises.
- `rejected` with a template, and `worked` without one: raise.
- base with `user@`, with `:8443`, with a backslash: raise.
- a template without the serie, or without the number: raises.
- `parse_file` of a duplicate key, of `NaN`, of `"[" * 50000`, of a text over `MAX_FILE_CHARS`: None.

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

## Step 4: the store gives the last receipt and restores a row `[worker]`

Files: `src/invoicebot/store/learned_links.py`, `tests/integration/test_store_learned_links.py`.

- `LearnedLinkRow` gets `last_receipt: str | None` as its last field; `GET_SQL` selects it. Its readers use field
  names, so no caller changes.
- `async def restore(conn, row: LearnedLinkRow) -> bool`: `INSERT INTO learned_links (ruc_emisor, template, state,
proofs, last_receipt) VALUES (%s, %s::jsonb, %s, %s, %s) ON CONFLICT (ruc_emisor) DO NOTHING`; True when it
  inserted. Does not commit.

Cases:

- `get` after two proofs returns the second receipt; after a veto with nothing learned it returns None for it.
- `restore` into no row: True, and `get` returns a row equal to the one given (`approved`; then `rejected` with no
  template, proofs 0).
- `restore` over an existing row: False, the row unchanged.
- a restored `worked` row, then `record_proof` with another receipt and the same template: `APPROVED`.
- a restored `rejected` row, then `record_proof`: `NONE`.

Test: `uv run pytest -q tests/integration/test_store_learned_links.py`

## Step 5: a changed row is queued for the ops repo `[worker]`

Files: `src/invoicebot/pipeline/link_learning.py`, `tests/integration/test_pipeline_link_learning.py`.

- `mirror_repo(gaps: Gaps) -> str | None`: `gaps.github.repo` when `gaps.github.enabled`, else None.
- `record_found(conn, profiles, found, repo: str | None = None)` and
  `handle_press(conn, msg, owner_profile, repo: str | None = None)`: None means GitHub is off.
- `_mirror(conn, repo, ruc_emisor)`: returns when `repo` is None. Reads `learned_links.get`, builds a `LinkFile`
  (template from `LinkTemplate.model_validate_json`, None for `rejected`) and calls
  `outbox.add(conn, "github", repo, {"op": "learned_link", "file": file_text(link)})`. On `ValidationError` it logs
  `learned link not mirrored` at warning with the error class only (no RUC) and queues nothing.
- `record_found` mirrors when `record_proof` answered `LEARNED` or `APPROVED`; `handle_press` when the owner's press
  made `reject` return True. `OTHER`, `NONE` and a link with no template queue nothing. The chat notices are as
  today.

Cases, `repo="owner/ops"`, each payload read back with `parse_file`:

- first proof: one `github` row, `to` the repo, state `worked`, 1 proof, that receipt.
- second receipt: one more, `approved`, 2 proofs.
- third receipt on the approved link, the same receipt again, a token link (`OTHER`), a link with no template: no
  new row.
- another template over a `worked` row: one row, `worked`, 1 proof, the new template.
- the owner's veto after a learn: `rejected`, template None, proofs and receipt kept.
- the veto with nothing learned: `rejected`, proofs 0, no receipt.
- a second veto, and a press by another profile: no row.
- issuer `10000000006`: the database row and the chat notice exist, no `github` row.
- no `repo`: no `github` row (the existing tests, unchanged).
- the caller's transaction rolls back: neither the row nor the message remains.

Test: `uv run pytest -q tests/integration/test_pipeline_link_learning.py`

## Step 6: the fetch step passes the repo `[worker]`

Files: `src/invoicebot/pipeline/fetch.py`, `tests/integration/test_pipeline_fetch.py`.

`_prove_followed_link` calls `record_found(conn, inputs.cfg.profiles, found, mirror_repo(inputs.cfg.gaps))`.

Cases, beside the `qr_link` tests near line 3105:

- files from a followed link with a template, GitHub enabled: one `github` row with op `learned_link`.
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
  `int(ruc)`, `template.model_dump_json()` or None, state, proofs, last receipt.
- `async def run_load(database_url: str, folder: Path, show: Callable[[str], None]) -> int`: reads with
  `asyncio.to_thread`, then `restore`s every row in one transaction. Shows `loaded: N`, `already there: M`,
  `invalid: K` followed by the file names, and, when a file says `rejected` while the kept row does not,
  `rejected in the file, not in the database:` and those RUCs. A folder with no `*.json` shows
  `no learned link files in the folder`. Returns 1 for that and for any invalid file, else 0.

Cases:

- two files into an empty table: `loaded: 2`, both rows equal to the files, 0.
- one issuer already there with another template: the row unchanged, `loaded: 1`, `already there: 1`, 0.
- a second run of the same folder: `loaded: 0`.
- a `rejected` file over an `approved` row: the row stays, the RUC is named, 0.
- beside one good file: bad JSON, a file named for another RUC, a `10000000006` file, an oversized file and a
  symlink: five names listed, the good row loaded, 1.
- an empty folder, and one holding only `notes.txt`: the message, 1.

Test: `uv run pytest -q tests/integration/test_learned_links_load.py`

## Step 9: the command `learned-links-load` `[worker]`

Files: `src/invoicebot/cli.py`, `README.md`, `tests/integration/test_learned_links_load.py`.

- `_add_load_parsers`: subparser `learned-links-load`, help "load learned links from the ops repo's files, keeping
  rows already there (D255)", one positional `folder` (`type=Path`).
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

## Step 10: the ops repo's script `[worker]`

Files: `deploy/ops-repo/scripts/learned_link_pr.py` (new), `tests/unit/test_learned_link_pr.py` (new),
`.github/workflows/ci.yml`.

Standard library only: it cannot import the bot. The test loads it by path, as
`tests/unit/test_check_fixtures.py` does. In `ci.yml` add `deploy/ops-repo` to the two `ruff` commands.

- Constants, the bot's limits again: `FORMAT_VERSION`, `STATES`, `FORMATS` (the 13 `LinkFormat` values),
  `MAX_FILE_CHARS = 60_000`, `MAX_PROOFS = 1_000_000`, `MAX_PARAMS = 20`, `MAX_NAME_CHARS = 80`,
  `MAX_VALUE_CHARS = 300` (base and literal), `MAX_BODY_CHARS = 65_536`.
- `validate(text: str) -> dict[str, Any] | None`: every rule of step 2 and of `LinkTemplate`: exact keys at each
  level; `type(x) is int` for `format` and `proofs`; RUC check digit; no person's RUC in the whole text (copy the two
  patterns of `gaps/privacy.py`: any `10` plus 9 digits not after a digit, and the split form when its check digit is
  right); each parameter has exactly one of `literal` and `fmt`; `name` is 1 to 80 characters; no control character
  in `name`, `literal` or base; a `serie` parameter and a `numero` or `numero_8` one.
- `read_body(body: str) -> dict[str, Any] | None`: None over `MAX_BODY_CHARS`. Turns CRLF into LF. Exactly one line
  is ` ```json ` and exactly one other line starts with three backticks: the later line that is just those.
  Exactly one line is `<!-- learned-link:<11 digits> -->`, and its RUC equals the file's. Then `validate`.
- `decide(body: str, existing: str | None) -> Decision`, pure. `Decision` is a frozen dataclass: `verdict`
  (`merge`, `unchanged`, `stale`, `in_doubt`, `invalid`), `ruc`, `state`, `text` (the new file, sorted keys, 2
  spaces, ASCII, final newline) and `comment`. In this order: the body does not read: `invalid`; no existing file:
  `merge`; the existing one does not validate: `in_doubt`; same content: `unchanged`; new state `rejected`: `merge`;
  existing state `rejected`: `in_doubt`; another `template`: `in_doubt`; (`worked` < `approved`) the new state is
  lower, or equal with fewer proofs: `stale`; else `merge`.
- Comments are fixed sentences. `in_doubt` adds two `json` blocks, "in the file" and "in this issue", of the two
  `template` values (a file that does not validate is named, not copied). `invalid` copies nothing from the issue.
- `main(argv) -> int` with `--repo` and `--out`, the body from the environment variable `ISSUE_BODY`. Reads
  `<repo>/learned_links/<ruc>.json` if present, decides, writes `<out>/verdict`, `<out>/comment.md` and, unless
  `invalid`, `<out>/title` (`learned link <ruc>: <state>`); for `merge` and `in_doubt` writes the file in `<repo>`.
  Returns 0 for every verdict.

Cases:

- no file: `merge`, `text` is the body's file.
- the same file: `unchanged`.
- `worked` with 1 proof over the file, then `approved`, 2 proofs, same template: `merge`; the reverse: `stale`.
- `approved` 2 proofs over `approved` 3 proofs: `stale`.
- another `base`, another literal, another `fmt`: `in_doubt`, and the comment holds both templates.
- `rejected` over an `approved` file: `merge`, `template` null.
- `worked` or `approved` over a `rejected` file: `in_doubt`.
- an existing file that is not JSON: `in_doubt`.
- body with no block, two blocks, no marker, a marker of another RUC, over the size limit, a bad file: `invalid`,
  `text` None, and the comment holds nothing of the body.
- a CRLF body: read as its LF form.
- `main`: `merge` writes the file, `verdict` and `title`; `unchanged` and `invalid` leave the repo untouched; a RUC
  like `../x` in the body is `invalid` and writes nothing outside `learned_links/`.

Test: `uv run pytest -q tests/unit/test_learned_link_pr.py && uv run ruff check deploy/ops-repo && uv run ruff format --check deploy/ops-repo`

## Step 11: the two validators agree `[worker]`

Files: `tests/unit/test_learned_link_rules_parity.py` (new).

One table of named texts with the expected verdict, fed to the bot's `parse_file` and the script's `validate`; each
case asserts both. Where they disagree, fix the validator, not the table.

- accepted: `worked`; `approved`; `rejected` with proofs 0 and no receipt; `rejected` with proofs 2; a literal
  parameter; `numero_8`.
- refused: not JSON; a list; an extra key; a missing key; a duplicate key; `format` 2, `true`, `1.0`; RUC of 10
  digits, bad check digit (`20000000002`), as a number, `10000000006`; a person's RUC inside a literal; state
  `other`; proofs -1, `true`, `"1"`, over the maximum; `worked` with proofs 0 or no receipt; a receipt with a space;
  `worked` with a null template; `rejected` with one; base `http`, with a query, a fragment, user info, a port, a
  backslash, a non-ASCII character, 301 characters; no serie; no number; a parameter with both, with neither,
  without the `literal` key, with an unknown `fmt`; 21 parameters; a name of 81 characters; a literal of 301; a
  control character in a literal; `NaN`; a text over `MAX_FILE_CHARS`; `"[" * 50000`.

And:

- the shared constants are equal; `set(STATES)` equals the store's three states in both; the script's `FORMATS`
  equals `{f.value for f in LinkFormat}`.
- the body from `render_link_issue` gives `decide(body, None)`: `merge`, with `text == file_text(link)`.

Test: `uv run pytest -q tests/unit/test_learned_link_rules_parity.py`

## Step 12: the ops repo's workflow `[inline: a workflow that merges by itself]`

Files: `deploy/ops-repo/.github/workflows/learned-link.yml` (new), `tests/unit/test_ops_repo_workflow.py` (new).

- `on: issues: types: [opened]`. No other trigger.
- `permissions:` exactly `contents: write`, `pull-requests: write`, `issues: write`.
- One job, `if:` the issue has the label `learned-link` and `github.event.issue.user.login ==
vars.LEARNED_LINK_BOT`; `runs-on: ubuntu-latest`; `timeout-minutes: 10`.
- Steps: `actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1` (the pin of `ci.yml`), then one bash
  step with `env:` `GH_TOKEN`, `ISSUE_BODY`, `ISSUE_NUMBER`, under `set -euo pipefail`.
- No `concurrency` group: GitHub keeps only one pending run per group and would drop issues. Instead the step tries
  up to 3 times, so two issues handled at once cannot lose one:
  1. `git fetch origin main`, `git checkout -B learned-link/issue-$ISSUE_NUMBER origin/main`, run
     `python3 -I scripts/learned_link_pr.py --repo . --out "$RUNNER_TEMP/out"`, read `verdict`.
  2. `invalid`: comment, add the label `invalid`; stop.
  3. `unchanged` or `stale`: close any pull request left by an earlier try, comment, close the issue; stop.
  4. `merge` or `in_doubt`: `git add learned_links`, commit with the title, force-push the branch, create the pull
     request unless one is open (body `Closes #<issue>`; `in_doubt` with `--label needs-owner`).
  5. `in_doubt`: put the comment on the pull request and the issue; stop.
  6. `merge`: `gh pr merge --squash --delete-branch`; on success comment and close the issue; on failure wait 10 s
     and try again.
     After the third failure: label the pull request `needs-owner`, comment, exit 1.

Cases (the YAML loaded with `yaml.safe_load`; `on` loads as the key `True`):

- the trigger is exactly `issues` / `opened`, and the text has no `pull_request_target`.
- the permissions are exactly those three.
- the job's `if` names `LEARNED_LINK_LABEL` and `vars.LEARNED_LINK_BOT`.
- every `uses:` ends with `@` and 40 hex characters.
- no `run:` block holds `${{`, and `ISSUE_BODY` is `${{ github.event.issue.body }}`.
- `bash -n` accepts every `run:` block.

Test: `uv run pytest -q tests/unit/test_ops_repo_workflow.py`

## Step 13: the platform map and the deploy guide `[inline: docs]`

Files: `docs/platform-map.md`, `deploy/README.md`.

- `platform-map.md`: under "An unknown QR link (D254)" and in §4, the new sink: the ops repo's
  `learned_links/<ruc>.json`, written by the ops repo's workflow from the bot's issue, read back only by
  `learned-links-load`.
- `deploy/README.md`, "Install the ops repo workflow": copy `deploy/ops-repo/` to the ops repo's root by pull
  request (again after any change here), the three labels, the variable `LEARNED_LINK_BOT`, "Allow GitHub Actions to
  create and approve pull requests", squash merge allowed; what `needs-owner` asks (merge takes the new link, close
  keeps the old one; of several for one issuer merge the newest) and `invalid`.
- `deploy/README.md`, "Rebuild the learned links": restore the nightly dump first; then, before the next receipt,
  clone the ops repo, `podman cp <clone>/learned_links invoicebot-live-app-1:/tmp/learned_links`,
  `podman exec invoicebot-live-app-1 invoicebot learned-links-load /tmp/learned_links`; read the four counts; delete
  the copy and the clone.

Test: `npx prettier --check docs/platform-map.md deploy/README.md && uv run pytest -q tests/unit/test_docs.py`

## Finish

- Checks: each step's test command, `uv run ruff check src tests scripts migrations deploy/ops-repo`,
  `uv run ruff format --check src tests scripts migrations deploy/ops-repo`, `uv run mypy src`,
  `uv run lint-imports`, `uv run python scripts/check_fixtures.py`. The full suite runs in CI only (owner,
  2026-12-14).
- Review: full tier (an outbound write, untrusted input, a workflow that merges by itself): `py-code-reviewer` and
  `py-security-auditor`, Opus, high, on the whole diff. Points for the auditor: every row of Threats; can any issue
  body make the script write outside `learned_links/` or make the shell run its text; can the two validators differ;
  can a value the bot mirrors hold a person's RUC or a secret; can the merge path take a file the verdict did not see.

## After merge (host steps)

Done by the session operator, not a worker. The ops repo is `gaps.github.repo` of the live config. The workflow goes
in before the bot: an issue opened before it exists never runs.

1. In the ops repo, a pull request with the files of `deploy/ops-repo/` at its root; merge it.
2. `gh label create <name> --force -R <ops repo>` for `learned-link`, `needs-owner` and `invalid` (`invalid` is
   already one of GitHub's default labels there).
3. Turn on "Allow GitHub Actions to create and approve pull requests" (off on 2026-12-24). Check that squash merge
   is still allowed (it was). The repo's plan has no branch protection, so nothing else holds a merge.
4. Rehearse with a synthetic RUC: set the variable `LEARNED_LINK_BOT` to your own login and open issues by hand with
   the label: a new file (merged, issue closed), the same body (closed as unchanged), another template (`needs-owner`
   pull request with both), a broken body (`invalid`). Close the open pull request and remove the synthetic file.
5. Set `LEARNED_LINK_BOT` to the App's bot login, as shown on the author of the gap issues.
6. `git log <live tag>..origin/main`: a deploy must add only this plan's PR, otherwise tell the owner the list first.
   Deploy and read the journal for a clean start.
7. Count the rows of the live `learned_links` (read only). Any row from before the deploy has no file: tell the
   owner.
8. Live proof: the owner's next receipt from an unknown issuer gives an issue, a merged pull request and
   `learned_links/<ruc>.json`, and the issue closes.
9. Rebuild rehearsal, against a scratch database only, never the live one: create `invoicebot_drill` on the dev
   Postgres, `uv run alembic upgrade head` and `uv run invoicebot learned-links-load <clone>/learned_links` with
   `DATABASE_URL` set to it and `CONFIG_PATH=config/example.yaml`. Compare `ruc_emisor, state, proofs, last_receipt,
template` with a read of the live table. Expected differences only: the Known limits, and no template on a
   rejected row. Drop the scratch database and the clone.
