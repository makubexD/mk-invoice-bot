"""Whether the bot may use a Drive file an admin pasted, for Ajustes and "Datos" (R-A20)."""

from invoicebot.kernel.storage import FileFacts

#: Drive allows a name too long for one chat message.
_NAME_MAX_CHARS = 80


def unusable(facts: FileFacts) -> str | None:
    """The text that says why the bot may not use this file, or None (E-D211)."""
    if not facts.owned:
        return "AD-093"
    return None if facts.writable else "AD-094"


def shown_name(facts: FileFacts) -> str:
    """The file's name, short enough to show."""
    return facts.name[:_NAME_MAX_CHARS]
