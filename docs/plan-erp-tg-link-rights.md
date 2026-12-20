# Plan: who may link a Telegram (owner question 1b, approved 2026-12-20)

(a) Only the owner, the person themself, or an admin holding all of the person's areas may link a Telegram.
(b) The person is told on WhatsApp. (c) A card number with a code but no `+`: unchanged, no code.
WhatsApp link rights and unlinking do not change.

## Step 1: check and notice `[worker]`

Files: `src/invoicebot/kernel/invites.py`, `src/invoicebot/modules/admin/handler.py`,
`src/invoicebot/modules/admin/invite_number.py`, `src/invoicebot/modules/admin/texts_es.py`.

- `kernel/invites.py`: new public `async def may_link_telegram(conn, roles, actor, target) -> bool`, the one home
  of the rule (E-D747). False unless `roles.may_link(actor, target)`. True when `actor` is
  `roles.owner_profile` or `target`. Else True only when
  `areas_for(roles.of(target), await store.granted_areas(conn, target, await store.db_now(conn)))` (covers count) is
  a subset of `areas_for(roles.of(actor), await store.own_areas(conn, actor))` (a cover does not count).
  Do not change `Roles.may_link`.
- `kernel/invites.py:_link_telegram` (redeem): use `may_link_telegram` in place of `roles.may_link` (keep
  `_maker_may`). After the welcome, when `person.whatsapp is not None or await store.whatsapp_linked(conn, pid)`,
  `queue_message` to `Addressee(_WHATSAPP, pid)` the text `registry.texts["AD-756"]` with `rule_id="AD-756"`
  (constant beside `_TELEGRAM_LINKED_NOTICE`). Same transaction.
- `handler.py:_link_telegram` (the press): use `may_link_telegram(ctx.conn, self._roles, ctx.person, ...)`.
- `handler.py:_show_person`: the outer `self._roles.may_link` stays (unlink follows it); `can_link` also requires
  `may_link_telegram`. `_unlink_telegram` is unchanged.
- `invite_number.py` (the "Vincular Telegram" button after adding by number): use `may_link_telegram`.
- `texts_es.py`: `"AD-756": "Vincularon un Telegram a tu usuario: desde ahora el bot te escribe ahí. Si no fuiste tú,
  avisa al dueño."`

Test: `uv run pytest -q tests/integration/test_erp_invites_channels.py tests/integration/test_kernel_invites.py`

## Step 2: tests `[worker]`

File: `tests/integration/test_erp_invites_channels.py`. Docstrings start with `R-K36, E-D747:`.

1. A database admin (own `admin` area) holding all the target's areas: `may_link_telegram` is True.
2. The same admin, target with one more area: False; the person card has no "Vincular Telegram"; a stale press of
   that button sends no AD-752.
3. The admin holds the missing area only through a cover: False.
4. The target holds an extra area only through a cover: False.
5. The owner and the config admin: True for that same target.
6. A code made while allowed, then the target is granted an area the maker lacks: opening it links nothing
   (no `telegram` address resolves to the person).
7. That refused admin still gets "Desvincular Telegram" on a linked person.
8. A successful link queues AD-756 once, to the person on the `whatsapp` channel; AD-753 still goes to the maker.
9. A person with a WhatsApp link rule: the "Vincular WhatsApp" button is still there for the refused admin.

Test: `uv run pytest -q tests/integration/test_erp_invites_channels.py`

## Step 3: spec and question `[worker]`

Files: `specs/erp/mvp0/spec.md`, `docs/owner-questions.md`.

- New decision row after the last `E-D` row of the decisions table: `E-D747` | Who may link a Telegram (amends
  E-D215 and R-K36, Telegram only; owner 2026-12-20). The owner, the person themself, or an admin who may link under
  E-D215 and holds, without covers, every area the person has now, covers included. Checked when the button is
  shown, pressed and when the code is opened. When a Telegram is linked and the person has a WhatsApp, they are told
  there (AD-756); outside the free window it waits (E-D220). Unlinking keeps E-D215.
- R-K36: "for whoever may link (E-D215)" becomes "for whoever may link it (E-D747)", and add that the person is told
  on WhatsApp (AD-756). No other rows change.
- `docs/owner-questions.md`: only question 1b. In its section put "**Decided** 2026-12-20: the recommended option of
  a, b and c (E-D747). Built." above the old text, and mark its row in the index table the same way other decided
  and built rows are marked.

Test: none (docs).
