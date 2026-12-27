# Lane B: a store card and a learned link coexist

Lane B of `docs/plan-stores-one-place.md`. It builds rule 2 of D257 (`specs/05-open-questions.md`): `qr_link`
stands aside only for an issuer whose store card settles the fetch.

Today `qr_link` follows no link for an issuer that has a store card, whatever the card says
(`fetchers/qr_link.py`, `_plan`, the `store_rucs` set built in `app.py` from every card). Of the 14 cards, 4 name
an `active` portal, 1 is `manual`, 6 name one of the 5 `todo` portals and 3 name no portal. For those last 9
stores no portal fetches, and the bot can never learn their link. Once the cards live in the ops repo beside the
learned links (D258), a store will often have both.

The spec and doc lines are already merged (R-5.2, the platform map). This lane changes code and tests only.

## Files of this lane

Only these. Another lane owns every other file.

- `src/invoicebot/fetchers/qr_link.py`
- `src/invoicebot/app.py` (the one argument of `QrLinkDeps` in `_fetcher_builders`)
- `tests/unit/test_fetchers_qr_link.py`
- `tests/unit/test_app_wiring.py`

Not touched, on purpose: `pipeline/fetch.py` and its tests (lane A), `fetchers/portal.py`, `config/`.

## Design

- The rule has one home, a function in `fetchers/qr_link.py`, as `allowed_hosts` is in `fetchers/qr_url.py`:

  ```python
  def issuers_served(directory: StoreDirectory) -> frozenset[str]:
      """Return the issuers whose store card settles the fetch: an active portal, or none at all (D257)."""
  ```

  A RUC is in the set when its card's `portal` is `MANUAL_PORTAL` (`invoicebot.config.checks`), or is the key of a
  portal in `directory.portals` whose `status` is `"active"`. A card with no portal, a card whose portal is
  `todo` or `broken`, and a card that names a key the directory lacks are not in it.

- The field `QrLinkDeps.store_rucs` becomes `served_rucs`, with the comment "Issuers whose store card settles the
  fetch (an active portal, or `manual`); the store directory decides for them (D257)". `_plan` reads it as
  before. `app.py` passes `served_rucs=issuers_served(directory)`.
- Nothing else of D254 and D256 changes: the SUNAT gate, the veto, the request guard (R-5.10) and the rules of an
  approval are the same for these issuers as for an issuer with no card.
- **Known limit, not changed here:** a QR link on the host of any portal file stays `qr_url`'s, whatever that
  portal's status (`_own_link`, `known_hosts` from `allowed_hosts`). `qr_link` does not open it and learns
  nothing from it. All 5 `todo` portals have a URL, so for their 6 stores this lane helps only when the receipt's
  QR link is on another host. The 3 stores with no portal have no such host. An approved learned link serves all
  9 either way.

## Threats

The change widens who `qr_link` follows links for: the issuers whose card names a `todo` or `broken` portal, or
no portal (on 2026-12-27, 9 stores: 6 on the 5 `todo` portals and 3 with none). For them a QR link on a host the
bot does not know is now opened
in the sandboxed browser after SUNAT's code 1, as for any unknown issuer. No new kind of request is made, the
guard and the caps are unchanged, and the owner's veto (BR-S12) works for them too. A card that names an
`active` portal or `manual` still stops every link, so a person can always take a store out of `qr_link`'s reach
by its card.

## Step 1: `qr_link` stands aside only for a served issuer `[worker]`

Files: `src/invoicebot/fetchers/qr_link.py`, `src/invoicebot/app.py`, `tests/unit/test_fetchers_qr_link.py`,
`tests/unit/test_app_wiring.py`.

Change:

- `qr_link.py`: add `issuers_served` (above), import `StoreDirectory` from `invoicebot.config.models` and
  `MANUAL_PORTAL` from `invoicebot.config.checks`; rename the field to `served_rucs` with the new comment; `_plan`
  uses the new name. Run `uv run lint-imports`: if the import of `config.checks` breaks a contract, stop and say
  so (`fetchers/portal.py` already imports it).
- `app.py`, `_fetcher_builders`: `store_rucs=frozenset(directory.stores)` becomes
  `served_rucs=issuers_served(directory)`; import `issuers_served` on the existing `fetchers.qr_link` import line.
- The test file's two uses of `store_rucs` take the new name.

Tests (docstrings start with `D257`; the values are the synthetic ones of `config/example.yaml`):

| Case                                                                                                                                                                                                          | Expected                                                                                                   |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `issuers_served`: a card whose portal is a key with `status: active`                                                                                                                                          | the RUC is in the set                                                                                      |
| `issuers_served`: a card whose portal is `manual`                                                                                                                                                             | the RUC is in the set                                                                                      |
| `issuers_served`: a card whose portal is a key with `status: todo`                                                                                                                                            | the RUC is not in the set                                                                                  |
| `issuers_served`: a card whose portal is a key with `status: broken`                                                                                                                                          | the RUC is not in the set                                                                                  |
| `issuers_served`: a card with `portal: null`                                                                                                                                                                  | the RUC is not in the set                                                                                  |
| `issuers_served`: a card whose portal key is not in `directory.portals`                                                                                                                                       | the RUC is not in the set                                                                                  |
| `issuers_served`: an empty directory                                                                                                                                                                          | the empty set                                                                                              |
| fetch: the issuer is in `served_rucs` (the existing test, renamed "served by its store card")                                                                                                                 | `NO_URL`, no request, no open                                                                              |
| fetch: `served_rucs` is `issuers_served` of a directory whose card for the issuer names a `todo` portal, and the issuer has an approved learned link                                                          | the fetch is `OK` with the files, as the existing approved-link test                                       |
| fetch: the same directory, nothing learned for the issuer, and the receipt has a QR link on a host no portal names                                                                                            | the link is followed and the fetch is `OK` with `link` set, as the existing test of an issuer with no card |
| wiring, in `test_app_wiring.py` beside `test_qr_link_asks_through_the_client_that_keeps_no_cookies`: the registries are built from a directory with one card on an `active` portal and one on a `todo` portal | the `QrLinkDeps` built has `served_rucs` equal to the set of the first card's RUC only                     |

If `Store` or `Portal` cannot be built with these values in a unit test (a validator refuses them), stop and say
which one.

Test: `uv run pytest -q tests/unit/test_fetchers_qr_link.py tests/unit/test_app_wiring.py`, then
`uv run mypy src && uv run lint-imports`.

## Finish

As `skills/next/SKILL.md` says. The diff is small, but it changes which outside links are followed, so the review
is the full tier (`py-code-reviewer` and `py-security-auditor`, Opus, high). The finish does not edit the
roadmap. The full suite runs in CI, not here.

## After merge (host steps, each with the owner's GO)

1. Deploy main to live. No config change and no migration.
2. Proof, when one comes: a receipt with a QR link from a store whose card names a `todo` portal. Expect the log
   line `qr link fetch ended` for it and, when the link works, the BR-S12 notice.
