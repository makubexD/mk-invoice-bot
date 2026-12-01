# Plan: ERP phase E3a · erp-catalog, part 4: fixes before real data

Roadmap: `docs/plan-erp.md`. Spec: `specs/erp/mvp2a/spec.md`. Earlier plans: `docs/plan-erp-catalog.md`, `-2.md` and
`-3.md` (merged, PRs #105, #106 and #108).

This part closes the review findings deferred from parts 1 to 3, before real data is loaded. No migration (`0027` is
the E2a adapter's, `0028` the expenses plan's). It also builds the company anexo picker (D1).

## Decisions for the owner

Each is written into the steps as recommended. To change one, edit this section and the steps it names.

**D1. Company anexos. Decided by the owner (relayed by the coordinator session, 2026-12-01): the config list.** This
replaces the draft's recommendation to keep `E-D059`.

- A branch's anexo is picked from the company's own Ficha RUC anexos, kept in the live config as
  `modules.catalog.company_anexos`. Real codes live only in the live config (never in the repo); `config/erp.example.yaml`
  holds synthetic ones. Nothing comes from SUNAT, so the picker makes no `lookup_ruc` call. "Sin anexo aún" and
  "Mantener {code}" stay. Supplier anexos are not saved (`E-D022` as amended already says so).
- The coordinator rewrote `R-C9`, `E-D059` and CA-141 in `specs/erp/mvp2a/spec.md` in a separate docs pull request
  (merged, `82d4291`) and removed the typed-code picker from the E2a adapter plan. **This plan does not edit those
  rows.** Steps 19 and 20 rely on them reading: a branch's anexo is picked from the config list `company_anexos`; "Sin
  anexo aún" is kept; no SUNAT call; an anexo code is 4 digits.
- Steps 19 (the setting) and 20 (the picker) are the work. The finding "`codigo` None" (the anexo picker calling
  `codigo.isascii()` on the padrón's rows) goes away with the `lookup_ruc` call.

**D2. When this plan runs. Decided: after the E2a adapter plan has merged.** Both change files the catalog's contacts
screens use (`catalog_db.py`, `texts_es.py`, `suppliers.py`), and the order keeps the rebase small. E3b waits for both
plans anyway.

**D3. Edit questions show the stored value. Recommendation: yes (Step 17, new text CA-242 "Ahora: {value}").** Today
answering "no" while editing a contact clears its email and phone without showing them. The clerk cleaning real data
would hit this. Only the four questions that "no" can clear get the line.

**D4. Bank account questions. Recommendation: ask bank, currency, then number (Step 3).** Today the full account
number waits in `k_focus` until the currency is answered, and stays if the person stops there. Asked last, it is saved
as soon as it is typed. The texts do not change.

**D5. Hidden suppliers. Recommendation (Step 15):** `suppliers_for_product` (E5 will pick whom to ask for a quote)
leaves them out. `latest_prices` keeps them, because hiding keeps history (`R-C16`). The daily recheck keeps checking
hidden unverified suppliers: it is one local padrón read, and the SUNAT mark is right if the supplier is shown again.

## Deferred findings: where each one goes

Checked against `main` at `7b9d730` on 2026-12-01.

| From   | Finding                                                                                                                                       | Result                                                                                                                                                                                                                       |
| ------ | --------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Part 2 | Full bank account, contact email and phone in the audit detail                                                                                | Step 2                                                                                                                                                                                                                       |
| Part 2 | Bank account in `k_focus`                                                                                                                     | Step 3 (D4). Email and phone are not held there: they are the contact's last answer and are saved at once                                                                                                                    |
| Part 2 | Choice buttons without a record id                                                                                                            | Steps 6 to 12, with the same defect found in the category, representative and category-move lists                                                                                                                            |
| Part 2 | Unbounded page numbers in button ids                                                                                                          | Step 4. Only the two pagers that reach SQL can fail; the others already go back to the first page                                                                                                                            |
| Part 2 | A stale "Más tarde" continues the review                                                                                                      | Step 5                                                                                                                                                                                                                       |
| Part 2 | Uneven rights checks                                                                                                                          | Fixed in part 3: every `screen` and `step` registration must name its right. What is left is the next table's last row                                                                                                       |
| Part 2 | SUNAT called inside the message transaction, no port deadline                                                                                 | E2a adapter: it adds `sunat.lookup_timeout_seconds` (default 5), the deadline of a lookup the transaction waits for                                                                                                          |
| Part 2 | `build_port` runs with the ERP off                                                                                                            | E2a adapter: kept on purpose, capture's `perunio` fetcher uses the port (`R-S5`); the adapter ends the `mk_sunat` startup failure                                                                                            |
| Part 2 | Anexo picker and `codigo` None                                                                                                                | Steps 19 and 20 (D1); the E2a adapter plan no longer has the typed-code picker                                                                                                                                               |
| Part 2 | Module title                                                                                                                                  | Fixed in part 3 (`7c99232`, the module takes `AREA_TITLES`). A second copy, `texts_es.TITLE`, goes in Step 18                                                                                                                |
| Part 2 | Unused `MENU_BUTTON`; stale comment in `test_erp_admin_channels.py`                                                                           | Step 18                                                                                                                                                                                                                      |
| Part 2 | Buttons that only re-ask or read the current draft: `supother`, `supname` (RUC in its id), `prodsearched`, `create`, `similar`, `pricesearch` | Checked, left as they are: each opens a question or takes text from the current focus and writes nothing by itself                                                                                                           |
| Part 2 | Contact role ids built from display text                                                                                                      | Step 7                                                                                                                                                                                                                       |
| Part 2 | CA-190 list cut at 900 characters                                                                                                             | Step 16                                                                                                                                                                                                                      |
| Part 1 | `create_product` accepts a hidden category                                                                                                    | Step 13                                                                                                                                                                                                                      |
| Part 1 | Search "2.25" and "2,25", "Sao" and "São"                                                                                                     | Step 14, in the search query, so no migration                                                                                                                                                                                |
| Part 1 | Hidden suppliers rechecked and in price reads                                                                                                 | Step 15 (D5)                                                                                                                                                                                                                 |
| Part 1 | Import contract guarding catalog internals                                                                                                    | Covered for today's modules by `catalog-internals-private`. The E4a plan's Step 18 adds the contract for `expenses`                                                                                                          |
| Part 1 | Matching on the event loop                                                                                                                    | **Deferred to E3b.** The project profiles before it optimizes, and the volume arrives with the load: its plan times one typed product add on the loaded catalog and moves `match` and `candidates` to a thread if it is slow |
| Part 1 | FK lock when deleting under a non-superuser owner                                                                                             | **Deferred to E9** (`erp-closing`): no app path deletes, and the bot still connects as a superuser                                                                                                                           |
| Part 3 | Edit questions don't show current values                                                                                                      | Step 17 (D3)                                                                                                                                                                                                                 |
| Part 3 | `split_alias` skips the 2-80 name rule; two products may then share one exact key                                                             | **Deferred to E5**, which is the first to feed names from outside. E3b's plan must also say what it does with a description over 80 characters                                                                               |
| Part 3 | Editing also needs `add_contact` / `add_branch`                                                                                               | **Deferred to E5:** every area that can edit today holds both                                                                                                                                                                |
| Part 3 | The bare word "catalogo" is a command, also mid-answer                                                                                        | **Stays:** it is how the Menú command is typed without a slash, only that exact word is claimed, and no question expects it                                                                                                  |
| Part 3 | `api.get_supplier` returns the full bank account                                                                                              | **Deferred to E5:** it has no caller outside the catalog yet                                                                                                                                                                 |
| Part 3 | The home and the similar list check no view right                                                                                             | **Deferred to E5** (`shortcut:` in `handler.py`): `admin` and `catalogo` hold every view right                                                                                                                               |

Limits of Steps 2 and 3: they cover the audit detail and `k_focus` only. The stored inbound message that carried the
text is not changed, and audit rows already written are not rewritten (this assumes no real data is in them yet; this
plan did not look at the live database).

## Not in this plan

- The E2a adapter, E3b's first load, and any edit of `docs/plan-erp.md` (the coordinator owns it).
- Anything the table above defers.

## Lane setup

- Worktree `~/WorkspaceMaku/Development/invoice-bot-wt/catalog`, branch `erp/catalog-4`.
- `export TEST_DATABASE_URL=postgresql://invoicebot:invoicebot@localhost:5432/erp_catalog_test` before integration
  tests. Never run two pytest processes on that database at once.
- Never touch the live bot, its database, its secrets or a deploy script. No test reaches the network. Synthetic data
  only.
- Before Step 1, update the branch from `main`. Two other plans share files; rebase again before the pull request:
  - `docs/plan-erp-catalog-oneword.md` (merged, #112): `settings.py`, `match.py`, `test_catalog_api.py`.
  - The E2a adapter (D2): `texts_es.py`, `suppliers.py`, `catalog_db.py`; the coordinator removed its anexo step, so Step 20 owns `_ask_anexo`.
  - The coordinator's spec pull request for `R-C9`, `E-D059` and CA-141 (D1) has merged (`82d4291`); read those rows
    before Steps 19 and 20.
  - E4a (`docs/plan-erp-expenses.md`): `parties.py`, `api.py`, `search.py`, `catalog_db.py`. If it has merged, a new
    `@screen` or `@step` of its own with a choice list is not covered here; name it in the pull request.
- E4a seeds "Gastos operativos" (an `expenses` group) and never adds a product to it, so Step 13's rule (products only
  in a visible `catalog` category) does not stop it. If E4a later adds products to an expense category, it asks for that.
- Line numbers and button ids below are as of `7b9d730`. Read the file as it is after the rebase.

Finish: the usual finish (review, full suite, `Plan-Done` commit, push, pull request "ERP E3a: catalog fixes before
real data", merge on `pr-ready` 0). The review runs `py-code-reviewer` and `py-security-auditor` (personal data in
logs of change, button ids from a channel, SQL in search). Run `uv run bandit -r src -q` before the pull
request (CI runs it; the commands in CLAUDE.md don't). No roadmap edit; tell the owner the coordinator updates it.

## Step 1: The spec says the new rules `[inline: spec wording]`

Files: `specs/erp/mvp2a/spec.md`.

1. `R-C4`: search also reads `ã` and `õ` as `a` and `o`, and a comma as a dot, on both sides.
2. (Not `R-C9`: the coordinator is rewriting that row, D1.) The rule that an edit question that "no" would clear
   (contact email and phone, branch address, supplier terms, customer tax id) shows the stored value first, CA-242, goes
   in the decision row of item 8.
3. `R-C11`: the category list is split over several messages when it is too long for one; nothing is cut.
4. `R-C19`: add "An audit row never holds a full bank account number (only its last 4 digits), an email or a phone: it
   names the field. The bank account is asked bank, currency, number, so the number is saved as soon as it is typed."
5. `R-C20`: `suppliers_for_product` leaves hidden suppliers out and `latest_prices` keeps them, as history (`R-C16`).
   `create_product` adds a product only in a visible `catalog` category.
6. `R-C22`: add "A choice button answers only the question it was shown in. A press of an older one shows the current
   question again."
7. Texts: add `CA-242 | Ahora: {value}`.
8. Decisions: one row, the next free id (`E-D061` on 2026-12-01; check with `grep -r E-D06 specs docs`): part 4's
   rules above and why (D3, D4, D5), citing this plan.
9. If an owner decision above was changed, write the changed rule instead. Do not touch `R-C9`, `E-D059` or CA-141.

Test: `grep -q "CA-242" specs/erp/mvp2a/spec.md && grep -q "full bank account number" specs/erp/mvp2a/spec.md`

## Step 2: The audit detail holds no account number, email or phone `[worker]`

Files: `src/invoicebot/modules/catalog/parties.py`, `src/invoicebot/modules/catalog/screens_suppliers.py`,
`tests/integration/test_catalog_parties.py`, `tests/integration/test_catalog_supplier_card_channels.py` (its quote
email audit assertion takes the new shape).

`R-C19`. Only the audit detail changes; the stored records do not.

1. `parties.py` gains `ACCOUNT_SHOWN: Final = 4`; `screens_suppliers.py` imports it and drops `_ACCOUNT_SHOWN`.
2. `_json_value(Bank)` returns `{"bank": ..., "currency": ..., "account_last4": account[-ACCOUNT_SHOWN:]}`, with no
   `account` key.
3. `parties.py` gains `_PRIVATE_FIELDS = frozenset({"email", "phone", "quote_email", "emails"})` and `_NOT_RECORDED =
"(not recorded)"`. In `_audit`, a field in `_PRIVATE_FIELDS` is written as `_NOT_RECORDED` when its value is truthy,
   else as it is (`None` or empty), so every path through `_audit` is covered. `update_contact` already records names
   only and does not change.
4. Cases (read the `detail` of the audit row):
   - `update_party` with `Bank("BCP", "19100000001234", "PEN")` → `detail["fields"]["bank"] == {"bank": "BCP",
"currency": "PEN", "account_last4": "1234"}`, and `"19100000001234"` is not in the row's text;
   - `update_party` with `quote_email="a@example.com"` → `"(not recorded)"`; with `None` → `None`;
   - `update_party` of a customer with `emails=("a@example.com",)` → `"(not recorded)"`; with `()` → `[]`;
   - `add_contact` with an email and a phone → both `"(not recorded)"`, `name` and `role` as given;
   - `add_contact` without them → both `None`;
   - the stored bank, emails and contact still hold the full values.
     An existing assertion on these values is changed to the new shape, never removed.

Test: `uv run pytest -q tests/integration/test_catalog_parties.py tests/integration/test_catalog_rights_audit.py tests/integration/test_catalog_supplier_card_channels.py`

## Step 3: The bank account number is asked last `[worker]`

Files: `src/invoicebot/modules/catalog/screens_suppliers.py`,
`tests/integration/test_catalog_supplier_card_channels.py`,
`tests/integration/test_catalog_cleanup_role_channels.py`.

`R-C19`, D4. Same texts and focus step names, new order: CA-126 (bank) → CA-128 (currency) → CA-127 (number).

1. `_bank_name` asks `sup_bank_currency` (CA-128, the currency rows) with draft `{"bank": text}`.
2. `_bank_currency`: a bad code asks CA-128 again; a good one asks `sup_bank_account` (CA-127, no rows) with
   `{**draft, "currency": code}`.
3. `_bank_account`: a bad length asks CA-127 again with the same draft; else saves
   `parties.Bank(draft["bank"], text, draft["currency"])` with `_save_fields`.
4. Order the functions in the file as the questions run. `_typed_on_bank_currency` keeps its behavior.
5. Cases, both channels: the three questions come in the new order and the card shows the bank and the last 4 digits;
   typed text at CA-128 asks it again; a number over 34 characters asks CA-127 again and keeps bank and currency; after
   every message of the flow, no `k_focus.state` of the person contains the account number. The cleanup role test
   follows the new order and still proves its refusal.

Test: `uv run pytest -q tests/integration/test_catalog_supplier_card_channels.py tests/integration/test_catalog_cleanup_role_channels.py`

## Step 4: A huge page number opens the first page `[worker]`

Files: `src/invoicebot/modules/catalog/view.py`, `screens_home.py`,
`tests/integration/test_catalog_home_channels.py`.

`R-C4`. A forged id such as `cat_suppliers_page_99999999999999999999` reaches SQL `OFFSET` and fails the whole
message.

1. `view.py` gains `page_number(text: str) -> int`: `int(text)` when `text` is 1 to 4 ASCII digits, else 0, with a
   docstring and a named constant for the 4.
2. `screens_home._page_of` returns `page_number(arg.rpartition("_")[2])`.
3. Cases, both channels, each answering with the first page and no error: `cat_suppliers_page_` plus 20 digits;
   `cat_products_page_` plus 20 digits; after a search on the home, `cat_home_found_` plus 20 digits. And
   `cat_suppliers_page_1` with 7 suppliers still shows the seventh.

Test: `uv run pytest -q tests/integration/test_catalog_home_channels.py`

## Step 5: An old "Más tarde" does not restart the review `[worker]`

Files: `src/invoicebot/modules/catalog/screens_doubts.py`, `tests/integration/test_catalog_doubts_channels.py`.

`R-C15`.

1. In `_doubts_press`, handle `choice == "later"` first, before the `review is None` check and before the doubt id is
   compared: with a review → `_stop` (CA-022 and the home); without one → open the home (`ids.HOME`) and nothing else.
2. Cases, both channels: finish a review with "Más tarde", then press the same button again → the home, no CA-020, and
   the focus is not at the review step; the same after the person opened a product list; during a review, "Más tarde"
   of an earlier doubt's message → CA-022, not the next doubt. Every other old button still shows the current doubt.

Test: `uv run pytest -q tests/integration/test_catalog_doubts_channels.py`

## Step 6: One way to tie a choice button to its question `[worker]`

Files: `src/invoicebot/modules/catalog/choices.py` (new), `tests/unit/test_catalog_choices.py` (new),
`tests/integration/catalog_chat.py`.

`R-C22`. No caller changes yet; Steps 7 to 12 use it.

1. `choices.py` (module docstring: a choice button carries the token of the question it was shown in). A flow gets its
   token once and carries it in its draft, so the same flow keeps its buttons and any other flow refuses them.
   - `stamped(draft: dict[str, Any]) -> dict[str, Any]`: `draft` unchanged when it has `"ask"`, else a copy with
     `"ask": secrets.randbelow(10**9) + 1`.
   - `choice_id(screen: str, choice: str | None, draft: Mapping[str, Any]) -> str`:
     `ids.button_id(screen, choice, draft["ask"])`.
   - `choice_of(arg: str, draft: Mapping[str, Any]) -> str | None`: `choice, _, token = arg.rpartition("_")`; `choice`
     (`""` for a button with no choice word) when `token == str(draft.get("ask"))`, else `None`.
2. `catalog_chat.py`: `CatalogChat` keeps the replies of its last delivered message. `button_for(base: str) -> str`
   returns the one button id among them that is `base` + `_` + digits, and fails the test when there is none or two;
   `async choose(base: str) -> Replies` presses `button_for(base)`.
3. Unit cases: `stamped({})` adds a token from 1 to 10**9 and leaves the argument unchanged; a stamped draft comes
   back as it is; `choice_of` of the arg parsed from `choice_id("supkeep", None, d)` is `""`; of
   `choice_id("prodbuy", "caja", d)` is `"caja"`; with another token, without a token (`"caja"`) and with
   `arg == ""` → `None`; a draft without `"ask"` → `None`; `choice_id("prodexport", "master", {"ask": 10**9})` is at
   most `ids.MAX_BYTES`.

Test: `uv run pytest -q tests/unit/test_catalog_choices.py && uv run mypy src`

## Step 7: Contact role and branch buttons belong to their question `[worker]`

Files: `src/invoicebot/modules/catalog/screens_contacts.py`,
`tests/integration/test_catalog_contacts_branches_channels.py`,
`tests/integration/test_catalog_cleanup_role_channels.py`.

`R-C22`, `R-C9`. Use `choices` (Step 6).

1. Role buttons: stamp the draft before the rows are built and keep it in the focus. Ids use fixed keys, not the shown
   title: `_ROLE_KEYS = ("sales", "dispatch")`, zipped (`strict=True`) with `texts_es.CONTACT_ROLES`, plus the
   existing `_OTHER_ROLE`. `_picked_role` reads `choice_of(arg, draft)`; `None` or unknown asks the role again.
2. Service buttons: choices `toggle{number}` and `done`, read the same way; anything else shows the services again.
3. The anexo question: its buttons (`branexo` plus a 4-digit code, `keep` and `none`, as on `main`) are built with
   `choice_id("branexo", ...)` and read with `choice_of`; anything else asks again. The answer-by-code check against
   `draft["anexos"]` stays. Step 20 later changes only where the codes come from.
4. Tests press with `chat.choose(...)`. New cases, both channels: a role button of contact A pressed while contact B's
   role is asked → B's role question again and nothing saved; the same for a service toggle (B's marks unchanged) and
   for "Sin anexo aún" (branch not saved). Pressing a button of an earlier message of the same flow still works.

Test: `uv run pytest -q tests/integration/test_catalog_contacts_branches_channels.py tests/integration/test_catalog_cleanup_role_channels.py`

## Step 8: New-supplier buttons belong to their question `[worker]`

Files: `src/invoicebot/modules/catalog/screens_suppliers.py`,
`tests/integration/test_catalog_supplier_new_channels.py`,
`tests/integration/test_catalog_supplier_card_channels.py`.

`R-C22`, `R-C7`. Use `choices` (Step 6).

1. "Guardar igual" and "No guardar": `_warn` stamps the draft; both ids carry no choice word. `_keep_anyway` and
   `_drop` act only when `choice_of(arg, draft) == ""`; otherwise, with a draft that has `legal_name`, `_warn` again,
   and without one open the suppliers list. So an old "No guardar" can't drop the supplier on screen.
2. The category picker (`supcat`), used for a new supplier and from the card: `_show_categories` stamps the draft;
   choices `toggle{category id}`, `page{number}` and `done`. `None` shows the current page again, with the marks kept.
3. Tests press with `chat.choose(...)`. New cases, both channels: "Guardar igual" and "No guardar" of RUC A pressed at
   RUC B's warning → B's warning again, nothing saved; a category toggle and "Listo" from supplier A's picker pressed
   in supplier B's → B's marks unchanged, nothing saved.

Test: `uv run pytest -q tests/integration/test_catalog_supplier_new_channels.py tests/integration/test_catalog_supplier_card_channels.py`

## Step 9: Currency buttons belong to their question `[worker]`

Files: `src/invoicebot/modules/catalog/screens_suppliers.py`,
`tests/integration/test_catalog_supplier_card_channels.py`,
`tests/integration/test_catalog_cleanup_role_channels.py`.

`R-C22`, `R-C8`. Use `choices` (Step 6), on Step 3's order.

1. `_currency_rows(name, draft)` builds each id with `choice_id(name, code.lower(), draft)`. Every path that asks
   `sup_currency` or `sup_bank_currency` stamps the draft first and passes the same one to the rows and the focus,
   including the card row registered by `_asks("supterms", ...)`: give `_asks` a way to build its rows from the draft.
2. `_pick_currency` and `_bank_currency` read `_currency_of(choice_of(arg, draft) or "")`; the typed-text handlers
   still ask again.
3. Tests press with `chat.choose(...)`. New cases, both channels: a terms currency of supplier A pressed while
   supplier B's is asked → B's question again; the same for the bank currency. Older question, same flow (as `question_at` does): a terms currency button pressed after the terms question moved on, and a bank currency button pressed at the
   number question → the suppliers list, nothing saved.

Test: `uv run pytest -q tests/integration/test_catalog_supplier_card_channels.py tests/integration/test_catalog_cleanup_role_channels.py`

## Step 10: Customer choice buttons belong to their question `[worker]`

Files: `src/invoicebot/modules/catalog/screens_customers.py`,
`tests/integration/test_catalog_customers_channels.py`.

`R-C22`, `R-C10`. Use `choices` (Step 6).

1. Country and currency: `_ask_field` stamps the draft and `_field_rows(name, draft)` builds the ids. `_picked_country`
   and `_picked_currency` read `choice_of`; `None` or unknown asks the field again. The token travels with the draft
   through a new customer's five questions.
2. Representatives: `_show_people` stamps the draft; choices `toggle{page}x{place}`, `page{number}` and `done`.
   `None` shows the current page again; "Listo" then saves nothing.
3. Tests press with `chat.choose(...)`. New cases, both channels: a country and a currency button of an earlier new
   customer pressed during a second one → the second's question again, nothing saved; the same buttons from editing
   customer A pressed while editing B → B unchanged; "Listo" of A's representative list pressed on B's → B's
   representatives unchanged. Older question, same flow: a country button pressed at the currency question → the
   suppliers list (as `question_at` does), nothing saved.

Test: `uv run pytest -q tests/integration/test_catalog_customers_channels.py`

## Step 11: Product choice buttons belong to their question `[worker]`

Files: `src/invoicebot/modules/catalog/screens_products.py`,
`tests/integration/test_catalog_product_new_channels.py`,
`tests/integration/test_catalog_product_card_channels.py`.

`R-C22`, `R-C12`. Use `choices` (Step 6).

1. `_ask_category`, `_ask_purchase_unit` and `_ask_export_unit` stamp the draft and build their ids with `choice_id`:
   category choices `pick{category id}` and `page{number}` (read with `page_number`), purchase choices the lower-cased
   unit as now, export choices `same`, `master`, `other`.
2. Each press handler reads `choice_of`; `None` or unknown asks its question again (the category list on the current
   page).
3. Tests press with `chat.choose(...)`. New cases, both channels: while a second new product is at each of the three
   questions, the first one's button for that question → the question again, nothing advanced; the same from editing
   product A's units while editing B's → B unchanged. Older question, same flow: the category button pressed at the
   purchase question → the question is not advanced (as `question_at` does: the list opens), nothing saved.

Test: `uv run pytest -q tests/integration/test_catalog_product_new_channels.py tests/integration/test_catalog_product_card_channels.py`

## Step 12: A group button moves only the category it was shown for `[worker]`

Files: `src/invoicebot/modules/catalog/screens_categories.py`,
`tests/integration/test_catalog_categories_channels.py`.

`R-C22`, `R-C11`. Use `choices` (Step 6). Today an old group list moves whichever category is being moved now.

1. `_ask_group` stamps the draft and builds ids with `choice_id("catgroup", f"{action}{group.id}", draft)`.
   `_group_press` accepts only a choice that is `draft["action"]` followed by a listed group's id; anything else asks
   the group again. A new flow (a new `catpick` or `catnew`) starts a draft without a token.
2. Tests press with `chat.choose(...)`. New cases, both channels: start moving category A, then start moving B and
   press a group of A's list → B's group question again and neither moved; the same between two "new category" flows.
   Older question, same flow: a group button pressed after the category was already moved → the categories list,
   nothing moved.

Test: `uv run pytest -q tests/integration/test_catalog_categories_channels.py`

## Step 13: A product is added only in a visible catalog category `[worker]`

Files: `src/invoicebot/modules/catalog/adding.py`, `src/invoicebot/modules/catalog/api.py`,
`tests/integration/test_catalog_api.py`.

`R-C20`, `R-C11`.

1. In `adding.create`, only on the path that adds a new product (after `find` returned no product): if
   `request.category_id` is not the id of one of `parties.categories(conn)` (visible `catalog` categories of visible
   groups), raise `ValueError(f"category {request.category_id} takes no new product")` before anything is written.
2. `api.create_product`'s `Raises:` names it.
3. `screens_products._save` re-checks the category with `_category` before `adding.create`: read `_category` first. If
   it is weaker than the new rule (a hidden group, an `expenses` purpose), `_save` catches the `ValueError` and asks the
   category again; if it already applies the same rule, say so in the docstring of `create`.
4. Cases through `api.create_product`: a hidden category, a visible category of a hidden group, an `expenses`
   category and an unknown id → `ValueError`, and no product, alias or doubt row; a visible catalog category → added;
   a name that matches an existing product exactly, with a hidden `category_id` → that product, no error.
   A test that now expects a foreign key error for an unknown category expects the `ValueError`.

Test: `uv run pytest -q tests/integration/test_catalog_api.py tests/integration/test_catalog_product_new_channels.py`

## Step 14: Search reads "2.25" as "2,25" and "Sao" as "São" `[worker]`

Files: `src/invoicebot/modules/catalog/search.py`, `tests/integration/test_catalog_api.py`.

`R-C4`. No migration and no change to `catalog_fold`.

1. In `_SEARCH`, every folded comparison in the `WHERE` clauses, the words and each searched column alike, becomes
   `translate(catalog_fold(<x>), 'ãõ,', 'ao.')` (`lower` inside `catalog_fold` already turns `Ã` into `ã`). Write it
   out in the static SQL string, once per use; build no SQL from Python strings (CI's bandit flags that). The `ORDER BY`
   does not change. The RUC comparison does not change. The comment above `_SEARCH` says what the extra fold does.
2. Cases: a product "Aceite 2,25 L" is found by "2.25" and by "2,25"; "Leche 1.5 L" by "1,5"; a supplier "São Pedro"
   by "sao" and "São"; "Sao Joao" by "são"; an alias with a comma is found by the dotted form; a category the same
   way; a RUC search finds what it found before; "%" and "_" are still literal.

Test: `uv run pytest -q tests/integration/test_catalog_api.py tests/integration/test_catalog_home_channels.py`

## Step 15: Hidden suppliers are not offered to quote `[worker:low]`

Files: `src/invoicebot/modules/catalog/api.py`, `tests/integration/test_catalog_api.py`.

`R-C20`, D5.

1. `suppliers_for_product` returns only suppliers with `hidden_at is None`, in the same order; its docstring says
   hidden ones are left out and that `latest_prices` keeps them. `latest_prices` and `prices.suppliers_for` do not
   change (the chat's price screen already filters).
2. Cases: two priced suppliers, one hidden → `suppliers_for_product` returns the other, `latest_prices` both; shown
   again → both.

Test: `uv run pytest -q tests/integration/test_catalog_api.py`

## Step 16: The category list is split, never cut `[worker]`

Files: `src/invoicebot/modules/catalog/screens_categories.py`,
`tests/integration/test_catalog_categories_channels.py`.

`R-C11`, `R-C22`.

1. `_group_lines` returns `list[str]`: blocks of at most `_LIST_MAX_CHARS` (900), filled with whole group lines. A
   group line longer than that is broken between two categories (after a `", "`), never inside a name.
2. `_show_categories` sends each block as CA-190: all but the last without buttons, the last with the rows. Nothing
   ends in "…" because of the list's length.
3. Cases, both channels: groups whose lines total over 900 characters → two or more CA-190 messages, in order, every
   category name in exactly one, buttons only on the last, each body within 1024 characters; one group with over 900
   characters of categories → split between names; a short list → one message, as before.

Test: `uv run pytest -q tests/integration/test_catalog_categories_channels.py`

## Step 17: An edit shows what "no" would clear `[inline: user-facing copy]`

Files: `src/invoicebot/modules/catalog/texts_es.py`, `screens_contacts.py`, `screens_suppliers.py`,
`screens_customers.py`, `tests/integration/test_catalog_contacts_branches_channels.py`,
`tests/integration/test_catalog_supplier_card_channels.py`, `tests/integration/test_catalog_customers_channels.py`,
`tests/unit/test_catalog_texts.py`.

`R-C9`, D3, CA-242 "Ahora: {value}".

1. Before the question, and only while editing a record that has the value, send CA-242 under the same heading:
   - CA-134, editing a contact: the email and phone it has, joined with " · ";
   - CA-139, editing a branch: its address;
   - CA-125, supplier terms: the stored terms;
   - CA-153, editing a customer's tax id: the stored id.
2. Long values are `clip`ped. A question asked again after a bad answer sends the line again. Nothing changes while
   adding a new record, or when there is no value.
3. Cases, both channels, for each of the four: the line appears with the value before the question; not for a new
   record; not when the value is empty.

Test: `uv run pytest -q tests/integration/test_catalog_contacts_branches_channels.py tests/integration/test_catalog_supplier_card_channels.py tests/integration/test_catalog_customers_channels.py tests/unit/test_catalog_texts.py`

## Step 18: Leftovers of parts 2 and 3 `[worker:low]`

Files: `src/invoicebot/modules/admin/handler.py`, `src/invoicebot/modules/catalog/api.py`,
`src/invoicebot/modules/catalog/texts_es.py`, `tests/integration/test_erp_admin_channels.py`.

No behavior change.

1. `admin/handler.py`: remove the unused `MENU_BUTTON` and its comment.
2. `api.open_catalog` titles its button `AREA_TITLES[ids.AREA]`; remove `texts_es.TITLE` and its import (search for
   other users first; if there is one, it takes `AREA_TITLES` too only when it is one of these four files, else report
   it).
3. `test_erp_admin_channels.py`: delete the comment "The catalog joins AVAILABLE in a later step of its plan." and
   check `AVAILABLE` itself: if it already holds `catalog`, pass `AVAILABLE` unchanged instead of adding the entry
   again; if not, leave the code.

Test: `uv run pytest -q tests/integration/test_erp_admin_channels.py && uv run lint-imports && uv run mypy src`

## Step 19: The setting `company_anexos` `[worker]`

Files: `src/invoicebot/modules/catalog/settings.py`, `config/erp.example.yaml`, `docs/runbook.md`,
`tests/unit/test_catalog_settings_ruc.py`.

D1 (`R-C9` as the coordinator rewrites it). The company's own anexos, entered once in the live config.

1. `settings.py`: a frozen model `CompanyAnexo` with `code: str` and `address: str`; `CatalogSettings` gains
   `company_anexos: tuple[CompanyAnexo, ...] = ()`. Validation, each with its own message naming `company_anexos`:
   - `code` is exactly 4 ASCII digits (`^[0-9]{4}$`);
   - `address` is 1 to 120 characters after stripping;
   - at most 8 entries (the picker shows 8 rows with "Mantener" and "Sin anexo aún" in a list of 10, `R-C22`);
   - no two entries share a code.
     Update the class and module docstrings. The section stays `extra="forbid"`.
2. `config/erp.example.yaml`: under the commented `catalog:` section, commented lines with two synthetic entries
   (`code: "0001"`, `address: "AV. EJEMPLO 100, LIMA"`; `code: "0002"`, `address: "JR. EJEMPLO 200, CALLAO"`) and a
   comment: the real codes and addresses go in the live `erp.yaml` only, never in the repo; an empty or missing list
   means branches are saved without an anexo.
3. `docs/runbook.md`: where the catalog's settings are listed, add `company_anexos` with the same meaning and where the
   real values come from (the company's Ficha RUC, SOL), and that `erp.yaml` is read only at startup: after an edit, run `scripts/check_erp_config.py` on the file, then
   restart. A bad list makes `CatalogSettings.from_erp` raise `ValidationError`, and the ERP wiring turns the catalog off.
4. Cases: default `()`; two valid entries load in order; code `"001"`, `"00001"`, `"00a1"` and `"٠٠٠١"` (non-ASCII
   digits) → `ValidationError` naming `company_anexos`; a blank or 121-character address → the same; nine entries →
   the same; two entries with code `"0001"` → the same; `{"company_anexos": []}` → `()`.

Test: `uv run pytest -q tests/unit/test_catalog_settings_ruc.py`

## Step 20: The branch picker reads the config list `[inline: user-facing screens and copy]`

Files: `src/invoicebot/modules/catalog/screens_contacts.py`, `src/invoicebot/modules/catalog/texts_es.py`,
`tests/integration/catalog_db.py`, `tests/integration/test_catalog_contacts_branches_channels.py`,
`tests/unit/test_catalog_texts.py`; also
`tests/integration/catalog_chat.py` if that is where the tests build the catalog's settings (read both first).

`R-C9` as the coordinator's spec rows read after D1: the branch anexo is picked from `company_anexos`, "Sin anexo aún"
is kept, no SUNAT call. Use CA-141 exactly as that spec words it (the spec pull request merged in `82d4291`; if the rows do not
read that way, stop and tell the owner).

1. `_ask_anexo` drops its `lookup_ruc` call and its `SunatPortError` path: `offered` is
   `ctx.catalog.settings.company_anexos`. None configured → the branch is saved without asking, and an edit keeps its
   code, as when the company had no establishments. Otherwise the question is asked: the draft keeps
   `[[code, address]]` for the buttons already built in `_show_anexos`, whose buttons, "Mantener {code}" (when the
   branch has a code that is not on the list) and "Sin anexo aún" stay as they are, now with Step 7's tokens. Typed text
   at this question shows the question again.
2. `texts_es.py`: remove CA-142 and CA-218 (their only use was the SUNAT failure) after checking nobody else uses
   them; CA-141 and the `anexo_line` piece take the spec's wording.
3. `_ANEXO_ROWS` and its slice go (Step 19 caps the list at 8). The picker no longer imports `SunatPortError`; `ModuleDeps.company_ruc` is left alone (other modules may use it).
4. `catalog_db.py` (or `catalog_chat.py`): the tests' catalog settings get two synthetic anexos, `0001` and `0002`
   with the example addresses; `catalog_fake_sunat`'s company establishments are no longer read by the picker.
5. Cases, both channels, in the contacts and branches test (existing anexo cases are rewritten to this, not removed):
   - add a branch → the question lists both addresses, one button per code plus "Sin anexo aún"; picking `0002`
     saves anexo `0002` and the card shows it;
   - "Sin anexo aún" → saved without an anexo;
   - settings with no `company_anexos` → saved without asking;
   - no SUNAT call is made: a fake port that fails the test when called, passed through the whole flow;
   - editing a branch with `0002` → the button of `0002` is marked; "Sin anexo aún" removes the code; `0001`
     changes it;
   - editing a branch whose code `0009` is not on the list → "Mantener 0009" is offered and keeps it;
   - a button from another branch's question (Step 7) shows the question again and saves nothing;
   - editing a branch with code `0009` while `company_anexos` is empty is saved without asking and keeps `0009`;
   - typed text at the anexo question shows it again;
   - the old SUNAT-failure cases (CA-142, CA-218) are removed with their texts.

Test: `uv run pytest -q tests/integration/test_catalog_contacts_branches_channels.py tests/unit/test_catalog_texts.py && uv run mypy src && uv run lint-imports`
