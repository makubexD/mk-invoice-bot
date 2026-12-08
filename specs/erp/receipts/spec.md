# Receipt users: approved people send receipts

Adds to `specs/erp/mvp0`. A person added in the bot can be allowed to send receipts that capture reads and files.

## 1. Owner's decisions (2026-12-07)

The owner's Drive with one folder per person; the company's RUC as buyer; capture and filing only, none of the
owner's personal or work flows; a person sees and corrects only their own, owner and admins see all; everything free,
set up in `/admin` with no server access.

## 2. Requirements

| ID   | Requirement                                                                                                                                                                                                                                                                                                                                                                                                  |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| R-U1 | A new business area `recibos` ("Recibos"). It is given at an invite, at the approval of a request to join, or from "Permisos", and removed from "Permisos". A cover never passes it on. It is not capture's "Facturas", which stays ungrantable (R-K11).                                                                                                                                                     |
| R-U2 | The module `receipts` holds where receipts are filed: one Drive folder and one spreadsheet tab. `erp.yaml` gives the first values and `/admin` "Ajustes" changes them. The bot writes the header on an empty tab. While the module is off, a receipt user is answered K-019 and nothing is stored as a receipt.                                                                                                                                         |
| R-U3 | A database person who holds `recibos` reaches capture with: a photo or document; a press of a capture button; the commands `/estado`, `/pendientes`, `/cancelar`, `/reprocesar`; and a text that is not a command and not a document key. Anything else is answered K-018 (K-005 when they also have module commands) and never reaches capture, so no key fetch, no portal teaching and no payment command. |
| R-U4 | For that person capture has exactly one flow, "Recibos": tipos 01 and 03, no fetchers, no required documents, no mail, no paid service. The only routing rule sends the company's RUC (`owner.ruc`) to it; another buyer is refused, never asked about.                                                                                                                                                      |
| R-U5 | The receipt is filed in the receipts Drive folder under `<name> (<person id>)/<year>/<month>`, and its row goes to the receipts tab with the same name in the column "Persona" and SUNAT's answer in "Estado SUNAT". The name keeps only letters, digits, spaces and `. _ -`, so it can neither be a path nor a formula.                                                                                     |
| R-U6 | A person sees and corrects only their own receipts (capture's own checks). The owner and config admins see all of them in the spreadsheet and the folder, and by number with `/estado`.                                                                                                                                                                                                                      |
| R-U7 | Removing `recibos` stops new receipts at once. Receipts already accepted are still processed and filed.                                                                                                                                                                                                                                                                                                      |
| R-U8 | A receipt user's welcome and help are K-018; their Telegram Menú lists `/estado`, `/pendientes`, `/cancelar`, `/reprocesar` after their module commands.                                                                                                                                                                                                                                                     |

## 3. Texts

| ID     | Text                                                               |
| ------ | ------------------------------------------------------------------ |
| K-018  | Envíame la foto o el PDF de tu comprobante a nombre de la empresa. |
| K-019  | Los recibos todavía no están listos. Avísale a quien te invitó.    |
| RC-001 | Carpeta de recibos                                                 |
| RC-002 | Hoja de recibos                                                    |

Capture's own replies (`BR-`) are not editable in `/admin`, as for everyone.

## 4. Decisions

| ID     | Decision                                                                                                                                                                                                |
| ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| E-D240 | Capture is not edited. For a receipt user's messages and jobs it runs with a copy of the configuration in which that person exists and has only the R-U4 flow. `pipeline/` and `rules/` stay untouched. |
| E-D241 | `recibos` is an area, so invite, approval and "Permisos" work unchanged and a person can be receipts only. An invite link may carry it, like the other business areas (R-K22).                          |
| E-D242 | The folder name includes the person id, so two people with one name never share a folder.                                                                                                               |

## 5. Known limits

- The same receipt sent by two people is filed twice: capture finds duplicates per person. The "Persona" column shows
  both.
- A person who corrects the buyer, or answers capture's doubtful-buyer question, can file a receipt whose paper shows
  another buyer, into their own folder only.
- A database admin is not a capture admin; they see receipts through the shared spreadsheet and folder.
- A sender's confirmation carries the row and folder links; only Drive's sharing keeps others' rows from them.
- Any holder of `admin` can point the folder and tab elsewhere in "Ajustes", as for the other modules' folders.
- A person who also has a module with file steps loses a photo sent while one of those steps is open.
- Renaming a person starts a new folder and "Persona" value; the id in both stays the same.
- `/reprocesar` on several failed receipts is not counted against the per-sender queue limit.
