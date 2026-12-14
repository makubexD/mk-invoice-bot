"""The chat sign-in's messages, in the admin's editable words (R-K42)."""

from typing import Any, cast

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, ChannelName
from invoicebot.kernel.context import KernelServices, fit, fit_buttons
from invoicebot.kernel.module_control import CONNECT_LABEL, connect_button
from invoicebot.ops.google_signin import Say
from invoicebot.pipeline.outgoing import Addressee, queue_message


def sign_in_say(services: KernelServices) -> Say:
    """Queue a text of ``services``' catalogs, as it is worded when the message is queued (R-A3)."""

    async def say(
        conn: AsyncConnection[Any],
        channel: str,
        recipient: str,
        text_id: str,
        connect: str | None,
        **values: object,
    ) -> None:
        texts = services.registry.texts
        buttons: tuple[Button, ...] = ()
        if connect is not None:
            buttons = fit_buttons((connect_button(connect, texts[CONNECT_LABEL].format(google=connect)),))
        body = fit(texts[text_id].format(**values), buttons)
        to = Addressee(cast(ChannelName, channel), recipient)
        await queue_message(conn, to, body, rule_id=text_id, buttons=buttons)

    return say
