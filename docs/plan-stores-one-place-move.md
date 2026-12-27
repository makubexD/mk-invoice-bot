# Phase 2: the bot reads the store directory from the ops repo

Phase 2 of `docs/plan-stores-one-place.md`. It builds part (b) of D258 (`specs/05-open-questions.md`): the host holds a
clone of the private ops repo, the bot reads `stores/` and `portals/` from it, and `config/stores/`,
`config/portals/` and CI's real-RUC exception leave this repo.

Phase 1 is merged (lane A, PR #756; lane B, PR #755; lane C, PR #754). The ops repo holds `stores/`, `portals/` and
the `Stores check` workflow, pinned to a commit of this repo. Today the bot reads `<config.yaml's folder>/stores` and
`/portals`, in the live config folder; nothing reads the ops repo.

The owner asked that this chain run with nobody typing (2026-12-27), so every question below took the recommended
answer. Any can be overruled.

## What is read today

- `Settings.config_path` (env `CONFIG_PATH`) is the only path. `runtime_config._load_directory` and `cli.py`
  (`portal-test`) call `load_directory(settings.config_path.parent)`. The loader reads `stores/*.yaml`,
  `portals/*.yaml` **and `sunat_sol.yaml`** under that one folder (`config/loader.py`, `load_directory`).
- `deploy/docker-compose.yml` mounts `${CONFIG_DIR}` read-only at `/app/runtime-config`; `compose.trial.yml`
  overrides that mount. `deploy/deploy.sh` validates a candidate config with the image (`update_config`), copying
  `stores`, `portals` and `sunat_sol.yaml` from `CONFIG_DIR` beside it. `deploy_tag` validates nothing of the
  directory. Live deploys are run by hand with `deploy-live.sh` after the owner's GO: `deploy.yml` is off
  (`DEPLOY_ENABLED`, D31) and calls `deploy.sh` with no `DIRECTORY_DIR`; it stays as it is.
- The live config folder holds its own copy of the cards, which the owner may have edited
  (`scripts/check_config_drift.py` lists what the repo has and live lacks, `sunat_sol.yaml` too).
- Tests read the real cards: `tests/unit/test_cli.py`, `test_config_models.py`, `test_browser_form_render.py`,
  `test_config_checks.py` (three tests), `tests/integration/test_gap_resume_flow.py`.
  `scripts/check_fixtures.py` lets a RUC through only as the name of a `config/stores/<ruc>.yaml` (R-9.17).
- CI runs the shell tests `test_deploy_config.sh` and `test_deploy_prune.sh` through pytest wrappers
  (`tests/unit/test_deploy_config.py`, `test_deploy_prune.py`); `test_deploy.sh` and `test_deploy_live_args.sh` are
  not run by CI.

## Design

- **A path for the directory, default unchanged.** `Settings.directory_path` (env `DIRECTORY_PATH`, default `None`)
  and a property `directory_dir`: it, else `config_path.parent`. `load_directory(directory_dir, *, sol_dir=None)`
  reads `stores/` and `portals/` from the first folder and `sunat_sol.yaml` from `sol_dir` (default: the same
  folder). The two readers pass `sol_dir=config_path.parent`, so the SOL site keeps coming from beside
  `config.yaml` (roadmap question 6) whatever the directory is. `check_config.py` gets `--directory DIR` with the
  same rule. Compose mounts `${DIRECTORY_DIR:-${CONFIG_DIR:-../config}}` at `/app/runtime-directory` and sets
  `DIRECTORY_PATH` to it; with `DIRECTORY_DIR` unset the app reads what it read before.
- **The host reads the ops repo with the `gh` login this machine already has** (no new credential). The clone is
  `$LIVE_ROOT/ops-repo`, updated with
  `GIT_TERMINAL_PROMPT=0 git -c 'credential.helper=!gh auth git-credential' -C <clone> ...`, so no git config of
  the host changes.
- **The deploy fails closed, and the live clone moves only after the check passes.** The running app has the clone
  mounted, so a pull that is checked afterwards would leave unchecked cards behind a SIGHUP, a restart or the
  automatic rollback. So `refresh_directory` does: refuse a clone that is not a git repository, is not on `main`,
  has a dirty tree or local commits ahead of `origin/main`, or holds a symlink; `git fetch origin main`; export
  `FETCH_HEAD` with `git archive` into a temp folder; run the new image's `check_config.py --directory` over that
  snapshot (with the live `config.yaml` and `sunat_sol.yaml` beside it, no secret); and only if it exits 0, `git merge --ff-only FETCH_HEAD`. Any failure exits 1 before the backup and the migrations, the clone
  is where it was and the running image keeps running. Offline escape hatch: `DIRECTORY_OFFLINE=1` skips the
  fetch and checks the clone's current commit, so a re-deploy or a rollback needs no network.
- **Only when `DIRECTORY_DIR` is non-empty.** With it empty, `deploy.sh` does what it did (the tests that call it
  without it, `deploy.yml` and the dev stack keep working). `deploy-live.sh` is the one that makes it required, in
  step 13.
- **Missing clone: old behaviour until step 13.** `deploy-live.sh` sets `DIRECTORY_DIR` to `$LIVE_ROOT/ops-repo`
  only when that folder exists. So steps 1-9 need no host step before them, and the host switch is: clone, deploy.
- **Who moves the pin.** The ops repo's `Stores check` pins a commit of this repo (roadmap question 5). After each
  deploy whose commit changes `config/`, `scripts/check_config.py` or the checks it runs, the session that ran the
  deploy opens one pull request in the ops repo that changes only the `ref:` of `stores-check.yml` to the deployed
  commit. That file lives in the ops repo; this repo's source copy (`deploy/ops-repo/.github/workflows/`) gets the
  same one-line change in the next pull request that touches it. A stale pin only risks a false pass in the ops
  repo's CI: the deploy checks every card with the new image.
- **Tests stop reading the real cards first** (steps 4 and 5): a synthetic directory `tests/fixtures/directory/`
  (the 9 portal files, which hold no RUC, and three synthetic cards). What this gives up: the portal-render test
  checks a frozen copy of the portals, so the ops repo's `Stores check` (which runs `portal_field_problems`) is
  the only check of the live portal files. After step 10 no pull request here runs `check_config.py` over the
  portals, for the same reason; `test_example_config_has_no_problems` still covers `example.yaml`.
- **A change under `.github/workflows/` goes alone.** Step 10 is the one change to `ci.yml`, in its own pull
  request. `deploy/ops-repo/.github/workflows/stores-check.yml` is not edited by this plan (pin comment, above).

## Pull requests, in order

| PR  | Steps | Branch                    | Leaves `main` deployable because                               |
| --- | ----- | ------------------------- | -------------------------------------------------------------- |
| 1   | 1-3   | `capture/stores-path`     | the default path is the old one                                |
| 2   | 4-5   | `capture/stores-fixtures` | tests only                                                     |
| 3   | 6-9   | `capture/stores-deploy`   | no `DIRECTORY_DIR`, no clone: the scripts do what they did     |
| 4   | 10    | `ci/stores-drop-pr-check` | after the live proof; one workflow step less, nothing else     |
| 5   | 11-14 | `capture/stores-move`     | after the live proof; the deploy needs the clone, which exists |

(Step 10 is the gate and PR 4 in one.) Steps 1-9 are merged one pull request at a time, each by its own finish (review,
`reviewed` label, CI, `pr-ready` 0, merge). **Merged is not deployed**: live deploys are by hand with the owner's
GO, so the host steps below start with deploying steps 1-9.

## Step 1: `load_directory` takes a separate SOL folder, and the setting `[worker]`

Files: `src/invoicebot/config/loader.py`, `src/invoicebot/settings.py`, `tests/unit/test_settings.py`,
`tests/unit/test_config_models.py`.

Change: `load_directory(config_dir, *, sol_dir=None)` reads `sunat_sol.yaml` from `sol_dir or config_dir`.
`Settings` gets `directory_path: Path | None = None` and a property `directory_dir` (`directory_path`, else
`config_path.parent`).

Tests (docstrings start with `R-5.8`): `load_directory` with `sol_dir` pointing at another folder reads the SOL
site from there and not from the first folder, and with `sol_dir` unset reads it beside `stores/` as before;
`DIRECTORY_PATH` unset gives `directory_dir == config_path.parent`, set to `/x` gives `/x`.

Test: `uv run pytest -q tests/unit/test_settings.py tests/unit/test_config_models.py`

## Step 2: the two readers use it `[worker]`

Files: `src/invoicebot/runtime_config.py`, `src/invoicebot/cli.py`, `tests/unit/test_runtime_config.py`.

Change: `runtime_config._load_directory` and the `load_directory(...)` call in `cli.py` (`portal-test`) pass
`settings.directory_dir` and `sol_dir=settings.config_path.parent`. Nothing else changes: the other
`config_path.parent` uses (ERP config, Google scopes) stay.

Tests (`R-5.8`): with `directory_path` pointing at a folder holding a card, and the config in another folder that
has a `sunat_sol.yaml` and no `stores/`, `load_runtime_config(...)` returns the card and the SOL site; with
`directory_path` unset the cards beside the config are read as before.

Test: `uv run pytest -q tests/unit/test_runtime_config.py`

## Step 3: `check_config.py --directory` `[worker]`

Files: `scripts/check_config.py`, `tests/unit/test_config_checks.py`.

Change: the option `--directory DIR` (default: the config file's folder); `load_directory(DIR, sol_dir=<config
file's folder>)`. The docstring says where each folder is read from. `--pr` is unchanged.

Tests (`R-11.6`): a config in a folder with no `stores/` and `--directory` at a folder with a valid card exits 0; a
card whose portal key does not exist there exits 1 and prints the `stores/<ruc>.yaml:portal` problem; the SOL site
of the config's folder is still checked; without the option the folder beside the config is read.

Test: `uv run pytest -q tests/unit/test_config_checks.py`

## Step 4: a synthetic directory for the unit tests `[worker]`

Files: `tests/fixtures/directory/` (new: `portals/` with the 9 files copied from `config/portals/`, `stores/` with
three synthetic cards), `tests/unit/test_cli.py`, `tests/unit/test_browser_form_render.py`,
`tests/unit/test_config_models.py`.

Change: three synthetic cards, each named after a RUC already listed in `tests/synthetic_rucs.txt` (add one only
with a valid SUNAT check digit, as `is_valid_ruc` computes it; `check_fixtures.py` ignores the others): one on
`facturactiva-la-lena` with `razon_social: "SYNTHETIC LENA SAC"` (the test finds it by that name instead of
`A C INVERSIONES`), one on `infofact`, one with no portal. Run `scripts/check_fixtures.py` to be sure no portal
file holds a RUC-shaped number. The three test files read `tests/fixtures/directory` instead of `config`. The real
cards stay in `config/stores` until step 11.

Tests: the same assertions, only the data names change.

Test: `uv run pytest -q tests/unit/test_cli.py tests/unit/test_browser_form_render.py tests/unit/test_config_models.py && uv run python scripts/check_fixtures.py`

## Step 5: the same for the other readers of the real cards `[worker]`

Files: `tests/unit/test_config_checks.py` (`test_example_config_dni_flow_has_no_blocking_problem`,
`test_repo_config_has_no_blocking_problems`, `test_repo_sunat_sol_stays_todo_without_a_problem`),
`tests/integration/test_gap_resume_flow.py`.

Change: those three tests read `tests/fixtures/directory` for `stores/` and `portals/` and `config/` for
`example.yaml` and `sunat_sol.yaml` (pass `sol_dir`); their assertions keep their strength (the
`CAPTCHA_OUTLIVED` one included). In `test_gap_resume_flow.py`, `_copy_directory_fixture` copies `stores` and
`portals` from the fixture directory and `sunat_sol.yaml` from `config/`.

Test: `uv run pytest -q tests/unit/test_config_checks.py tests/integration/test_gap_resume_flow.py` (the second
needs Postgres, `TEST_DATABASE_URL` of the worktree).

## Step 6: the deploy script validates in one function `[worker]`

Files: `deploy/deploy.sh`, `tests/deploy/test_deploy_config.sh`.

Change: no behaviour change. Move the block of `update_config` that copies `stores`, `portals` and `sunat_sol.yaml`
into a readable temp folder and runs `check_config.py` with the image into `validate_in_image <image>
<config-file> [<directory>]` (same log lines, returns the check's status, cleans its own temp folder).
`update_config` calls it.

Test: `bash tests/deploy/test_deploy_config.sh` passes unchanged.

## Step 7: the deploy fails closed on the directory `[worker]`

Files: `deploy/deploy.sh`, `tests/deploy/test_deploy_directory.sh` (new), `tests/unit/test_deploy_directory.py`
(new, a wrapper like `tests/unit/test_deploy_config.py` so CI runs it).

Change: `DIRECTORY_DIR="${DIRECTORY_DIR:-}"`, exported for compose. Only when it is non-empty:

- `refresh_directory`, as in Design: the clone-state refusals, `git fetch`, a `git archive` snapshot of `FETCH_HEAD`
  (no `.git`), `validate_in_image "$image" "$CONFIG_DIR/config.yaml" <snapshot>` and then `git merge --ff-only`.
  `DIRECTORY_OFFLINE=1` skips the fetch and snapshots `HEAD`. The log names the commit (`git rev-parse --short`),
  never a URL.
- `validate_in_image` with a directory copies its `stores` and `portals` in place of `CONFIG_DIR`'s and passes
  `--directory`; `sunat_sol.yaml` still comes from `CONFIG_DIR`.
- `deploy_tag` calls `refresh_directory "$image"` after the tag is checked and before `ensure_db_secrets`; a failure
  logs `deploy aborted: the config or the store directory is not usable; the running app is untouched` and exits 1.
  `update_config` calls it too, so a card merged in the ops repo reaches the running bot with `deploy.sh --config`.

Tests (engine and `git` stubbed as `test_deploy_config.sh` stubs the engine; docstring-style comments name
`R-9.6`): empty `DIRECTORY_DIR` runs no `git`; a folder with no `.git`, a dirty tree, a branch other than `main`
and a symlink each exit 1 before any engine `compose` call; a failing fetch exits 1 and leaves `HEAD` where it was;
a failing check exits 1 and leaves `HEAD` where it was (no merge); all passing merges and reaches the backup call;
the snapshot handed to the check has `stores` and `portals` and no `.git`; `DIRECTORY_OFFLINE=1` runs no fetch.

Test: `bash tests/deploy/test_deploy_directory.sh && uv run pytest -q tests/unit/test_deploy_directory.py tests/unit/test_deploy_config.py tests/unit/test_deploy_prune.py`

## Step 8: compose and the trial stack `[worker]`

Files: `deploy/docker-compose.yml`, `deploy/compose.trial.yml`, `tests/unit/test_trial_stack.py`.

Change: compose gets the volume `${DIRECTORY_DIR:-${CONFIG_DIR:-../config}}:/app/runtime-directory:ro` and
`DIRECTORY_PATH: /app/runtime-directory`. The trial override mounts `${TRIAL_ROOT:?}/config` at
`/app/runtime-directory`, so a trial never reads the checkout's `config/` (its comment says why). The trial test
asserts the new volume list.

Test: `uv run pytest -q tests/unit/test_trial_stack.py`

## Step 9: the live wrapper and the README `[worker]`

Files: `deploy/deploy-live.sh`, `tests/deploy/test_deploy_live_args.sh`, `tests/unit/test_deploy_live_args.py`
(new wrapper), `deploy/README.md`.

Change: `deploy-live.sh` exports `DIRECTORY_DIR` as `$LIVE_ROOT/ops-repo` when that folder exists (an explicit
`DIRECTORY_DIR` wins) and leaves it unset otherwise; `--print-env` prints it only when set. `deploy/README.md` gets
a section "The store directory comes from the ops repo" (the clone, the check-then-merge deploy, the fail-closed
rule, `DIRECTORY_OFFLINE`, who moves the pin, a card is changed in the ops repo only) and its manual rollback
command (the `APP_IMAGE=... CONFIG_DIR=... podman compose ... up` block) gains `DIRECTORY_DIR`, taken from
`deploy-live.sh --print-env`. The "A deploy copies no `stores/`" paragraph says the live copy is used until the
clone exists.

Tests: `run_print_env` unsets `DIRECTORY_DIR`; no `ops-repo` folder prints no such line (still six lines); with the
folder it prints seven lines including `DIRECTORY_DIR=$LIVE_ROOT/ops-repo`.

Test: `uv run pytest -q tests/unit/test_deploy_live_args.py`

## Step 10: gate, then drop the pull-request check from CI `[inline: a gate that reads the host's proof, then one workflow edit]`

Do nothing here until the host steps H0-H6 below ran and passed and the owner's note says so. If the proof is not
there, stop with "waiting: live proof of the move"; the plan is resumed by itself.

Files: `.github/workflows/ci.yml` only (its own pull request, reviewed as a workflow).

Change: remove the step "Check config (pull request)" with its `git diff ... -- config/portals` (the ops repo's
`Stores check` carries R-11.6 now). Keep "Check config".

Test: `uv run python -c "import yaml; yaml.safe_load(open('.github/workflows/ci.yml'))"`; the pull request's own CI
run is the proof.

## Step 11: the real cards leave this repo `[worker]`

Files: `config/stores/` (14 files), `config/portals/` (9 files).

Change: `git rm -r config/stores config/portals`. `uv run python scripts/check_config.py` (no `--directory`) must
still exit 0: `load_directory` of a folder with no `stores/` reads none.

Test: `uv run python scripts/check_config.py && uv run pytest -q tests/unit/test_config_checks.py tests/unit/test_cli.py tests/unit/test_config_models.py tests/unit/test_browser_form_render.py tests/unit/test_runtime_config.py`

## Step 12: CI's real-RUC exception goes `[worker]`

Files: `scripts/check_fixtures.py`, `tests/unit/test_check_fixtures.py`.

Change: remove `STORES_RELATIVE`, `_own_store_ruc` and the exception in `check`; a RUC-shaped number is accepted
only from `tests/synthetic_rucs.txt`. The docstring drops the "one exception" sentence.

Tests (`R-9.17`): the tests of the exception become their opposite (the same file under
`config/stores/<ruc>.yaml` is reported as a possible real RUC); the others pass unchanged.

Test: `uv run pytest -q tests/unit/test_check_fixtures.py && uv run python scripts/check_fixtures.py`

## Step 13: the live wrapper requires the clone; the drift script keeps only the SOL file `[worker]`

Files: `deploy/deploy-live.sh`, `tests/deploy/test_deploy_live_args.sh`, `scripts/check_config_drift.py`,
`tests/unit/test_check_config_drift.py`.

Change: `deploy-live.sh` always sets `DIRECTORY_DIR` (`${DIRECTORY_DIR:-$LIVE_ROOT/ops-repo}`) and exits 1 with
`deploy-live: the ops repo clone is missing: <path>` when it is not a folder (except `--print-env`, which prints
it). `deploy.sh` is not changed: other callers keep it optional. `check_config_drift.py` compares only
`sunat_sol.yaml` (patterns `("sunat_sol.yaml",)`; the docstring says why: the cards are not in this repo).

Tests: the live-args test gets the missing-clone case and the always-printed line (seven); the drift tests keep
the `sunat_sol.yaml` cases and drop the store and portal ones.

Test: `bash tests/deploy/test_deploy_live_args.sh && uv run pytest -q tests/unit/test_check_config_drift.py tests/unit/test_deploy_live_args.py`

## Step 14: the words `[inline: spec and manual copy, judgement]`

Files, each only where it names the old place: `specs/02-requirements.md` (R-5.8, R-9.17),
`specs/05-open-questions.md` (D258: part (b) done), `specs/00-constitution.md`, `specs/03-design.md` (the lines on
`deploy.sh` and the store files), `specs/04-tasks.md`, `CLAUDE.md` (Security: the exception), `README.md` (the
`check_config_drift.py` row), `deploy/README.md` (the "until the move" sentences and the drift command at the old
line 189), `deploy/ops-repo/README.md`, `docs/manual/capture.md` (section 2), `docs/manual/host.md`,
`docs/platform-map.md`, `docs/plan-stores-one-place.md` (state: move merged), `src/invoicebot/config/models.py`
and `src/invoicebot/github/probe_text.py` (the `config/stores/<ruc>.yaml` and `config/portals/<clave>.yaml`
wording) with `tests/unit/test_github_probe_text.py`.

Change: R-5.8 says the directory lives in the ops repo, `stores/` and `portals/`, and the bot reads a clone of it;
R-9.17 drops its exception; the manual describes one place; the platform map shows the clone and the deploy's
check; the probe text names `portals/<clave>.yaml`. Then `git grep -nE "config/(stores|portals)"`: every hit left
is in `docs/archive/`, `docs/plan-*.md` or `specs/spikes/` (history) or is fixed here. This step is split into two
commits if it passes the review's size: specs first, then the rest.

Test: `uv run pytest -q tests/unit/test_github_probe_text.py && npx prettier --check specs docs CLAUDE.md README.md deploy/README.md`

## After merge (host steps, each with the owner's GO)

Merged is not deployed. H0 deploys steps 1-9 (PRs 1-3); H1-H6 then switch the host; steps 10-14 follow.

0. **H0, deploy PRs 1-3.** `deploy-live.sh <tag of main>` with no `ops-repo` folder yet: nothing changes for the
   bot. Check: `deploy succeeded`, health answers. Rollback: the deploy's own automatic rollback.
1. **H1, the clone.** `gh repo clone makubexD/mk-invoice-bot-ops "$LIVE_ROOT/ops-repo"` with the existing `gh`
   login. Check: `git -C "$LIVE_ROOT/ops-repo" log -1 --format=%h` prints a commit,
   `ls "$LIVE_ROOT/ops-repo/stores" | wc -l` is the count of the ops repo's `main` (14 today), and the files are
   mode 0644 (R-5.8, `docs/manual/capture.md`). Rollback: remove the folder; with it absent the wrapper leaves
   `DIRECTORY_DIR` unset.
2. **H2, drift.** `diff -r "$LIVE_ROOT/config/stores" "$LIVE_ROOT/ops-repo/stores"` and the same for `portals`. A
   difference is an edit the owner made live: carry it to the ops repo by a pull request there (the `Stores
check` must pass) and let the next deploy update the clone, or drop it if the owner says so. Check: both
   diffs empty. Rollback: none, read only.
3. **H3, the dry check.** Copy `config.yaml` and `sunat_sol.yaml` (no secret) to a scratch folder, then
   `podman run --rm -v "$LIVE_ROOT/ops-repo:/d:ro" -v "<scratch>:/c:ro" <image> python scripts/check_config.py --directory /d /c/config.yaml`
   exits 0. Rollback: none.
4. **H4, the switch.** `deploy-live.sh <current tag>` (a redeploy of the running commit): the script checks the
   clone's `origin/main` snapshot, merges it, then starts the app with `DIRECTORY_DIR` set. Check: `deploy
succeeded`, health answers, and `podman exec <app> ls /app/runtime-directory/stores | wc -l` equals the
   clone's count. Rollback: `mv "$LIVE_ROOT/ops-repo" "$LIVE_ROOT/ops-repo.off"` and redeploy; the wrapper then
   leaves the variable unset and the app reads the live config folder again.
5. **H5, the live proof.** Change one card's harmless field in the ops repo by a pull request (the `Stores check`
   passes), merge it, run `deploy-live.sh --config "$LIVE_ROOT/config/config.yaml"`, and check in the journal that
   the reload happened and in `/admin` (or `portal-test`) that the bot has the change. Revert it the same way.
   Rollback: as H4.
6. **H6, the pin.** The ops repo's pull request that moves the `ref:` of `stores-check.yml` to the deployed commit
   (see Design). Check: `Stores check` is green on it and on `main`.

Then steps 10-14 run (`main` changes only). After step 14 is merged:

7. **H7, deploy PR 5 and retire the old copy.** `deploy-live.sh <tag>`; then move `$LIVE_ROOT/config/stores` and
   `portals` to `*.off` (not deleted). Check: health still answers after `deploy-live.sh --config`. Rollback: move
   them back; nothing reads them, so this is only for the owner's peace of mind. Delete them a week later if
   nothing broke. An image built before step 2 ignores `DIRECTORY_PATH` and would read an empty
   `/app/runtime-config/stores`: a hand rollback to such an image needs the folders put back first.

## Questions answered with the recommended choice

1. **The host reads the private repo with the `gh` login, not a deploy key or a token.** The login is already on
   the host and `git` asks `gh` for the credential at fetch time, so nothing is stored by this plan. What it gives
   up: the fetch works only while the login is valid. An expired login stops the deploy before anything changes,
   which is the safe side; the owner runs `gh auth login` again, or deploys with `DIRECTORY_OFFLINE=1` meanwhile.
2. **The pin moves by the deploying session, one ops pull request after a deploy that touches the checks**, not by
   a bot or on every deploy.
3. **The old live copy is kept for a week (`*.off`), then deleted by the owner.**
4. **`DIRECTORY_DIR` is optional in `deploy.sh` for good and required in `deploy-live.sh` from step 13**, so the
   dev stack, the trial stack, the tests and the disabled `deploy.yml` keep working. If `deploy.yml` is ever
   turned on, its host needs the clone and `DIRECTORY_DIR` in its environment first.
