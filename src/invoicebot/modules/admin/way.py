"""Where an idle focus of the admin module was and how to pick it up (R-K47, E-D880)."""

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button
from invoicebot.kernel import store
from invoicebot.kernel.registry import Focus, WayBack
from invoicebot.kernel.way_back import by_step, with_record
from invoicebot.modules.admin import person_email, remove
from invoicebot.modules.admin.handler import EMAIL_PREFIX
from invoicebot.modules.admin.limits import tag_of
from invoicebot.modules.partner import api as partner_api

#: The text id of the place for each step; any other step gets ``DEFAULT``.
PLACES: dict[str, str] = {
    "mod_ask": "AD-894",
    "mod_pick": "AD-894",
    "mod_value": "AD-894",
    "mod_confirm": "AD-894",
    "mod_account": "AD-894",
    "mod_account_ok": "AD-894",
    "mod_original": "AD-894",
    "mod_orig_switch": "AD-894",
    "set_view": "AD-895",
    "set_side": "AD-895",
    "set_add": "AD-895",
    "set_remove": "AD-895",
    "set_drop": "AD-895",
    "set_field": "AD-895",
    "set_code": "AD-895",
    "set_address": "AD-895",
    "set_anexo": "AD-895",
    "set_ask": "AD-895",
    "set_pick": "AD-895",
    "set_image": "AD-895",
    "set_restore": "AD-895",
    "msg_search": "AD-896",
    "msg_edit": "AD-896",
    "msg_confirm": "AD-896",
    "msg_restore": "AD-896",
    "msg_view": "AD-896",
    "sunat_confirm": "AD-897",
    "sunat_orig": "AD-897",
    "rm_confirm": "AD-898",
    "mail_ask": "AD-899",
}
DEFAULT = "AD-893"
#: The steps that keep a ``person`` and what they say: the place, and the press that asks again.
_PERSON_STEPS: dict[str, tuple[str, str]] = {
    remove.STEP: ("AD-900", remove.ASK_PREFIX),
    person_email.STEP: ("AD-901", EMAIL_PREFIX),
}
#: The steps of the owner's partner screens, which the admin hosts.
_PARTNER_STEPS = frozenset(partner_api.owner_table(partner_api.OWNER_PREFIX).steps)


_PARTNER_WORDS = partner_api.OwnerWords("AD-903", "AD-904", "AD-905", "AD-906")


async def _person_way(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the person the step is about and give the press that asks again; a person gone keeps the table."""
    place, prefix = _PERSON_STEPS[focus.step]
    people = await store.list_people(conn)
    person = next((p for p in people if p.profile_id == focus.state.get("person")), None)
    if person is None:
        return None
    title = texts["AD-902"].format(name=person.display_name)[:BUTTONS_LABEL_MAX_CHARS]
    return WayBack(
        texts[place].format(name=person.display_name),
        plain.back,
        (Button(id=f"{prefix}{tag_of(person.profile_id)}", title=title),),
    )


async def _record(
    conn: AsyncConnection[Any], focus: Focus, texts: Mapping[str, str], plain: WayBack
) -> WayBack | None:
    """Name the person, quotation or company the step is about and give the press that asks again."""
    if focus.step in _PERSON_STEPS:
        return await _person_way(conn, focus, texts, plain)
    if focus.step in _PARTNER_STEPS:
        return await partner_api.owner_way(conn, focus, texts, plain, _PARTNER_WORDS)
    return None


WAY_BACK = with_record(by_step(PLACES, DEFAULT, "admin"), _record)
