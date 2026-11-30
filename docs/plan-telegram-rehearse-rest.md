# Plan: T3 `telegram-rehearse-rest`

Roadmap: `docs/plan-telegram.md`, row T3. Branch: `feat/telegram-rehearse-rest`. Decision: D231 (step 1).

T2's live run (`specs/spikes/telegram.md`, 2026-11-23) left eight Telegram checks unrun for want of invoices. With the
9t24 runner (`scripts/regress_telegram.py`, D230) most of them can now run from the terminal, without the owner's
hands. This plan turns each check into a test case with acceptance criteria, adds the one runner feature they need
(reusing an invoice number across steps), runs them live, and records the results. Paths are relative to the repo
root.

## How to review this plan

The test cases are the heart of it. For each one, check that the **acceptance criteria** (AC) say what you consider
"works on Telegram". AC quote the bot's own texts from `src/invoicebot/rules/messages_es.py` (id in brackets) so a
pass is a substring match, not a judgment. `{id}` is the invoice number the bot gave in an earlier step of the same
scenario; `{bot}` is the bot's `@username`, kept out of the repo.

## Test cases

### Run by the session (steps 4 and 5)

| Case | What it proves                                    | Steps (from the owner's Telegram account)                                                                                  | Acceptance criteria                                                                                                                                                                                                        |
| ---- | ------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| TC1  | Flow B photo sent as a file (D222)                | Send photo 2 of the private samples with `as_file`                                                                         | Replies hold `Recibido`, `F014-15160`, `S/ 49.90` and `archivada en` [BR-D10]. **Already passed** in the 9t24 runs (2026-11-30, three times); re-run here as the baseline after the reset.                                 |
| TC2  | A button press on Telegram (D177)                 | Send photo 1 (flow B, the mail waits for review); press `Enviar`                                                           | Before the press: `Revisa el correo de F008-26727` and a `[Enviar]` button. After: a reply holding `F008-26727 archivada en` and `Outlook aceptó el correo` [BR-D10]; no `Ese botón ya no aplica` [BR-S02].                |
| TC3  | A stale button is refused                         | After TC2, press `Enviar` again                                                                                            | The runner reports `no button "Enviar"` (the bot removed the keyboard), or the bot answers `Ese botón ya no aplica` [BR-S02]. Either passes; a second mail must not go out (checked in OneDrive: one `_Sent` folder only). |
| TC4  | `/reprocesar` on an invoice waiting for its files | Send photo 3 (no known portal, waits for files); wait 10 minutes (`reprocess_min_interval_s` 600); send `/reprocesar {id}` | `Vuelvo a intentar el comprobante #{id}.` [REPROCESS_STARTED]; then a fetch round answer again holding `no pude descargar` (the portal is still unknown).                                                                  |
| TC5  | `/reprocesar` refuses a filed invoice             | `/reprocesar {id}` on photo 2's invoice (filed in TC1)                                                                     | `/reprocesar solo sirve para comprobantes que fallaron o que esperan sus archivos.` [REPROCESS_NOT_ALLOWED].                                                                                                               |
| TC6  | `/cancelar` on an invoice still in progress       | Send photo 4 (waits for files); send `/cancelar {id}`                                                                      | `🚫 Cancelado: no registraré el comprobante #{id}.` [CANCELLED_BY_USER]; `/estado {id}` afterwards names a cancelled state.                                                                                                |
| TC7  | `/cancelar` refuses a filed invoice               | `/cancelar {id}` on photo 2's invoice                                                                                      | `ya no se puede cancelar` [CANCEL_LATE].                                                                                                                                                                                   |
| TC8  | The `/cmd@<bot>` form                             | `/estado@{bot} {id}` and `/ayuda@{bot}`                                                                                    | The same answers as `/estado {id}` and `/ayuda` (the help holds `/ayuda: esta lista`); no reply is "unknown command" or silence.                                                                                           |
| TC9  | An XML document sent from Telegram is accepted    | Send the XML of one of the 10 flow B sample folders as a document                                                          | A reply that receives it (`Recibí` [BR-D09] or a filing reply); no `el tipo de archivo no es compatible` [unsupported_type]. The live journal line for the message shows which mime Telegram reported.                     |

### Need the owner (step 6)

| Case | What it proves                                      | What the owner does                                                                                                                          | Acceptance criteria                                                                                                                                                             |
| ---- | --------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| TC10 | A `personal_dni` boleta routes to its flow (BR-R10) | Sends a photo of a boleta made out to the owner's DNI (none in the private samples)                                                          | The summary names the `personal_dni` flow's label and the boleta's serie-número and total; the boleta is filed as that flow files it.                                           |
| TC11 | An XML sent from the phone app (the mime question)  | Sends one sample XML from the Telegram phone app (the runner's Telethon sets `application/xml` itself, so TC9 cannot answer this)            | Accepted as in TC9. The journal shows the mime; if it is `application/octet-stream`, the `.xml` file-name rule (D227) is what accepted it. The answer is recorded in the spike. |
| TC12 | A gap notice reaches the admin on Telegram          | Sends a photo of an invoice from an issuer the bot has no portal for and never saw (gaps survive a reset, so photos 3 and 4 no longer alert) | The admin chat gets the portal-missing alert (`Ya avisé para agregar este portal` [GAP_LINE_PORTAL] or the gap alert with its issue link); `/gaps` lists the new gap.           |

Cases TC10 to TC12 are skipped, and say so in the spike, if the owner has no such invoice; the phase still closes.

## Step 1: D231, roadmap row `[inline: decision text]`

Files: `specs/05-open-questions.md`, `docs/plan-telegram.md`.

- D231 row after D230: T3 runs as scenarios through the 9t24 runner; the test cases and their AC above; the runner
  gains step captures (step 2); TC10 to TC12 need the owner and may be skipped with a note.
- Roadmap row T3: `In progress (plan: docs/plan-telegram-rehearse-rest.md, D231)`.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`

## Step 2: capture a value from a reply and reuse it `[worker]`

Files: `scripts/regress_telegram.py`, `tests/unit/test_regress_telegram.py`.

The invoice number changes on every run, and TC4 to TC8 need it in a later step.

- A step may have `capture: {<name>: <regex with exactly one group>}`. After the step passes, the first match of each
  regex in the step's joined replies is stored under `<name>` for the rest of the scenario; no match is a step
  failure `capture: "<name>" not found`.
- A later step's `text` or `press` value may hold `{<name>}`; it is replaced before the step runs. An unknown name
  is a failure `unknown capture "<name>"` for that step (nothing is sent). Captures never cross scenarios.
- Validation at load: `capture` is a mapping of names (`[a-z_]+`) to strings that compile with `re` and have exactly
  one group; else `ValueError` naming the step and `capture`.
- The report shows each captured name and value under its step.
- Tests (docstrings `D231:`):
  - A step capturing `id` with `#(\d+)` from `Recibido ... #77.` and a later `text: /estado {id}` sends
    `/estado 77`.
  - No match fails the step with `capture: "id" not found` and the scenario stops.
  - `{nope}` in a later step fails it with `unknown capture "nope"` and `perform` is not called for it.
  - Captures from scenario A are not visible in scenario B.
  - Load errors: a regex with no group, with two groups, that does not compile, a name with a capital or a digit
    (parametrized), each naming the step and `capture`.
  - The report lists `id = 77` under the capturing step.

Test: `uv run pytest -q tests/unit/test_regress_telegram.py`

## Step 3: runbook for captures `[inline: operator docs]`

Files: `docs/runbook.md`, `scripts/regress/example.yaml`.

- Section 18: one bullet on `capture` and `{name}` with a two-line example; the example scenario gains a commented
  capture step.

Test: `uv run pytest -q tests/unit/test_regress_telegram.py`

## Step 4: T3 scenarios `[inline: the owner's private samples and bot name stay outside the repo]`

Files: none in the repo; `~/.config/invoicebot-e2e/scenarios/t3/` (new).

- One YAML file per case TC1 to TC9, named `tc<n>-<slug>.yaml`, each with the steps and AC of its row above as
  `expect`/`reject`/`capture`; TC4's 10-minute wait is a step of its own (`text: /estado {id}` with `wait` 660 and
  `idle` 600 is enough, since the runner has no sleep step).
- Dry check: every file loads (`read_scenario`) before step 5.

Test: `cd scripts && uv run python -c 'import pathlib, regress_telegram as r; [r.read_scenario(p) for p in sorted(pathlib.Path.home().joinpath(".config/invoicebot-e2e/scenarios/t3").glob("*.yaml"))]'` exits 0

## Step 5: run TC1 to TC9 live `[inline: live run on the host]`

Files: none in the repo.

- `uv run python scripts/regress_telegram.py --reset ~/.config/invoicebot-e2e/scenarios/t3/*.yaml`.
- TC3: count the `_Sent` folders for F008-26727 with `rclone lsf onedrive:Reembolsos` (exactly one).
- TC9: read the app journal line for the XML message to note the mime.
- A failure is triaged: a scenario mistake is fixed and the case re-run; a bot bug is written up for the backlog
  (not fixed in this phase) and the case is marked failed.

Test: the run exits 0, or every failure is triaged in the spike (step 7).

## Step 6: owner cases TC10 to TC12 `[inline: needs the owner's phone]`

Files: none in the repo.

- Push-notify the owner with the three asks (TC10 boleta to the DNI, TC11 one XML from the phone app, TC12 an
  invoice from a new issuer) and stop until they answer. Check each against its AC through `e2e_telegram.py`
  reads, the journal and `/gaps`. A case with no invoice to hand is skipped with that reason.

Test: each of TC10 to TC12 is passed, failed with a reason, or skipped with a reason.

## Step 7: results `[inline: results write-up]`

Files: `specs/spikes/telegram.md`, `docs/plan-telegram.md`.

- A `## T3 (2026-mm-dd)` section: a table with one row per case, its result (pass / fail / skipped) and the
  evidence (report file name, journal mime, folder count), and any bug found.
- Roadmap row T3: done, with the plan path moved to `docs/archive/` at the finish.

Test: `uv run pytest -q tests/unit/test_rules_parity.py`
