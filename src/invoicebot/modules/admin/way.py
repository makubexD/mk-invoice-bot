"""Where an idle focus of the admin module was and how to pick it up (R-K47)."""

from invoicebot.kernel.way_back import by_step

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
    "partner_owner_new_name": "AD-900",
    "partner_owner_rename": "AD-901",
    "partner_owner_note": "AD-902",
    "partner_owner_rate": "AD-903",
}
DEFAULT = "AD-893"
WAY_BACK = by_step(PLACES, DEFAULT, "admin")
