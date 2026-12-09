# Operator manual

One manual for running the bot and the ERP on the live host. One page per topic; a procedure lives in one page and
the others link to it. Deploys, rollback and the host layout are in [`deploy/README.md`](../../deploy/README.md), which
stays the home of everything about the image and the stack.

A docs test (`tests/unit/test_docs_manual.py`) fails when a page is missing from this index, a link or anchor is
broken, or a page names a script, an `invoicebot` command or a `deploy/` file that no longer exists.

## Pages

| Page | What it covers |
|---|---|
| [turn-on.md](turn-on.md) | The order to turn the ERP modules on, and what each one needs first |
| [live-run.md](live-run.md) | The live-run script: every step to try in the chat, who does it |
| [handover.md](handover.md) | The owner's handover: what is built, off or open |
| [accounts.md](accounts.md) | Re-authorize Google and Microsoft, rotate secrets and the GitHub App key |
| [capture.md](capture.md) | Portals and stores, the Excel template, gap issues, mail modes, forgetting an invoice, bounces |
| [sunat.md](sunat.md) | The padrón, Perunio, the SUNAT port |
| [channels.md](channels.md) | The Telegram bot, the WhatsApp webhook and a new Business Account |
| [erp-modules.md](erp-modules.md) | Day-to-day settings and procedures of each ERP module |
| [host.md](host.md) | Restore a backup, Postgres down, what to look at when something is stuck |
| [rehearsal.md](rehearsal.md) | Rehearse without WhatsApp, live checks, start from zero, live regression, what CI runs |
| [security.md](security.md) | Security notes: the input surface and what is open |
| [load.md](load.md) | Load, limits and failure behavior of the live path |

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

SUNAT has no public API for these, so a person does them by hand. They are marked here once; each links to the page
that holds the procedure.

| Step | Why it is manual | Where |
|---|---|---|
| Real SUNAT lookups (`sunat.port: mk_sunat`) | The setting is off until the owner chooses it; until then lookups are a fake | [turn-on §1](turn-on.md#1-real-sunat-lookups-a-setting-not-a-module), [§22](sunat.md#22-sunat-port-r-s1-r-s4-r-s5) |
| First padrón download and weekly refresh | SUNAT's RUC file is a 1.6 GB ZIP the operator fetches and checks disk for | [§9](sunat.md#9-refresh-the-padrón-by-hand) |
| Paid PDF and XML downloads (Perunio) | An API key and credits the owner buys | [§20](sunat.md#20-perunio-r-s6-r-s7-e-d018) |
| Portals with an image captcha | The sender reads the captcha; the bot never guesses it | [capture §2](capture.md#a-portal-with-an-image-captcha-d209) |
| Portals that ask for the buyer or serve a zipped XML | Per-portal file settings | [capture §2](capture.md#a-portal-that-asks-for-the-buyer-or-serves-a-zipped-xml-d218) |
| A portal that changed and now fails | Set to `broken` until someone updates its file | [capture §4](capture.md#4-set-a-portal-to-broken) |
