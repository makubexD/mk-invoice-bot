# Plan: E9 closing, make the repo private and rename it to mk-invoice-erp

Owner GO 2026-12-09. Roadmap: `docs/plan-erp.md`, E9. The WhatsApp live run is `docs/live-run.md` and is a separate
walk with the owner. This plan is the repo's part: a history scan, the text renames and the switch.

Rules for every step: nothing here changes behavior, a secret value is never printed or committed, and the CLAUDE.md
"Done means" commands pass. The switch itself (the last step) is never run by a lane.

## Every place that names the old repo

Searched on 2026-12-09 (`grep -rIn "mk-invoice-bot\|invoice-bot"` over tracked files, plus `gh api`):

| Place                                                        | Names it how                                          | Action                                                                                    |
| ------------------------------------------------------------ | ----------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| `pyproject.toml` `name`, `uv.lock` project entry             | `mk-invoice-bot`                                      | Step 3: rename text                                                                       |
| `README.md`, `CLAUDE.md` first line                          | `# mk-invoice-bot`                                    | Step 3                                                                                    |
| `config/example.yaml:270`                                    | `owner/mk-invoice-bot-ops` (placeholder)              | Leave: a different, private ops repo                                                      |
| `config/example.yaml:291`, `docs/runbook.md:228`             | OneDrive folder `/Backups/mk-invoice-bot`             | **Do not rename**: the live backup folder; renaming splits the history of dumps           |
| `.github/workflows/ci.yml`, `deploy.yml`                     | `GITHUB_REPOSITORY_OWNER` only, no repo name          | Nothing to change; the image is `ghcr.io/<owner>/invoicebot-app` (not the repo name)      |
| `deploy/*.sh`, `deploy/docker-compose.yml`                   | `localhost/invoicebot-app`, project `invoicebot-live` | Nothing: neither uses the repo name                                                       |
| `deploy/systemd/invoicebot-webhook-watch.service:7`          | `INVOICEBOT_REPO=%h/.../invoice-bot`                  | A local path, not the GitHub name; follows the checkout, see "Local paths"                |
| `origin` of every worktree and the live checkout             | `https://github.com/makubexD/mk-invoice-bot`          | GitHub redirects the old URL; fix with `git remote set-url` (step 4)                      |
| `gaps.github.repo` in the live `config.yaml`                 | the issue tracker's `owner/name`                      | Owner value: change it in the same minute as the rename (O1)                              |
| GitHub App installation, webhooks, branch protection, labels | follow the repo's id                                  | Survive a rename; check once after (step 4)                                               |
| GitHub Pages / privacy URL                                   | **none exists** (`gh api .../pages` answers 404)      | O2: the privacy page URL Meta needs is a missing item                                     |
| `mk-sunat-api` git dependency                                | `github.com/makubexD/mk-sunat-api`                    | Another repo, not renamed here; CI needs read access to it once this repo is private (O3) |
| Specs, archived plans, `tests/` fixtures                     | the name inside prose and test data                   | Leave: history, not references                                                            |

## What stays public

Nothing of this repo stays public. The privacy page Meta requires must live somewhere that is not this repo: a
separate public repo or a static host (O2). Until the owner names it, going private waits.

## Order that keeps CI and deploys working

1. Scan the history for secrets (step 1). A hit means rotate first, then decide.
2. Text renames and the guard test (steps 2 and 3), merged while the repo is still public.
3. Rename on GitHub, then make private, then fix remotes (step 4): rename first, because the old URL redirects and
   CI/GHCR keep working; going private last, since it can break unauthenticated clones such as the `mk-sunat-api`
   dependency and any public badge.
4. A deploy after the rename is the proof; nothing pushes by repo name.

## Step 1: Scan the history for secrets `[worker]`

Files: `scripts/history_scan.py`, `tests/unit/test_history_scan.py`.

A script that walks `git log -p --all` and reports, per commit and file, the name of each pattern that matched: an age
secret key (`AGE-SECRET-KEY-1`), a PEM private key block, a GitHub token (`ghp_`, `github_pat_`, `ghs_`), a Telegram
bot token, a Slack token, an AWS key id, a Google API key and a long `Authorization: Bearer` value. It prints the
commit, the path and the pattern name, never the matched text. Exit 1 when anything matched, 0 when clean. A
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
that `uv run invoicebot --help` still runs (the console script name is `invoicebot`, unchanged).

Test: `uv run pytest -q tests/unit/test_repo_name.py tests/unit/test_docs.py`.

## Step 4: The switch, by the owner `[inline: owner decides, irreversible-ish]`

Files: none. Not run by a lane; run in this order, with the history scan clean and the privacy page placed (O2).

```sh
gh repo rename mk-invoice-erp --repo makubexD/mk-invoice-bot --yes     # the old URL keeps redirecting
git remote set-url origin https://github.com/makubexD/mk-invoice-erp.git   # in every checkout and worktree
# edit gaps.github.repo in the live config.yaml, then reload (runbook, config reload)
gh repo edit makubexD/mk-invoice-erp --visibility private --accept-visibility-change-consequences
gh run list --repo makubexD/mk-invoice-erp --limit 3                    # CI still runs
```

Then, once: a deploy with `deploy-main.sh` and a gap issue comment prove the GitHub App still reaches the repo; the
`mk-sunat-api` dependency still resolves in CI (O3); the worktrees under `invoice-bot-wt/` keep working with the new
`origin`. Reverse a wrong visibility with `--visibility public`; a rename is reversed by renaming back.

Test: `plan-next --check docs/plan-erp-closing.md`.

## Local paths

The checkout directory (`.../Development/invoice-bot`), the worktree parent (`invoice-bot-wt`) and the Claude memory
folder name are local paths. They do not need to change for the GitHub rename. Renaming them would break the live
systemd unit's `INVOICEBOT_REPO`, every worktree's `.git` file and the memory path: leave them.

## Owner items (one line each)

- O1: the new `gaps.github.repo` value goes into the live `config.yaml` at the moment of the rename.
- O2: where the public privacy page will live (no GitHub Pages site exists today).
- O3: a read token or deploy key for the private `mk-sunat-api` so CI can fetch it, if that repo stays private.
- O4: the go-ahead after step 1 reports clean (or a decision on each hit).
