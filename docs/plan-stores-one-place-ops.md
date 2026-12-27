# Lane C: the ops repo gets the store directory and its check

Lane C of `docs/plan-stores-one-place.md`. It builds part (a) of D258 (`specs/05-open-questions.md`): the ops repo
gets a copy of the 14 store cards and 9 portal files, and a check that runs this repo's `check_config.py` over
them on every pull request.

After this lane the directory exists in both places and the bot still reads this repo's copy. Nothing on the host
changes. The roadmap's last phase makes the bot read the ops repo's copy and removes this repo's.

The spec and doc lines are already merged (D258, R-5.8, the platform map). This lane adds two files under
`deploy/ops-repo/`, where the ops repo's files have their source, and one test.

## Files of this lane

Only these. Another lane owns every other file.

- `deploy/ops-repo/.github/workflows/stores-check.yml` (new)
- `tests/unit/test_ops_stores_check.py` (new)
- `deploy/ops-repo/README.md` (new)
- In the ops repo, by its own pull request: `stores/`, `portals/`, `.github/workflows/stores-check.yml`,
  `README.md`.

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
- **The pin** is a full commit of this repo, not a tag (roadmap question 5). It starts as the commit live runs on
  the day of the copy. Moving it with each deploy is the last phase's job.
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

Files: `deploy/ops-repo/.github/workflows/stores-check.yml`, `tests/unit/test_ops_stores_check.py`.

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
  2. `actions/checkout` again with `repository: makubexD/mk-invoice-bot`, `ref:` the 40-character commit of
     `git rev-parse origin/main` on the day of this step, `path: bot`, `persist-credentials: false`. A comment on
     the `ref` line says it is the bot commit the cards are checked against and that it moves with each deploy.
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

Also run the check by hand once, to prove the copy passes before it is sent: in a scratch folder outside the
repo, `git clone` this repo at the pinned commit, and run `uv run python scripts/check_config.py` there. It must
exit 0 (it reads the same 14 cards and 9 portals).

Test: `uv run pytest -q tests/unit/test_ops_stores_check.py tests/unit/test_ops_repo_workflow.py`

## Step 2: the ops repo's README `[inline: docs a person follows]`

Files: `deploy/ops-repo/README.md`.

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

Test: `npx prettier --check deploy/ops-repo/README.md` and `uv run python scripts/check_fixtures.py` (the README
holds no real RUC).

## Finish

As `skills/next/SKILL.md` says. A workflow is a CI file, so the review is the full tier (`py-code-reviewer` and
`py-security-auditor`, Opus, high). The finish does not edit the roadmap. The full suite runs in CI, not here.

## After merge (the ops repo, no host step)

These touch only the private ops repo, which the owner chose as the place (2026-12-27). They need no GO; the host
is not touched.

1. Clone `makubexD/mk-invoice-bot-ops` into a scratch folder and make the branch `stores-directory`.
2. Copy `config/stores/*.yaml` to `stores/`, `config/portals/*.yaml` to `portals/`,
   `deploy/ops-repo/.github/workflows/stores-check.yml` to `.github/workflows/`, and `deploy/ops-repo/README.md` to
   `README.md`, all from this repo's `main`. Check `diff -r` shows no difference for the two folders.
3. Open the pull request there. `Stores check` must run and pass on it; a failure is this lane's to fix, in this
   repo first.
4. Merge it. Check that `Stores check` also passes on `main`, and that the learned-link workflow did not run.
5. Tell the owner: the ops repo now holds the directory, and the bot does not read it yet.
