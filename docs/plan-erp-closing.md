# Plan: E9 closing, make the repo private and rename it to mk-invoice-erp

Owner GO 2026-12-09. Roadmap: `docs/plan-erp.md`, E9. The WhatsApp live run is `docs/live-run.md` and is a separate
walk with the owner. This plan is the repo's part: a history scan, the text renames and the switch.

Rules for every step: nothing here changes behavior, a secret value is never printed or committed, and the CLAUDE.md
"Done means" commands pass. The switch itself (the last step) is never run by a lane.

## Every place that names the old repo

Searched on 2026-12-09 (`grep -rIn "mk-invoice-bot\|invoice-bot"` over tracked files, plus `gh api`):

| Place                                                        | Names it how                                                     | Action                                                                                                                |
| ------------------------------------------------------------ | ---------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `pyproject.toml` `name`, `uv.lock` project entry             | `mk-invoice-bot`                                                 | Step 3: rename text                                                                                                   |
| `README.md`, `CLAUDE.md` first line                          | `# mk-invoice-bot`                                               | Step 3                                                                                                                |
| `config/example.yaml:270`                                    | `owner/mk-invoice-bot-ops` (placeholder)                         | Leave: a different, private ops repo                                                                                  |
| `config/example.yaml:291`, `docs/runbook.md:228`             | OneDrive folder `/Backups/mk-invoice-bot`                        | **Do not rename**: the live backup folder; renaming splits the history of dumps                                       |
| `.github/workflows/ci.yml`, `deploy.yml`                     | `GITHUB_REPOSITORY_OWNER` only, no repo name                     | Nothing to change; the image is `ghcr.io/<owner>/invoicebot-app` (not the repo name)                                  |
| `deploy/*.sh`, `deploy/docker-compose.yml`                   | `localhost/invoicebot-app`, project `invoicebot-live`            | Nothing: neither uses the repo name                                                                                   |
| `deploy/systemd/invoicebot-webhook-watch.service:7`          | `INVOICEBOT_REPO=%h/.../invoice-bot`                             | A local path, not the GitHub name; follows the checkout, see "Local paths"                                            |
| `origin` of every worktree and the live checkout             | `https://github.com/makubexD/mk-invoice-bot`                     | GitHub redirects the old URL; fix with `git remote set-url` (step 4)                                                  |
| `gaps.github.repo` in the live `config.yaml`                 | `makubexD/mk-invoice-bot-ops`, a separate private ops repo (D44) | Nothing: that repo and its App installation are not renamed                                                           |
| GitHub secret scanning and push protection                   | on today (public repo)                                           | Lost when the repo goes private on a Free account; gitleaks in CI (after the push) is what is left: owner decision O3 |
| GitHub App installation, webhooks, branch protection, labels | follow the repo's id                                             | Survive a rename; check once after (step 4)                                                                           |
| GitHub Pages / privacy URL                                   | **none exists** (`gh api .../pages` answers 404)                 | O2: the privacy page URL Meta needs is a missing item                                                                 |
| `mk-sunat-api` git dependency                                | `github.com/makubexD/mk-sunat-api` (public)                      | Nothing: another repo, public, unaffected by this one going private                                                   |
| Specs, archived plans, `tests/` fixtures                     | the name inside prose and test data                              | Leave: history, not references                                                                                        |

## What stays public

Nothing of this repo stays public. The privacy page Meta requires must live somewhere that is not this repo: a
separate public repo or a static host (O2). Until the owner names it, going private waits.

## Order that keeps CI and deploys working

1. Scan the history for secrets (step 1). A hit means rotate first, then decide.
2. Text renames and the guard test (steps 2 and 3), merged while the repo is still public.
3. Rename on GitHub, then make private, then fix remotes (step 4): rename first, because the old URL redirects and
   CI/GHCR keep working; going private last, since it ends anonymous clones and any public badge.
4. A deploy after the rename is the proof; nothing pushes by repo name.

## Step 1: Scan the history for secrets `[worker]`

Before running it, fetch the closed pull requests' heads (`git fetch origin '+refs/pull/*/head:refs/remotes/origin/pr/*'`)
and a full clone (a shallow one is refused); commits that were force-pushed away and are in no ref cannot be scanned.
CI's gitleaks job scans only the commits of a push or pull request, so it is no full-history second opinion: for one,
run `gitleaks git` over the full clone locally. The script has no rule for secrets known only by name
(`sol_password`, `client_secret`, the Perunio key): they matched code, not values, so gitleaks's generic rules are the
check for those. It exits 2 when git could not be read in full.

Files: `scripts/history_scan.py`, `tests/unit/test_history_scan.py`.

A script that walks `git log -p --all` and reports, per commit and file, the name of each pattern that matched: an age
secret key (`AGE-SECRET-KEY-1`), a PEM private key block, a GitHub token (`ghp_`, `github_pat_`, `ghs_`), a Telegram
bot token, a Slack token, an AWS key id, a Google API key, OAuth secret and refresh token, a Microsoft refresh token, a Meta access token, an LLM key and a
long `Authorization: Bearer` value. It prints the commit, the path and the pattern name, never the matched text. Exit 1
when anything matched, 0 when clean, 2 when the history could not be read in full (not a repository, a shallow clone, git
failing); it always includes the root commit and merge diffs. A
`--allow <sha:path>` list records reviewed false positives.

Tests, in a temporary git repository with synthetic fake tokens: a clean history exits 0; a commit that added and a
later commit that deleted a fake `ghp_` token still exits 1 and names the first commit; the output never contains the
token text; an allowed `sha:path` is not reported.

Test: `uv run pytest -q tests/unit/test_history_scan.py`.

## Step 2: A guard on the old name `[worker]`

Files: `tests/unit/test_repo_name.py`.

One test that lists every tracked file outside `specs/`, `docs/archive/`, `docs/plan-*.md` and `tests/` containing
`mk-invoice-bot`, and expects exactly the two places that must keep it (the OneDrive backup folder in
`config/example.yaml` and `docs/runbook.md`, and the ops-repo placeholder) once step 3 has run. It fails with the path
when a new reference appears, so the rename stays complete.

Test: `uv run pytest -q tests/unit/test_repo_name.py`.

## Step 3: Rename the text `[worker]`

Files: `pyproject.toml`, `uv.lock`, `README.md`, `CLAUDE.md`.

`mk-invoice-bot` becomes `mk-invoice-erp` in the project name (then `uv lock` rewrites only its own entry), the README
title and CLAUDE.md's first line. The OneDrive backup folder and the ops-repo placeholder stay. Check `uv sync` and
that `uv run invoicebot --help` still runs. Existing checkouts and worktrees keep the old `mk_invoice_bot` dist-info
until `uv sync` (exact) is run in them (the console script name is `invoicebot`, unchanged).

Test: `uv run pytest -q tests/unit/test_repo_name.py tests/unit/test_docs.py`.

## Step 4: The switch, by the owner `[inline: owner decides, irreversible-ish]`

Files: none. Not run by a lane; run in this order, with the history scan clean and the privacy page placed (O2).

```sh
gh repo rename mk-invoice-erp --repo makubexD/mk-invoice-bot --yes     # the old URL keeps redirecting
git remote set-url origin https://github.com/makubexD/mk-invoice-erp.git   # once for the shared `.git/config` of the worktrees; a separate live clone needs its own
gh repo edit makubexD/mk-invoice-erp --visibility private --accept-visibility-change-consequences
gh run list --repo makubexD/mk-invoice-erp --limit 3                    # CI still runs
```

Then, once: a deploy (`deploy/deploy-live.sh`, see `deploy/README.md`) proves that pulling from the new origin and building locally
still work; CI on a new PR proves Actions still
run; the worktrees under `invoice-bot-wt/` keep working with the new
`origin`. Reverse a wrong visibility with `--visibility public`; a rename is reversed by renaming back.

Test: `plan-next --check docs/plan-erp-closing.md`.

## Local paths

The checkout directory (`.../Development/invoice-bot`), the worktree parent (`invoice-bot-wt`) and the Claude memory
folder name are local paths. They do not need to change for the GitHub rename. Renaming them would break the live
systemd unit's `INVOICEBOT_REPO`, every worktree's `.git` file and the memory path: leave them.

## Owner items (one line each)

- O1: a decision on Actions minutes once private: there are about 290 CI runs and about 2,500 billed minutes a week, so
  the 2,000 free minutes a month of a Free private repo last under a week. Choose a paid plan or a spending limit, path
  filters or a lighter PR CI; self-hosted runners are forbidden by `ci.yml` today.
- O2: where the public privacy page will live (no GitHub Pages site exists today).
- O3: accept losing GitHub secret scanning and push protection, or add a local pre-push gitleaks hook.
- O4: the go-ahead after step 1 reports clean (or a decision on each hit).
