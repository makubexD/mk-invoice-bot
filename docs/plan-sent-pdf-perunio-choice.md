# Plan: flow B, the sender chooses Perunio when the XML is not found (D261, phase 3)

Phases 1 (#796) and 2a (#797) merged: a digital PDF the sender sends is the document and flow B looks only for the
XML. Left (brief 1228-1634, point 4): when the XML is not found, the sender is asked once with two choices, "try
Perunio" (paid; only after SUNAT code 1) or send the XML. This amends E-D018 (flow B without Perunio): Perunio runs in
flow B only on the sender's choice, never from the chain.

## Design

- The choice is stored per invoice in flow data (`perunio_chosen`). Flow B does not list `perunio`. For an invoice
  whose flag is set the fetch handler runs a flow whose fetchers are `[perunio]` only: `/perunio` starts a new fetch
  round (`retry_documents`), so no earlier attempt counts, and nothing else (mailbox, portal) runs again. That also
  keeps the D259 early order and the D260 mailbox first-look out of this run.
- Perunio asks for the invoice's own missing kinds (`required_docs` after `without_held_pdf`: `xml`), not the saved
  flow's: the held PDF is neither paid for nor replaced. The app registers a separate Perunio fetcher fixed to `{xml}` for this case, and the job's registry keeps `perunio` only when the round's flow lists it, so D260's mailbox-then-Perunio turn never reaches an unchosen Perunio. A spent choice (`perunio_tried`) is not offered again and later rounds run the configured chain.
- The app builds a Perunio fetcher for a flow that requires an XML and does not list it only when a flow that listed it
  would be built: a real SUNAT port and the Perunio key (R-9.6, E-D660). The offer depends on the same test, so
  "in the registry" means "can run".
- Offered by BR-F07 (a third button, `/perunio <id>`, next to Reintentar and Anular) only when: the invoice held a
  digital PDF, the flow does not list perunio, perunio is in the flow's registry, SUNAT answered code 1 and the choice
  was not made yet. WhatsApp allows three buttons.
- The press (the invoice's sender, or an admin) sets the flag and starts the round.
- The fetched PDF never replaces the sent one on this path (Perunio asks for the XML only).
- E-D018 was never tested live: the first press is that test (Perunio may return nothing for an invoice addressed to
  the employer's RUC and spend a credit). Say so in the PR's RECON NOTE.

## Step 1: specs and docs first `[inline: spec text]`

Files: `specs/05-open-questions.md` (D261 phase 3, E-D018 amended), `specs/erp/mvp1/spec.md` (E-D018 note),
`specs/02-requirements.md` (R-5.1), `specs/06-business-rules.md` (BR-F07's third button and line; the new rule row for
the press reply and the "already tried" reply), `docs/architecture.md`, `docs/platform-map.md`, `docs/manual/sunat.md`.

Test: `uv run pytest -q tests/unit/test_docs.py`

## Step 2: choice flag, flow overlay and registry `[inline: design]`

Files: `src/invoicebot/store/flow_b.py` (`PERUNIO_CHOSEN`), `src/invoicebot/pipeline/flow_docs.py`
(`with_chosen_perunio`: fetchers `[perunio]` when the flag is set), `src/invoicebot/pipeline/fetch.py` (apply it after
`without_held_pdf`), `src/invoicebot/app.py` (`_flow_registry` builds perunio for an xml flow under the real-port and
key test; `_kinds_now` reads the invoice's effective flow), `tests/integration/test_pipeline_fetch.py`, the app
registry test.

Cases: flag set, chain run is Perunio alone, asked for `{xml}`, stored PDF unchanged; flag unset, unchanged; flow
already lists perunio, no change; SUNAT not code 1, Perunio still gated (D250); fake port or no key, no Perunio in an
xml flow's registry.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py`

## Step 3: the `/perunio <id>` button command `[inline: design]`

Files: `src/invoicebot/channels/buttons.py` (D190 entry), `src/invoicebot/pipeline/commands.py` (`_perunio`: invoice
is the sender's or an admin's target, state `MANUAL_REQUIRED`, offer conditions hold, sets the flag, `retry_documents`;
check no `perunio` command exists), `src/invoicebot/rules/messages_es.py` and `src/invoicebot/rules/catalog.py` (reply
texts, button title, help line), `tests/unit/test_channels_buttons.py`, `tests/integration/test_pipeline_commands.py`.

Cases: valid press sets the flag and queues a fetch; a second press says it is already tried; another state, refused
with the state; another sender refused; no id is not a button.

Test: `uv run pytest -q tests/unit/test_channels_buttons.py tests/integration/test_pipeline_commands.py tests/unit/test_rules_parity.py`

## Step 4: BR-F07 offers the choice `[inline: design]`

Files: `src/invoicebot/pipeline/fetch.py` (`_exhausted` adds the button and one text line when the offer holds),
`src/invoicebot/rules/messages_es.py`, `tests/integration/test_pipeline_fetch.py`.

Cases: digital PDF held, XML missing, code 1, perunio in registry, not chosen: three buttons and the line; SUNAT not
code 1, flow lists perunio, already chosen, flow A, or no sent PDF: no offer.

Test: `uv run pytest -q tests/integration/test_pipeline_fetch.py tests/unit/test_messages_es.py tests/unit/test_rules_parity.py`
