"""Admin → a person's "Correo": the copy address of the company mail (admin spec R-A22).

The address is untrusted text that later becomes a mail header, so it is one short address with
nothing that could add another. It is never written to the audit trail or a log.
"""

import re

from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.kernel.registry import ModuleContext

STEP = "mail_ask"
#: The step of the screen "Volver" goes to, so it knows the person it left.
_PERSON_STEP = "person"
_REMOVE = "-"
_MAX_CHARS = 254
_ECHO_CHARS = 40
#: One address, ``x@y.z``: no space, and nothing that separates or wraps addresses in a header.
_PART = r'[^@\s,;:<>()\[\]"\\]+'
_ADDRESS = re.compile(rf"{_PART}@{_PART}\.{_PART}")


def _is_address(text: str) -> bool:
    return len(text) <= _MAX_CHARS and text.isprintable() and _ADDRESS.fullmatch(text) is not None


async def ask(ctx: ModuleContext, person: store.Person, back: Button) -> None:
    """Ask for the person's address (AD-036)."""
    await ctx.set_focus(STEP, {"person": person.profile_id})
    await ctx.reply("AD-036", buttons=(back,), name=person.display_name)


async def take(ctx: ModuleContext, person: store.Person, text: str, back: Button) -> None:
    """Save or remove the typed address (AD-038, AD-060); anything else is asked again (AD-037)."""
    text = text.strip()
    if text != _REMOVE and not _is_address(text):
        await ctx.reply("AD-037", buttons=(back,), text=text[:_ECHO_CHARS])
        return
    email = None if text == _REMOVE else text
    await store.set_email(ctx.conn, person.profile_id, email)
    await ctx.audit(
        "person_email_removed" if email is None else "person_email_saved",
        person.profile_id,
        {"field": "email"},
    )
    await ctx.set_focus(_PERSON_STEP, {"person": person.profile_id})
    await ctx.reply("AD-060" if email is None else "AD-038", buttons=(back,), name=person.display_name)
