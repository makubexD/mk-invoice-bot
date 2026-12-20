"""Edge review e3 of expenses: a button of an older question shows the open one again (R-C22)."""

from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace
from typing import Any

import pytest

from invoicebot.modules.expenses import screens_actions, screens_attach, screens_new, screens_proof

_OPEN_TOKEN = 5
_OLD_TOKEN = 999


class _Texts(defaultdict[str, str]):
    def __missing__(self, key: str) -> str:
        return key


class _Ctx:
    """What a screen reads of the chat: its focus, its texts, and what it sends."""

    def __init__(
        self, step: str, state: dict[str, Any], *, module: str = "expenses", focus_module: str | None = None
    ) -> None:
        self.module = SimpleNamespace(name=module)
        self.focus = SimpleNamespace(module=focus_module or module, step=step, state=state)
        self.texts = _Texts()
        self.replies: list[tuple[str, dict[str, Any]]] = []
        self.focus_set: list[tuple[str, dict[str, Any]]] = []

    async def reply(self, key: str, **kw: Any) -> None:
        self.replies.append((key, kw))

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        self.focus_set.append((step, state))
        self.focus = SimpleNamespace(module=self.module.name, step=step, state=state)


_MSG: Any = SimpleNamespace()
_SEAMS: Any = SimpleNamespace()


@pytest.mark.asyncio
async def test_a_gas_back_button_while_another_module_focus_is_open_opens_the_menu(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-K46: "Volver" pressed with another module's focus open ignores that focus and opens GA-001."""

    async def home(_ctx: Any, _seams: Any, _msg: Any, _arg: str) -> None:
        seen.append("home")

    seen: list[str] = []
    monkeypatch.setattr(screens_proof, "SCREENS", {"home": home})
    draft = screens_proof.new_draft("new")
    state = {**draft, "trail": [["otro_paso", {"ask": draft["ask"]}]]}
    ctx = _Ctx(screens_new.PROOF_STEP, state, focus_module="bank")
    await screens_proof._back(ctx, _SEAMS, _MSG, f"1.{screens_new.PROOF_STEP}_{draft['ask']}")  # type: ignore[arg-type]
    assert seen == ["home"]
    assert ctx.focus_set == []
    assert ctx.replies == []


@pytest.mark.asyncio
async def test_a_stale_kind_at_adjuntar_asks_the_kind_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-C22: an old GA-010 row pressed while a newer GA-010 is open shows the open one, not the home."""

    async def named(_ctx: Any, _expense_id: int) -> list[Any]:
        return []

    monkeypatch.setattr(screens_attach, "_named", named)
    ctx = _Ctx(screens_attach.ATTACH_STEP, {"expense_id": 7, "number": "G-2026-12-07", "ask": _OPEN_TOKEN})
    await screens_attach._picked_kind(ctx, _SEAMS, _MSG, f"guia_{_OLD_TOKEN}")  # type: ignore[arg-type]
    assert [key for key, _ in ctx.replies] == ["GA-010"]
    assert ctx.focus_set[0][0] == screens_attach.ATTACH_STEP
    assert ctx.focus_set[0][1]["ask"] == _OPEN_TOKEN


@pytest.mark.asyncio
async def test_a_stale_kind_with_a_kind_chosen_asks_the_file_again() -> None:
    """R-C22: once a kind is chosen the open question is GA-011, the file."""
    state = {"expense_id": 7, "number": "G-2026-12-07", "ask": _OPEN_TOKEN, "kind": "guia"}
    ctx = _Ctx(screens_attach.ATTACH_STEP, state)
    await screens_attach._picked_kind(ctx, _SEAMS, _MSG, f"quote_{_OLD_TOKEN}")  # type: ignore[arg-type]
    assert [(key, kw["record"]) for key, kw in ctx.replies] == [("GA-011", "G-2026-12-07")]
    assert ctx.focus_set[0][1]["kind"] == "guia"


@pytest.mark.asyncio
async def test_a_stale_account_at_registrar_pago_asks_the_proof_again() -> None:
    """R-C22: an old account button while GA-011 waits for the proof shows GA-011, not the home."""
    state = {**screens_proof.new_draft("pay"), "expense_id": 7, "number": "G-2026-12-07"}
    ctx = _Ctx(screens_actions.PAY_STEP, state)
    await screens_proof._picked_account(ctx, _SEAMS, _MSG, f"BCP_{_OLD_TOKEN}")  # type: ignore[arg-type]
    assert [(key, kw["record"]) for key, kw in ctx.replies] == [("GA-011", "G-2026-12-07")]


@pytest.mark.asyncio
async def test_a_stale_button_at_nuevo_gasto_asks_the_proof_again() -> None:
    """R-C22: an old button while GA-002 waits for the proof shows GA-002, not the home."""
    ctx = _Ctx(screens_new.PROOF_STEP, screens_proof.new_draft("new"))
    await screens_new._without_ruc(ctx, _SEAMS, _MSG, f"si_{_OLD_TOKEN}")  # type: ignore[arg-type]
    assert [key for key, _ in ctx.replies] == ["GA-002"]


@pytest.mark.asyncio
async def test_a_stale_category_button_at_cambiar_categoria_lists_the_categories_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-C22: an old "Más" while a newer category list is open shows the open list from its first page."""
    seen: list[tuple[int, int, str, str]] = []

    async def category_page(
        _ctx: Any, start: int, token: int, pick: str, more: str, root: Any = None
    ) -> tuple[Any, ...]:
        seen.append((start, token, pick, more))
        return ()

    monkeypatch.setattr(screens_actions, "category_page", category_page)
    state = {"expense_id": 7, "number": "G-2026-12-07", "ask": _OPEN_TOKEN}
    ctx = _Ctx(screens_actions._CATEGORY_STEP, state)
    await screens_actions._more_categories(ctx, _SEAMS, _MSG, f"9_{_OLD_TOKEN}")  # type: ignore[arg-type]
    assert seen == [(0, _OPEN_TOKEN, "setcat", "recats")]
    assert ctx.replies == [("GA-007", {"buttons": (), "record": "G-2026-12-07"})]


@pytest.mark.asyncio
async def test_a_stale_confirmation_at_anular_asks_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-C22: an old "Anular" confirmation while a newer one is open shows the open one, writes nothing."""
    expense = SimpleNamespace(id=7, number="G-2026-12-07")

    async def unpaid(_ctx: Any, expense_id: int | None) -> Any:
        assert expense_id == 7
        return expense

    monkeypatch.setattr(screens_actions, "_unpaid", unpaid)
    state = {"expense_id": 7, "number": "G-2026-12-07", "ask": _OPEN_TOKEN}
    ctx = _Ctx(screens_actions._VOID_STEP, state)
    await screens_actions._confirm_void(ctx, _SEAMS, _MSG, f"si_{_OLD_TOKEN}")  # type: ignore[arg-type]
    assert [key for key, _ in ctx.replies] == ["GA-016"]
    assert ctx.focus_set[0][1]["ask"] == _OPEN_TOKEN
    buttons = ctx.replies[0][1]["buttons"]
    assert buttons[0].id.endswith(f"_si_{_OPEN_TOKEN}")
