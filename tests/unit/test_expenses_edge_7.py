"""Edge review 7 of expenses: an expired proof asks for the file again (R-G4, GA-002, GA-011)."""

from __future__ import annotations

from collections import defaultdict
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from invoicebot.kernel.files import MediaRefused
from invoicebot.modules.expenses import screens_actions, screens_new, screens_proof

_PROOF = {
    "channel": "whatsapp",
    "attachment": {"kind": "photo", "media_ref": "m1", "mime": "image/jpeg", "size": 10},
}


class _Ctx:
    def __init__(self) -> None:
        self.replies: list[tuple[str, dict[str, Any]]] = []
        self.focus_set: list[tuple[str, dict[str, Any]]] = []
        self.after: list[Any] = []
        self.timezone = "UTC"
        self.module = SimpleNamespace(name="expenses")
        self.focus: Any = None
        self.texts: defaultdict[str, str] = defaultdict(str)

    async def reply(self, key: str, **kw: Any) -> None:
        self.replies.append((key, kw))

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        self.focus_set.append((step, state))
        self.focus = SimpleNamespace(module=self.module.name, step=step, state=state)

    def after_commit(self, job: Any) -> None:
        self.after.append(job)


class _Media:
    async def read(self, channel: str, attachment: object) -> object:
        raise MediaRefused("expired")


@asynccontextmanager
async def _hold():  # type: ignore[no-untyped-def]
    yield


def _seams() -> Any:
    return SimpleNamespace(
        media=_Media(),
        slots=SimpleNamespace(hold=_hold),
        env=lambda tz: None,
    )


def _draft(flow: str) -> dict[str, Any]:
    return {
        **screens_proof.new_draft(flow),
        "proof": _PROOF,
        "amount": "10",
        "currency": "PEN",
        "paid_on": "2026-12-01",
    }


@pytest.mark.asyncio
async def test_payment_of_expired_proof_returns_none() -> None:
    """R-G4: media the channel refuses is None, not an exception."""
    assert await screens_proof.payment_of(_seams(), _draft("new")) is None


@pytest.mark.asyncio
async def test_create_expired_proof_asks_for_the_proof_again() -> None:
    """GA-002: a new expense whose proof expired asks for it again and creates nothing."""
    ctx = _Ctx()
    await screens_new._create(ctx, _seams(), _draft("new"), 1)  # type: ignore[arg-type]
    assert [key for key, _ in ctx.replies] == ["GA-002"]
    assert ctx.focus_set[0][0] == screens_new.PROOF_STEP
    assert ctx.after == []


@pytest.mark.asyncio
async def test_record_payment_expired_proof_asks_for_the_proof_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """GA-011: a payment whose proof expired asks for the file again and writes nothing."""
    expense = SimpleNamespace(id=5, number="G-5")

    async def allowed(*_a: object, **_k: object) -> object:
        return expense

    monkeypatch.setattr(screens_actions, "allowed_expense", allowed)
    monkeypatch.setattr(screens_actions, "with_currency", lambda _s, d: d)
    ctx = _Ctx()
    draft = {**_draft("pay"), "expense_id": 5, "account": "x"}
    await screens_actions._record_payment(ctx, _seams(), draft)  # type: ignore[arg-type]
    assert [(key, kw["record"]) for key, kw in ctx.replies] == [("GA-011", "G-5")]
    assert ctx.focus_set[0][0] == screens_actions.PAY_STEP
    assert ctx.after == []
