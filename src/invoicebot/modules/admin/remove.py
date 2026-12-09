"""Admin → a person's "Dar de baja": ask to confirm, then remove them (R-K34)."""

from invoicebot.channels.base import Button
from invoicebot.kernel import removal, store
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import history
from invoicebot.modules.admin import texts_es as texts

#: The step that waits for the "Sí" of one person.
STEP = "rm_confirm"
#: Both buttons end in the person's tag.
ASK_PREFIX = "ad_rm_"
YES_PREFIX = "ad_rmok_"


async def offered(ctx: ModuleContext, profile_id: str) -> bool:
    """Only a person added in chat can be removed, and never by themselves."""
    return profile_id != ctx.person and await removal.removable(ctx.conn, profile_id)


async def ask(ctx: ModuleContext, person: store.Person, tag: str, back: Button) -> None:
    """Ask to confirm the removal (AD-171)."""
    await ctx.set_focus(STEP, {"person": person.profile_id})
    yes = Button(id=f"{YES_PREFIX}{tag}", title=ctx.texts[texts.YES_REMOVE_PERSON])
    await ctx.reply("AD-171", buttons=(yes, back), name=person.display_name)


async def run(ctx: ModuleContext, person: store.Person) -> bool:
    """Remove the person, and tell the admin (AD-173) and who was covering their work (AD-029).

    False when another admin removed them first.
    """
    holders = await removal.remove(ctx.conn, person.profile_id, ctx.now, ctx.sender_key)
    if holders is None:
        return False
    await history.record(ctx, "person_removed", person.profile_id, {})
    await ctx.close_focus()
    await ctx.reply("AD-173", name=person.display_name)
    for holder in holders:
        await ctx.notify(holder, "AD-029", name=person.display_name)
        ctx.refresh_menu(holder)
    ctx.refresh_menu(person.profile_id)
    ctx.person_removed(person.profile_id)
    return True
