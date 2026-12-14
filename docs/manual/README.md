# Operator manual

One manual for running the bot and the ERP on the live host. One page per topic; a procedure lives in one page and
the others link to it. Deploys, rollback and the host layout are in [`deploy/README.md`](../../deploy/README.md), which
stays the home of everything about the image and the stack.

A docs test (`tests/unit/test_docs_manual.py`) fails when a page is missing from this index, a link or anchor is
broken, or a page names a script, an `invoicebot` command or a `deploy/` file that no longer exists.

## Pages

| Page                             | What it covers                                                                                 |
| -------------------------------- | ---------------------------------------------------------------------------------------------- |
| [turn-on.md](turn-on.md)         | The order to turn the ERP modules on, and what each one needs first                            |
| [live-run.md](live-run.md)       | The live-run script: every step to try in the chat, who does it                                |
| [handover.md](handover.md)       | The owner's handover: what is built, off or open                                               |
| [accounts.md](accounts.md)       | Re-authorize Google and Microsoft, rotate secrets and the GitHub App key                       |
| [capture.md](capture.md)         | Portals and stores, the Excel template, gap issues, mail modes, forgetting an invoice, bounces |
| [sunat.md](sunat.md)             | The padrón, Perunio, the SUNAT port                                                            |
| [channels.md](channels.md)       | The Telegram bot, the WhatsApp webhook and a new Business Account                              |
| [erp-modules.md](erp-modules.md) | Day-to-day settings and procedures of each ERP module                                          |
| [host.md](host.md)               | Restore a backup, Postgres down, what to look at when something is stuck                       |
| [rehearsal.md](rehearsal.md)     | Rehearse without WhatsApp, live checks, start from zero, live regression, what CI runs         |
| [security.md](security.md)       | Security notes: the input surface and what is open                                             |
| [load.md](load.md)               | Load, limits and failure behavior of the live path                                             |

## How-to cards

Each role has a card in the chat: `/guia_admin`, `/guia_compras`, `/guia_embarques`, `/guia_recibos`, `/guia_gastos` and `/guia_ventas`. Who gets which, and where
the owner rewords them in `/admin`, is in [erp-modules.md](erp-modules.md#how-to-cards-r-k41).

## Conventions

Every procedure runs from the repo checkout on the live host. Two shell variables are used throughout:

```sh
LIVE_ROOT="$HOME/.local/share/invoicebot"
APP=$(podman ps -q --filter label=com.docker.compose.project=invoicebot-live \
    --filter label=com.docker.compose.service=app)
```

**Reload** means `./deploy/deploy-live.sh --config "$LIVE_ROOT/config/config.yaml"`. It checks the config, installs
it and sends `SIGHUP`. The app then loads the whole config again: `config.yaml`, `stores/`, `portals/` and the
secrets. A bad config is refused: the app keeps running on the old one and the admins get BR-O05 with the reason. A
good one restarts the app on the new config (D155). Every start rechecks the open gaps (D156, D157).

Section numbers such as `§19` are the old runbook's (the specs and plans say "the runbook"); they stay in the headings so older plans and decisions still
find their section.

## Manual because of SUNAT

Marked here once; each row links to the page that holds the procedure. Real SUNAT lookups themselves are a setting
(`sunat.port: mk_sunat`), not a manual step.

| Step                                                | Why it is manual                                                                                       | Where                                                                                                              |
| --------------------------------------------------- | ------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------ |
| First padrón download, and the disk check before it | The weekly refresh is automatic; the first RUC file (about 395 MB ZIP) is fetched once by the operator | [§9](sunat.md#9-refresh-the-padrón-by-hand)                                                                        |
| Paid PDF and XML downloads (Perunio)                | An API key and credits the owner buys                                                                  | [§20](sunat.md#20-perunio-r-s6-r-s7-e-d018)                                                                        |
| Turning real lookups on                             | The owner's choice; until then the port is a fake                                                      | [turn-on §1](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module), [§22](sunat.md#22-sunat-port-r-s1-r-s4-r-s5) |
| A supplier missing from the SUNAT list              | Saved "sin verificar" until the list is refreshed                                                      | [turn-on §1](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module)                                               |
| A document that cannot be downloaded                | Sent as a photo, PDF or XML ("Ya la tengo")                                                            | [turn-on §1](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module)                                               |
| Fetch by key through SOL                            | Not offered yet (E-D015)                                                                               | [§20](sunat.md#20-perunio-r-s6-r-s7-e-d018)                                                                        |
| The guide and the export invoice                    | Issued in SOL by hand; the bot's own issuing (E6d) is off and has only a fake issuer so far            | [turn-on §8](turn-on.md#8-exports-embarques)                                                                       |
