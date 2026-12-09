"""Tone of the ERP chat texts: one voice, tú, never a mix with usted (R-K5)."""

import importlib
import re

from invoicebot.kernel.texts import Catalog

_MODULES = (
    "admin",
    "bank",
    "catalog",
    "expenses",
    "exports",
    "inbox",
    "purchases",
    "receipts",
    "results",
    "sales",
)

#: Forms that only address the reader as usted.
_USTED = re.compile(
    r"\b(usted|ustedes|envíe|escriba|elija|toque|pulse|revise|suba|haga|ponga|dígame|indique|presione"
    r"|seleccione|confirme|intente|vuelva|espere|adjunte|cargue|responda)\b",
    re.IGNORECASE,
)

#: The subjunctive after "que", "cuando" or "se" shares its spelling with the usted imperative.
_SUBJUNCTIVE = re.compile(r"\b(que|cuando|se)\b(\s+\w+){1,4}", re.IGNORECASE)


def _entries() -> dict[str, str]:
    found: dict[str, str] = {}
    for name in _MODULES:
        module = importlib.import_module(f"invoicebot.modules.{name}.texts_es")
        for value in vars(module).values():
            if isinstance(value, Catalog):
                found.update(value.entries)
    return found


def test_chat_texts_do_not_address_the_reader_as_usted() -> None:
    """R-K5: a chat text speaks to the reader as tú; "revise quién lo envió" was the one usted left."""
    mixed = [
        f"{text_id}: {text}"
        for text_id, text in _entries().items()
        if _USTED.search(_SUBJUNCTIVE.sub("", text))
    ]
    assert mixed == []
