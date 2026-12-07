"""Who changed a text or a setting, and when, as its card says it (admin spec R-A11, R-A19)."""

from datetime import datetime
from zoneinfo import ZoneInfo

from invoicebot.kernel import store
from invoicebot.kernel.registry import ModuleContext


async def origin(ctx: ModuleContext, changed_by: str, changed_at: datetime) -> str:
    """ "cambiado el dd/mm por <name>" (AD-502)."""
    names = {person.profile_id: person.display_name for person in await store.list_people(ctx.conn)}
    day = changed_at.astimezone(ZoneInfo(ctx.timezone)).strftime("%d/%m")
    return ctx.texts["AD-502"].format(date=day, name=names.get(changed_by, changed_by))
