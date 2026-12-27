# The bot's ops repository

The bot's private notebook about stores, and its issue tracker (D44). Nobody
needs to open it every day.

## What each folder holds, and who writes it

| Where                      | What                                                         | Who writes it                                                             |
| -------------------------- | ------------------------------------------------------------ | ------------------------------------------------------------------------- |
| `stores/<ruc>.yaml`        | One card per store: who it is and which portal has its files | A person, by pull request, checked by `Stores check`                      |
| `portals/<key>.yaml`       | One file per portal: how the bot reads it                    | A person, by pull request, checked by `Stores check`                      |
| `learned_links/<ruc>.json` | The QR link the bot learned for a store                      | The bot, through an issue and a pull request that merges by itself (D255) |
| Issues with label `gap`    | A thing the bot could not do, such as a missing portal       | The bot opens and closes them (D257)                                      |
| `scripts/`                 | The learned-link scripts                                     | The bot's repository, see below                                           |
| `.github/workflows/`       | `Stores check` and `Learned link`                            | The bot's repository, see below                                           |

## Add or change a store card or a portal

1. Make a branch and edit or add the file. A card has these fields (the values
   here are made up):

   ```yaml
   ruc: "20XXXXXXXXX"
   razon_social: "COMERCIO DE EJEMPLO S.A.C."
   tipo: restaurante
   brands:
     - comercio: Ejemplo
   portal: manual
   notes: "a short note for the next person"
   ```

   The `ruc` must equal the file's name, and a portal file has no `key`
   field: its name is the key.

   `portal` is `manual` or the name of a file in `portals/`.

2. Open a pull request. `Stores check` runs on it. It is the same check the
   bot's repository runs over its own cards, so a mistake that would stop the
   bot stops the pull request.
3. Merge only when `Stores check` is green. GitHub cannot require it here (the
   repository is private on the free plan), so this is a rule for people. A
   portal whose status is `todo` or `broken` fails only the pull request that
   adds or changes its file. Do not make `Stores check` a required check: it
   runs only when these folders change, so a required one would never report on
   the bot's own pull requests.

## Today (2026-12-27)

The bot still reads its own copy of the cards (`config/stores/` and
`config/portals/` in the bot's repository). Until the move is finished, a
change is made in both places (D258). The last phase of the move removes this
paragraph.

## Where these files come from

The workflows, the scripts and this README have their source in
`deploy/ops-repo/` in the bot's repository. Change them there, not here.
