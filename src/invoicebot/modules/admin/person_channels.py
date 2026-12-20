"""A person's channels on their card: what they have, and linking or unlinking Telegram (R-K36, R-K37)."""

from __future__ import annotations

from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.kernel.people import new_invite_code, telegram_link_text
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import history
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.limits import INVITE_TTL


async def line(ctx: ModuleContext, profile_id: str) -> str:
    """Return the "Canales:" line of the person's card, empty for someone not added in chat (R-K39)."""
    channels = await store.channels_of(ctx.conn, profile_id)
    if channels is None or not any(channels):
        return ""
    telegram, whatsapp = channels
    one = texts.ONLY_TELEGRAM if telegram else texts.ONLY_WHATSAPP
    named = ctx.texts[texts.BOTH_CHANNELS if telegram and whatsapp else one]
    return "\n" + ctx.texts["AD-759"].format(channels=named)


async def button(
    ctx: ModuleContext, profile_id: str, *, link_id: str, unlink_id: str, can_link: bool
) -> Button | None:
    """The Telegram row of the card: link a missing one, or unlink a code-linked one (R-K36, R-K37).

    The caller has checked that this actor may unlink ``profile_id``. ``can_link`` is False when the
    bot has no Telegram username to link to or the caller may not link ``profile_id``.
    """
    channels = await store.channels_of(ctx.conn, profile_id)
    if channels is None:
        return None
    telegram, whatsapp = channels
    if not telegram:
        return Button(id=link_id, title=ctx.texts[texts.LINK_TELEGRAM]) if can_link else None
    if whatsapp and await store.telegram_by_code(ctx.conn, profile_id):
        return Button(id=unlink_id, title=ctx.texts[texts.UNLINK_TELEGRAM])
    return None


async def link(ctx: ModuleContext, person: store.Person, bot_username: str) -> bool:
    """Send the admin a one-use Telegram link for the person; False when they cannot be given one."""
    channels = await store.channels_of(ctx.conn, person.profile_id)
    if channels is None or channels[0]:
        return False
    code = new_invite_code()
    stored = store.LinkCode(person.profile_id, ctx.person, "telegram")
    await store.create_link_code(
        ctx.conn, ctx.hash_code(telegram_link_text(code)), stored, ctx.now, ctx.now + INVITE_TTL
    )
    await history.record(ctx, "telegram_link_created", person.profile_id, {})
    await ctx.close_focus()
    url = f"https://t.me/{bot_username}?start=inv-{code}"
    await ctx.reply("AD-752", name=person.display_name, link=url)
    return True


async def unlink(ctx: ModuleContext, person: store.Person) -> bool:
    """Forget a code-linked Telegram of a person who keeps a WhatsApp (AD-754); False otherwise."""
    if await store.channels_of(ctx.conn, person.profile_id) != (True, True):
        return False
    if not await store.telegram_by_code(ctx.conn, person.profile_id):
        return False
    left = await store.unlink_telegram(ctx.conn, person.profile_id)
    if left is None:
        return False
    ctx.address_dropped(left)
    await history.record(ctx, "telegram_unlinked", person.profile_id, {})
    await ctx.close_focus()
    await ctx.reply("AD-754", name=person.display_name)
    return True
