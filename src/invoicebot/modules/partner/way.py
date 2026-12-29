"""Where an idle focus of the partner module was and how to pick it up (R-K47, E-D880)."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner.screens_build import LINE_STEP as BUILD_LINE_STEP
from invoicebot.modules.partner.screens_markup import LINE_STEP as MARKUP_LINE_STEP
from invoicebot.modules.partner.screens_markup import TOTAL_STEP
from invoicebot.modules.partner.screens_owner import (
    NOTE_STEP,
    RATE_STEP,
    STEP_ADD_EMAIL,
    STEP_RENAME,
    STEP_SEARCH,
)
from invoicebot.modules.sales import api as sales_api

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    BUILD_LINE_STEP: "PD-141",
    MARKUP_LINE_STEP: "PD-142",
    TOTAL_STEP: "PD-143",
    "partner_owner_new_name": "PD-144",
    STEP_RENAME: "PD-145",
    NOTE_STEP: "PD-146",
    RATE_STEP: "PD-147",
}
DEFAULT = "PD-136"

#: The press that asks a quotation step's question again, by the step that keeps ``quote_id``.
_QUOTE_PRESS = {BUILD_LINE_STEP: "open", MARKUP_LINE_STEP: "perline", TOTAL_STEP: "ontotal"}
#: The owner's press that asks a step's question again, by the step that keeps ``version_id``.
_VERSION_PRESS = {NOTE_STEP: "return", RATE_STEP: "typerate"}
#: The owner's press that asks a step's question again, by the step that keeps ``company_id``.
_COMPANY_PRESS = {STEP_RENAME: "rename", STEP_ADD_EMAIL: "addemail", STEP_SEARCH: "company"}


@dataclass(frozen=True)
class OwnerWords:
    """The text ids the owner's partner steps use in the catalog of the module that hosts them (admin)."""

    quote: str
    quote_button: str
    company: str
    company_button: str


@dataclass(frozen=True)
class _Ask:
    """How a quotation step asks again: the button prefix, the press by step and the two text ids."""

    prefix: str
    press: dict[str, str]
    place: str
    button: str


def _kept(state: Mapping[str, Any], key: str) -> int | None:
    """A whole number the focus keeps, or None (a bool is not one)."""
    value = state.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _button(prefix: str, press: str, arg: int, title: str) -> Button:
    return Button(id=f"{prefix}{press}_{arg}", title=title[:BUTTONS_LABEL_MAX_CHARS])


async def _quote_way(
    conn: AsyncConnection[Any],
    focus: Focus,
    texts: Mapping[str, str],
    plain: WayBack,
    ask: _Ask,
) -> WayBack | None:
    """The quotation the step keeps (by ``quote_id``, or by ``version_id`` for the owner's steps)."""
    if focus.step not in ask.press:
        return None
    quote_id = _kept(focus.state, "quote_id")
    version_id = _kept(focus.state, "version_id")
    if quote_id is None and version_id is not None:
        quote_id = await store.quote_of_version(conn, version_id)
    quote = None if quote_id is None else await sales_api.get_quote(conn, quote_id)
    if quote is None:
        return None
    arg = version_id if version_id is not None else quote.id
    return WayBack(
        texts[ask.place].format(step=plain.place, number=quote.number),
        plain.back,
        (_button(ask.prefix, ask.press[focus.step], arg, texts[ask.button].format(number=quote.number)),),
    )


async def _company_way(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack, words: OwnerWords
) -> WayBack | None:
    """The company the owner's step keeps."""
    company_id = _kept(focus.state, "company_id")
    company = None if company_id is None else await store.get_company(conn, company_id)
    if company is None or focus.step not in _COMPANY_PRESS:
        return None
    return WayBack(
        texts[words.company].format(step=plain.place, company=company.name),
        plain.back,
        (
            _button(
                ids.OWNER_PREFIX,
                _COMPANY_PRESS[focus.step],
                company.id,
                texts[words.company_button].format(company=company.name),
            ),
        ),
    )


async def owner_way(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack, words: OwnerWords
) -> WayBack | None:
    """The owner's partner steps (run under admin): name the quotation or company, one press to ask again."""
    if focus.step in _VERSION_PRESS:
        ask = _Ask(ids.OWNER_PREFIX, _VERSION_PRESS, words.quote, words.quote_button)
        return await _quote_way(conn, focus, texts, plain, ask)
    return await _company_way(conn, focus, texts, plain, words)


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the quotation a collaborator's step is about and give the press that asks again (R-K47)."""
    ask = _Ask(ids.PREFIX, _QUOTE_PRESS, "PD-148", texts_es.OPEN_BUTTON)
    return await _quote_way(conn, focus, texts, plain, ask)


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "colaborador"), _record)
