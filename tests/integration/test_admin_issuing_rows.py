"""E-D610: Ajustes → Embarques shows what issuing lacks as read-only rows, falta or puesto, never a value."""

from pathlib import Path
from typing import Any, cast

import pytest

from integration.catalog_chat import CatalogChat, Replies
from integration.exports_chat import clean_exports, exports_chat  # noqa: F401 - the fixture empties the tables
from integration.sales_chat import sales_deps, with_data_dir
from invoicebot.channels.base import Button
from invoicebot.config.loader import load_config
from invoicebot.erp_seams import SeamInputs, with_issuer
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import EXPORTS
from invoicebot.modules.admin import settings_screens
from invoicebot.secrets import SecretStore
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_EXAMPLE_CONFIG = Path(__file__).parents[2] / "config" / "example.yaml"
_SECRET_VALUE = "ensayo-valor-secreto"  # noqa: S105  a made-up value, to prove it is never shown
_GROUP = f"{settings_screens.PREFIX}group_{EXPORTS}"
_SERIES = "exports.issuing_series_invoice"
_ROWS = {
    "Certificado SUNAT": "exports.sunat_certificate",
    "Clave certificado": "exports.sunat_certificate_password",
    "Usuario SOL": "exports.sunat_sol_user",
    "Clave SOL": "exports.sunat_sol_password",
    "Emisor real": "exports.issuer",
}


def _chat(pool: Pool, tmp_path: Path, held: dict[str, str]) -> CatalogChat:
    """The owner's chat, with the host's deps made from a store that holds ``held``."""
    deps = with_data_dir(sales_deps(), tmp_path)
    inputs = SeamInputs(
        load_config(_EXAMPLE_CONFIG),
        tmp_path,
        cast(Any, object()),
        cast(Any, object()),
        (),
        override=ErpConfig(enabled=("sales", "exports")),
    )
    wired = with_issuer(deps, inputs, SecretStore(held).names("sunat_"))
    return exports_chat(pool, tmp_path, "telegram", "o", wired)


def _button(replies: Replies, title: str) -> Button:
    [found] = [button for sent in replies for button in sent.buttons if button.title == title]
    return found


async def _card(chat: CatalogChat, key: str) -> tuple[str, list[str]]:
    [card] = await chat.press(f"{settings_screens.CARD}{key}")
    return card.text, [button.title for button in card.buttons]


async def test_a_secret_in_the_store_is_puesto_and_the_rest_falta(db_pool: Pool, tmp_path: Path) -> None:
    """E-D610: the card of a row says "puesto" or "falta", and has no "Cambiar"."""
    chat = _chat(db_pool, tmp_path, {"sunat_sol_user": _SECRET_VALUE})

    shown = {title: await _card(chat, key) for title, key in _ROWS.items()}

    assert "puesto" in shown["Usuario SOL"][0]
    for title in ("Certificado SUNAT", "Clave certificado", "Clave SOL", "Emisor real"):
        assert "falta" in shown[title][0]
    for text, buttons in shown.values():
        assert "Cambiar" not in buttons
        assert _SECRET_VALUE not in text


async def test_the_group_lists_every_row_with_its_state(db_pool: Pool, tmp_path: Path) -> None:
    """E-D610: the Embarques list has a row per series, secret and the issuer, and no value among them."""
    chat = _chat(db_pool, tmp_path, {"sunat_certificate": _SECRET_VALUE})

    rows: dict[str, str | None] = {}
    replies = await chat.press(_GROUP)
    while True:  # a long group is shown in pages ending in "Más" (R-G3)
        [sent] = replies
        rows |= {button.title: button.description for button in sent.buttons}
        more = [
            button for button in sent.buttons if button.id.startswith(f"{settings_screens.PREFIX}grouppage_")
        ]
        if not more or more[0].id.startswith(f"{settings_screens.PREFIX}grouppage_0_"):  # the last wraps
            break
        replies = await chat.press(more[0].id)
    assert rows["Certificado SUNAT"] == "puesto"
    assert rows["Usuario SOL"] == "falta"
    assert rows["Emisor real"] == "falta"
    assert rows["Serie de la factura"] == "falta"
    assert _SECRET_VALUE not in "".join(str(description) for description in rows.values())


async def test_an_old_change_button_shows_the_row_and_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """E-D610: a stale "edit", "save", "orig" or "yes" button of a read-only row only shows it again."""
    chat = _chat(db_pool, tmp_path, {})
    key = "exports.sunat_certificate"

    for verb in ("edit", "save", "orig", "yes"):
        [shown] = await chat.press(f"{settings_screens.PREFIX}{verb}_{key}")
        assert shown.rule_id == "AD-066"
        assert "falta" in shown.text

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_settings WHERE key = %s", (key,))
        assert await cur.fetchone() == (0,)


async def test_a_series_is_falta_until_one_is_typed(db_pool: Pool, tmp_path: Path) -> None:
    """E-D610: no series reads "falta"; a valid one typed in the same screen flips it."""
    chat = _chat(db_pool, tmp_path, {})
    text, _ = await _card(chat, _SERIES)
    assert "falta" in text

    await chat.press(f"{settings_screens.PREFIX}edit_{_SERIES}")
    preview = await chat.send("f001")
    await chat.press(_button(preview, "Guardar").id)

    text, _ = await _card(chat, _SERIES)
    assert "F001" in text
    assert "falta" not in text


async def test_a_malformed_series_stays_falta(db_pool: Pool, tmp_path: Path) -> None:
    """R-E40: a series that does not fit is refused, so the row still reads "falta"."""
    chat = _chat(db_pool, tmp_path, {})

    await chat.press(f"{settings_screens.PREFIX}edit_{_SERIES}")
    refused = await chat.send("E001")

    assert refused[0].rule_id != "AD-077"
    assert "falta" in (await _card(chat, _SERIES))[0]
