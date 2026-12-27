# Roadmap: store knowledge in one place

The owner asked on 2026-12-27 for one place for what the bot knows of a store ("we just need one place unless you
can argue why the 2 places") and agreed to the ops repo as that place. The owner also asked for the work to be cut
so that several sessions can build at once without touching the same file.

Two decisions carry it, both written in `specs/05-open-questions.md`:

- **D257, the joins.** A learned link closes its issuer's `PORTAL_MISSING` gap, a store card and a learned link
  coexist, an open gap is named again in the daily digest, and `PARSER_MISS` closes.
- **D258, the move.** The store cards and portal files move to the ops repo, next to the learned links.

## What was found (2026-12-27)

- The ops repo (private, D44) holds the gap issues and, since D255, `learned_links/<ruc>.json`. This repo holds 14
  store cards (`config/stores/`) and 9 portal files (`config/portals/`, 4 `active`, 5 `todo`).
- The two were never joined. An approved learned link did not close the issuer's `PORTAL_MISSING` gap: ops issue
  #6 stayed open after capture #112. `qr_link` skipped every issuer that has a store card
  (`fetchers/qr_link.py`, `store_rucs`), also one whose portal is only `todo`.
- A non-digest gap was alerted when raised and again only when a new receipt hit it. Ops issues #2, #3, #6 and #7
  (`PORTAL_MISSING`) and #5 (`PARSER_MISS`) have been open since November. `PARSER_MISS` had no way to close.

## Phases and lanes

A lane touches only the files its plan lists. No file is in two lanes: a file two lanes would need is in the docs
phase or in the last phase. The three lanes of phase 1 run at the same time.

| Phase | Lane       | Plan                                  | Branch                      | Files                                                                                                                                                                 | State               |
| ----- | ---------- | ------------------------------------- | --------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------- |
| 0     | docs       | this file                             | `docs/stores-one-place`     | `specs/02`, `specs/05`, `specs/06`, `docs/platform-map.md`, `docs/manual/capture.md`, the plan files                                                                  | done, 2026-12-27    |
| 1     | A, gaps    | `docs/plan-stores-one-place-gaps.md`  | `capture/stores-gaps`       | `pipeline/gaps.py`, `store/gaps.py`, `pipeline/fetch.py`, `pipeline/extract.py` and their four tests                                                                  | merged, PR #756     |
| 1     | B, fetch   | `docs/plan-stores-one-place-fetch.md` | `capture/stores-fetch`      | `fetchers/qr_link.py`, `app.py`, `tests/unit/test_fetchers_qr_link.py`, `tests/unit/test_app_wiring.py`                                                               | merged, PR #755     |
| 1     | C, ops     | `docs/plan-stores-one-place-ops.md`   | `capture/stores-ops`        | `deploy/ops-repo/` (two new files), `deploy/README.md` (one section), `tests/unit/test_ops_stores_check.py`, `tests/unit/test_repo_name.py`, then the ops repo itself | merged, PR #754     |
| 1     | D, expense | none (built before this roadmap)      | `erp/proof-saved-text-1227` | `modules/expenses/` (GA-057, "Archivo guardado")                                                                                                                      | merged, PR #752     |
| 2     | move       | `docs/plan-stores-one-place-move.md`  | `capture/stores-move`       | deploy scripts, `scripts/check_config.py`, `scripts/check_fixtures.py`, CI, `config/stores`, `config/portals`, R-5.8, R-9.17, the manual                              | planned, 2026-12-27 |

What changed from the first lane map, after reading the code:

- Lane A does not touch `pipeline/reevaluate.py` or `pipeline/link_learning.py`. It needs `pipeline/fetch.py` (the
  place a receipt is known to have come by a link) and `pipeline/extract.py` (the place a receipt is read whole).
  The reason is an import cycle: `reevaluate` imports `resume`, which imports `fetch`, so the fetch step cannot
  call the re-check.
- Lane B needs no test of the fetch step, so `tests/integration/test_pipeline_fetch.py` belongs to lane A alone.
- Lane C's two files under `deploy/ops-repo/` are new, beside the ops repo's existing workflow source. Its last
  part is two pull requests in the ops repo, not in this one.

## Rules for the lanes

- The lanes are run by the lane sessions the coordinator already keeps in tmux, each from a brief in
  `invoice-bot-wt/backlog/` (owner, 2026-12-27: no session is opened by hand). A lane works in its own worktree:
  a clean tree, `git fetch origin`, `git switch -c <the lane's branch> origin/main`, then `uv sync --frozen`,
  since an old `.venv` can lag `uv.lock`. The briefs go out only after the docs phase is merged, because the
  plans and D257 and D258 reach `main` with it.
- A lane changes code and tests only. Every spec and doc line of D257 is already merged by the docs phase, so no
  lane opens `specs/` or `docs/` (lane C's `deploy/ops-repo/README.md` is its own new file, and it alone edits
  one section of `deploy/README.md`). A lane that finds a spec line wrong stops and says so.
- No lane adds a migration, a config key or a dependency.
- Only lane A needs Postgres. Lanes B and C run unit tests only. Lane A uses the `TEST_DATABASE_URL` of the
  worktree it runs in, and checks before step 1 that this database is at `main`'s schema (`CLAUDE.md`, Commands).
- Each lane's finish is its own review, pull request and merge (`skills/next/SKILL.md`). The finish does not edit
  this roadmap, so that three finishes never meet in one file: the state column is updated by the session that
  starts phase 2.
- Nothing is deployed by a lane. Each plan's "After merge" lists what waits for the owner's GO.

## Phase 2, the move (done 2026-12-27: live on the ops repo clone, cards removed from this repo)

Written as `docs/plan-stores-one-place-move.md` (A, B and C are merged). It runs alone, so it may touch any
file. Its scope, from D258:

- The host gets a clone of the ops repo, and the bot reads `stores/` and `portals/` from it. How the clone is
  kept current (the deploy script pulls and checks it, as it checks a config today) and how the host is allowed to
  read a private repository are that plan's first questions.
- `scripts/check_config.py` and the deploy scripts take the directory's place as an argument.
- `config/stores/`, `config/portals/`, the real-RUC exception in `scripts/check_fixtures.py` and its line in R-9.17
  leave this repo. R-5.8 and section 2 of `docs/manual/capture.md` then describe one place.
- The pin in the ops repo's check moves with each deploy, and the plan says who moves it.
- Host steps, each with the owner's GO.

## Questions answered with the recommended choice

The owner asked that a plan's questions take the recommended answer. Any of them can be overruled.

1. **Invoices waiting under a gap that a learned link closes are not sent back by the bot.** Each keeps its
   [Reintentar]. Sending them back at every start would repeat the "resumed" message for a receipt the link
   cannot serve. What this gives up: once the link closed the gap, a store card with an `active` portal deployed
   later does not resume them either, because the re-check at a start reads only open gaps.
2. **The reminder is a line in the daily digest**, every `gaps.realert_days` (7), for every open gap of a
   non-digest kind. No new message text. On live this names the four open `PORTAL_MISSING` gaps at the first
   08:00 after the deploy, then every 7 days until each is fixed, closed or ignored (`/gap ignorar`). An issuer
   served by a taught portal (D219) keeps its gap, so it is named until the owner ignores it.
3. **`PARSER_MISS` closes when a receipt of that issuer is read whole.** A later unreadable receipt opens it
   again: one is enough then, not two, because a close does not reset the gap's count.
4. **`qr_link` runs for a store whose card names a `todo` or `broken` portal**, and stands aside for an `active`
   portal or `manual`. A QR link on the host of a portal file, a `todo` one included, is still `qr_url`'s and is
   not learned from: lane B does not change that.
5. **The ops repo's check is pinned to a commit of this repo**, not to a tag: a commit cannot move. It starts as
   the head of `main` on the day lane C writes the workflow.
6. **`sunat_sol.yaml` stays in this repo.** It is a site's settings, not store knowledge.
7. **Choza Náutica gets no store card.** Its link is learned at its next receipt (D256), and with lane A live that
   receipt also closes ops issue #6. If the receipt comes before lane A is deployed, the issue is closed by hand.
