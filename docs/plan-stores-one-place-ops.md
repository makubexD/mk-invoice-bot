# Lane C: the ops repo gets the store directory and its check

Lane C of `docs/plan-stores-one-place.md`. It builds part (a) of D258 (`specs/05-open-questions.md`): the ops repo
gets a copy of the 14 store cards and 9 portal files, and a check that runs this repo's `check_config.py` over
them on every pull request.

After this lane the directory exists in both places and the bot still reads this repo's copy. Nothing on the host
changes. The roadmap's last phase makes the bot read the ops repo's copy and removes this repo's.

The spec and doc lines are already merged (D258, R-5.8, the platform map). This lane adds two files under
`deploy/ops-repo/`, where the ops repo's files have their source, and one test, and updates the install section of
`deploy/README.md`.

## Files of this lane

Only these. Another lane owns every other file.

- `deploy/ops-repo/.github/workflows/stores-check.yml` (new)
- `tests/unit/test_ops_stores_check.py` (new)
- `tests/unit/test_repo_name.py` (one entry in `KEPT`: the workflow must name this repository)
- `deploy/ops-repo/README.md` (new)
- `deploy/README.md` (the section "Install the ops repo workflow" only)
- In the ops repo, by two pull requests of its own: `stores/` and `portals/`, then
  `.github/workflows/stores-check.yml` and `README.md`.

Not touched, on purpose: `config/stores/`, `config/portals/`, `scripts/check_config.py`, `.github/workflows/ci.yml`
and the deploy scripts (the last phase), `deploy/ops-repo/scripts/` and `learned-link.yml` (D255, unchanged).

## Design

- **Layout in the ops repo:** `stores/<ruc>.yaml` and `portals/<key>.yaml` at the root, beside
  `learned_links/<ruc>.json`. The files are byte-for-byte copies of `config/stores/` and `config/portals/`.
- **The check** is a workflow, `Stores check`, that needs no secret. It checks out the ops repo, checks out this
  repo (public) at one pinned commit, puts the ops repo's two folders in place of that checkout's
  `config/stores` and `config/portals`, and runs `uv run python scripts/check_config.py` there, with the same
  `--pr` rule as this repo's CI (R-11.6: a `todo` or `broken` portal fails only the pull request that adds or
  changes its file). So a card is checked by the same code, against the same example config, as it is today.
- **The pin** is a full commit of this repo, not a tag (roadmap question 5). It starts as the head of this repo's
  `origin/main` on the day step 1 runs, after a `git fetch origin`: the commit whose own CI passed over the same
  14 cards and 9 portals. A lane does not look at the host, so it is not "the commit live runs". Moving the pin
  with each deploy is the last phase's job.
- **The copy goes in before the check.** `--pr` fails a pull request that adds or changes a `todo` portal's file
  (R-11.6), and the pull request that creates the directory adds all 5. So the ops repo gets two pull requests:
  the first holds only `stores/` and `portals/`, while no `Stores check` exists there yet, and is proved by hand;
  the second adds the workflow and the README, changes no portal file, and is the check's first run.
- **GitHub cannot require the check:** the ops repo is private on the free plan, which has no branch protection.
  The README's rule is to merge a card only on a green check. The gate that counts comes with the last phase: the
  deploy runs the same check on the host before it installs anything.

## Threats

- The workflow runs on `pull_request` with `contents: read` and no secret, and checks out with
  `persist-credentials: false`. It runs this repo's code at a pinned commit, never code from the pull request:
  the ops repo's files are only data to it (`yaml.safe_load`).
- The names of the changed portal files reach `check_config.py` through a file and `xargs -d '\n'`, as in this
  repo's CI, never inside a command line built from text.
- The learned-link workflow of the same repo merges by itself, from an issue whose body is untrusted (D255). It
  must stay unable to write a store card or a portal file. Step 1 checks that its script adds only
  `learned_links/<ruc>.json`; if it can stage any other path, the step stops.

## Step 1: the ops repo's stores check `[inline: a workflow that runs another repository's code]`

Files: `deploy/ops-repo/.github/workflows/stores-check.yml`, `tests/unit/test_ops_stores_check.py`,
`tests/unit/test_repo_name.py`.

First read `deploy/ops-repo/scripts/learned_link_run.py` and `learned_link_pr.py` and confirm that the only path
they write and stage is `learned_links/<ruc>.json`. If not, stop and report it.

The workflow, with a header comment that says what it is and that this file is its source (as `learned-link.yml`
says):

- `name: Stores check`.
- `on`: `pull_request` and `push` to `main`, each limited by `paths` to `stores/**`, `portals/**` and
  `.github/workflows/stores-check.yml`.
- `permissions: contents: read`, nothing else.
- One job, `ubuntu-latest`, `timeout-minutes: 10`, with these steps:
  1. `actions/checkout` at the commit `ci.yml` pins, `path: ops`, `fetch-depth: 0`, `persist-credentials: false`.
  2. `actions/checkout` again with `repository: makubexD/mk-invoice-bot`, `ref:` the 40-character commit that
     `git fetch origin && git rev-parse origin/main` prints on the day of this step, `path: bot`,
     `persist-credentials: false`. A comment on the `ref` line says it is the bot commit the cards are checked
     against and that it moves with each deploy.
  3. `astral-sh/setup-uv` at the commit `ci.yml` pins, then `uv sync --frozen` in `bot`.
  4. Replace the directory: `rm -rf bot/config/stores bot/config/portals`, then copy `ops/stores` and
     `ops/portals` to `bot/config/`. A missing `ops/stores` or `ops/portals` fails the job.
  5. On a pull request: in `ops`, write `git diff --name-only "origin/${BASE_REF}...HEAD" -- portals` to
     `"$RUNNER_TEMP/changed.txt"`, then in `bot` run
     `xargs -a "$RUNNER_TEMP/changed.txt" -d '\n' uv run python scripts/check_config.py --pr`. `BASE_REF` comes
     from `env`, as in `ci.yml`.
  6. On a push: in `bot`, `uv run python scripts/check_config.py`.

Tests in `tests/unit/test_ops_stores_check.py`, modelled on `tests/unit/test_ops_repo_workflow.py` (docstrings
start with `D258, R-11.6`):

| Case                       | Expected                                                                                          |
| -------------------------- | ------------------------------------------------------------------------------------------------- |
| what starts it             | only `pull_request` and `push`; `push` only for `main`; both have the same three `paths`          |
| the token                  | the workflow's `permissions` are exactly `{"contents": "read"}` and no job sets its own           |
| every `uses:`              | is pinned to a 40-character commit                                                                |
| every checkout             | sets `persist-credentials: false`                                                                 |
| the bot checkout           | names `makubexD/mk-invoice-bot` and its `ref` is 40 hexadecimal characters                        |
| no expression in a command | no `run:` text contains `${{`                                                                     |
| the pull request's command | contains `xargs -a "$RUNNER_TEMP/changed.txt" -d '\n' uv run python scripts/check_config.py --pr` |
| no secret                  | the file's text contains neither `secrets.` nor `github.token`                                    |

`tests/unit/test_repo_name.py` fails for any tracked file that names this repository outside its `KEPT` set, and
the workflow must name it. Add `deploy/ops-repo/.github/workflows/stores-check.yml` to `KEPT` and extend the
comment above it with the reason ("and the ops repo's check, which checks this repository out"). Change nothing
else in that test.

Also run the check by hand once, in both forms the workflow uses, to prove the copy passes before it is sent: in
a scratch folder outside the repo, `git clone` this repo at the pinned commit, then run
`uv run python scripts/check_config.py` (the push form) and `uv run python scripts/check_config.py --pr` with no
file after it (the pull-request form when no portal file changed, which is the second ops pull request). Both
must exit 0. `--pr` followed by the name of a `todo` portal's file exits non-zero: that is R-11.6, and the reason
for the two pull requests.

Test: `git add deploy/ops-repo/.github/workflows/stores-check.yml` first (`test_repo_name.py` reads only tracked
files), then
`uv run pytest -q tests/unit/test_ops_stores_check.py tests/unit/test_ops_repo_workflow.py tests/unit/test_repo_name.py`

## Step 2: the ops repo's README `[inline: docs a person follows]`

Files: `deploy/ops-repo/README.md`, `deploy/README.md`.

First read the README the ops repo has today
(`gh api repos/makubexD/mk-invoice-bot-ops/contents/README.md -H "Accept: application/vnd.github.raw"`) and keep
what is still true: the new file replaces it.

The new README names neither repository by its GitHub name ("the bot's repository", "this repository"), so
`tests/unit/test_repo_name.py` needs no entry for it.

One page, in plain words, that becomes the ops repo's `README.md`:

- What the repo is: the bot's private notebook about stores, and its issue tracker (D44).
- What each folder holds and who writes it: `stores/` and `portals/` (a person, by pull request, checked by
  `Stores check`), `learned_links/` (the bot, through an issue and a pull request that merges by itself, D255),
  the issues with the label `gap` (the bot opens and closes them, D257).
- How to add or change a store card or a portal: the fields in one short example with the synthetic values of
  `config/example.yaml` (no real RUC in this repo's copy of the README), the pull request, merge only when
  `Stores check` is green.
- One paragraph, marked with the date, that says the truth of today: the bot still reads the copy in the main
  repo (`config/stores/`, `config/portals/`), so until the move is finished a change is made in both places
  (D258). The last phase removes this paragraph.
- Where the files' source is: `deploy/ops-repo/` in the main repo for the workflows, the scripts and this README.

In `deploy/README.md`, section "Install the ops repo workflow" only: the folder is now two workflows, two scripts
and the README; the list of what the `git archive` command writes gains `.github/workflows/stores-check.yml` and
`README.md`, with one sentence that the command replaces the ops repo's README with this one.

Test: `git add deploy/ops-repo/README.md` first (`check_fixtures.py` reads only tracked files), then
`npx prettier --check deploy/ops-repo/README.md deploy/README.md`, `uv run python scripts/check_fixtures.py` (the
README holds no real RUC) and `uv run pytest -q tests/unit/test_repo_name.py`.

## Finish

As `skills/next/SKILL.md` says. A workflow is a CI file, so the review is the full tier (`py-code-reviewer` and
`py-security-auditor`, Opus, high). The finish does not edit the roadmap. The full suite runs in CI, not here.

## After merge (the ops repo, no host step)

These touch only the private ops repo, which the owner chose as the place (2026-12-27). They need no GO; the host
is not touched.

Every file is taken from this repo's fetched `origin/main` (after this lane's pull request is merged), never from
a worktree's files.

1. Clone `makubexD/mk-invoice-bot-ops` into a scratch folder and make the branch `stores-directory`.
2. First pull request, the copy: `config/stores/*.yaml` to `stores/` and `config/portals/*.yaml` to `portals/`,
   nothing else. Check `diff -r` shows no difference for the two folders. No check runs on it, because the ops
   repo has no `Stores check` yet: prove it by hand, in a scratch clone of this repo at the pinned commit, with
   the two folders of the ops branch put in place of `config/stores` and `config/portals`, and
   `uv run python scripts/check_config.py` exiting 0. Merge it.
3. Second pull request, branch `stores-check`: `deploy/ops-repo/.github/workflows/stores-check.yml` to
   `.github/workflows/` and `deploy/ops-repo/README.md` to `README.md`. `Stores check` must run and pass on it (it
   changes no portal file); a failure is this lane's to fix, in this repo first.
4. Merge it. Check that `Stores check` also passes on `main`, and that the learned-link workflow did not run.
5. Tell the owner: the ops repo now holds the directory, and the bot does not read it yet.
