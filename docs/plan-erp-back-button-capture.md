# "Volver" phase 8: Capture and the kernel's own questions (R-K46)

Roadmap and mechanism: `docs/plan-erp-back-button.md`. Screens: `docs/mockups-back-button.md`, section "Capture
(invoices) and the kernel" (approved by the owner 2026-12-20; every screen below has its mock-up row). Capture is not
an ERP module, so there is no focus trail: each "Volver" is one button that runs an action which already exists, or
the kernel's summary. All new tests have an `R-K46` docstring. Test files: `tests/unit/` and `tests/integration/`.

## What this phase builds

| Screen                      | "Volver" goes to                                           |
| --------------------------- | ---------------------------------------------------------- |
| BR-E09 value prompt         | the field picker (the existing `edit` press)               |
| Pending list (K-015, K-016) | the day's summary (K-012), recomputed as it is now (R-K46) |

## What this phase leaves for a later one (decide with the owner)

- **Field picker to the summary.** The summary is posted once (`post_summary` refuses a second post) and the
  `ask`/`edit` handlers hold no `Config`, so a re-post needs its own path through `pipeline/`. Not built here.
- **"Después" on the portal, captcha, fetch, delivery and bounce questions.** Each is a separate question with its own
  state and expiry; one PR each, after the owner picks the wording.
- **Parked invoice.** On an invoice parked (PENDING_USER) under BR-R03 or BR-R04, a value button of BR-E09 still answers
  and unparks it, but "Volver" (the `edit` press) gets BR-S02, as [Corregir] does today (`VALID_STATES` and
  `_resumes_parked` in `pipeline/actions.py`). Known shortcut; letting `edit` resume a parked invoice that has a field
  pinned is a change to `actions.py` for the owner to decide.
- BR-R03/R04/R09/D06, S10, E03, V02/03/06 and K-010/K-011 keep "Cancelar" and "Descartar" (no change, as in the table).

## Step 1: the button text `[inline: copy]`

Files: `src/invoicebot/kernel/texts_es.py`, `src/invoicebot/rules/messages_es.py`.
`BUTTON_BACK = "K-116"` in the kernel (text "Volver", labelled like `BUTTON_PENDING`), and `BUTTON_BACK = "Volver"` next to
`BUTTON_CANCEL` in `rules/messages_es.py`. Test: `uv run pytest -q tests/unit/test_kernel_texts.py` if it exists, else
the Step 3 tests.

## Step 2: BR-E09 carries "Volver" `[worker]`

Files: `src/invoicebot/pipeline/field_ask.py`, `tests/unit/test_field_ask.py`.
`field_prompt` appends one last button `Button(id=button_id(invoice_id, EDIT_ACTION), title=BUTTON_BACK)` after the value
buttons (import `EDIT_ACTION` from `invoicebot.pipeline.questions`, `BUTTON_BACK` from `rules.messages_es`; check that
`questions` does not import `field_ask`, else take the constant from where `actions.py` gets it). The press id is the
one `_edit_cancel` builds, so `actions._edit` answers it with the picker. Cases (R-K46 docstrings):

1. a prompt with 3 values has 4 buttons and the last is "Volver" with the `edit` press id of that invoice;
2. a prompt with no likely values has exactly the one "Volver" button;
3. the value buttons keep their ids and order.
   Test: `uv run pytest -q tests/unit/test_field_ask.py`.

## Step 3: the pending list's "Volver" and the summary again `[worker]`

Files: `src/invoicebot/kernel/summary.py`, `src/invoicebot/kernel/front_door.py`, `tests/integration/test_kernel_summary.py`.
In `summary.py`: move the body building of `Summary._decide` (the lines, the `named` list, the K-012 text and its
"Ver pendientes" button) into a module function `compose_summary(conn, registry, texts, scope, areas, day, settings,
services) -> tuple[str, tuple[Button, ...]] | None` (None when no line); `_decide` calls it and keeps its own
`k_notice_sent` insert. Add `answer_summary(conn, msg, registry, texts, services)` which computes the sender's areas
and scope exactly as `answer_pending` does, composes today's summary, and queues it with rule id `K-012`; with no line
it queues K-016 (nothing pending). Add `BACK_PRESS = "k_back"` and `is_back_press(button_id)`. In `answer_pending` append
`Button(id=BACK_PRESS, title=texts[texts_es.BUTTON_BACK])` after the rows (the list keeps 9 rows plus it, within 10;
`K-016` carries it too). In `front_door.py`: `_kernel_press` returns `ShowSummary()` for the back press (a new
`Decision` beside `ShowPending`, handled in `_own_press` like it). Cases:

1. the pending list's last button is "Volver" with `k_back`, also on the nothing-pending answer;
2. pressing `k_back` queues a K-012 message with the "Ver pendientes" button and today's lines;
3. pressing `k_back` with nothing open queues K-016;
4. a held press for another person is not answered (same lock and `store_inbound` guard as the pending press).
   Test: `uv run pytest -q tests/integration/test_kernel_summary.py tests/unit/test_kernel_front_door.py`.

## Finish

Own tests above, then `uv run ruff check src tests scripts migrations && uv run ruff format --check src tests scripts
migrations`, `uv run mypy src`, `uv run lint-imports`. Add one line to R-K46 in `specs/erp/mvp0/spec.md` saying
capture's BR-E09 and the pending list have it, and the two leftovers above. `docs/plan-erp-back-button.md`, phase 8 row:
"8a done, 8b open".
