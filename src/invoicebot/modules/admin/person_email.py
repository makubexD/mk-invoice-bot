"""Admin → a person's "Correo": the copy address of the company mail (admin spec R-A22).

The address is untrusted text that later becomes a mail header, so it is one short address with
nothing that could add another. It is never written to the audit trail or a log, and when someone
else changes it only its owner is sent it (E-D212).
"""

from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import history

STEP = "mail_ask"
_REMOVE = "-"
_ECHO_CHARS = 40


async def ask(ctx: ModuleContext, person: store.Person, back: Button) -> None:
    """Ask for the person's address (AD-036)."""
    await ctx.set_focus(STEP, {"person": person.profile_id})
    await ctx.reply("AD-036", buttons=(back,), name=person.display_name)


async def _tell(ctx: ModuleContext, owner: str, before: str | None, email: str | None) -> None:
    """Tell ``owner`` who saved (AD-033) or removed (AD-034) their address, if someone else did."""
    if owner == ctx.person or before == email:
        return
    names = {person.profile_id: person.display_name for person in await store.list_people(ctx.conn)}
    text_id = "AD-034" if email is None else "AD-033"
    await ctx.notify(owner, text_id, who=names.get(ctx.person, ctx.person), email=email or before)


async def take(ctx: ModuleContext, person: store.Person, text: str, back: Button, after: str) -> None:
    """Save or remove the typed address (AD-038, AD-060); anything else is asked again (AD-037).

    ``after`` is the step of the screen "Volver" goes to, so it knows the person it left.
    """
    text = text.strip()
    if text != _REMOVE and not is_mail_address(text):
        await ctx.reply("AD-037", buttons=(back,), text=text[:_ECHO_CHARS])
        return
    email = None if text == _REMOVE else text
    before = await store.set_email(ctx.conn, person.profile_id, email)
    await history.record(
        ctx,
        "person_email_removed" if email is None else "person_email_saved",
        person.profile_id,
        {"field": "email"},
    )
    await _tell(ctx, person.profile_id, before, email)
    await ctx.set_focus(after, {"person": person.profile_id})
    await ctx.reply("AD-060" if email is None else "AD-038", buttons=(back,), name=person.display_name)
