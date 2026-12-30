"""The portal gap alert's [🔗 Enseñar el portal] button and its id (D276).

The id stays outside the admin module's ``ad_`` button namespace, or its handler would take the press.
A leaf module: the alert (``gaps``) builds the button and the press handler (``gap_teach``, which
imports ``teach`` and so ``gaps``) reads the id, so neither can hold it.
"""

from invoicebot.channels.base import Button
from invoicebot.rules.messages_es import BUTTON_TEACH_PORTAL

#: The button id of the alert: ``g:<ruc>`` (D276).
BUTTON_PREFIX = "g:"


def teach_button(ruc_emisor: int) -> Button:
    """Return the alert's teach button for ``ruc_emisor`` (D276)."""
    return Button(id=f"{BUTTON_PREFIX}{ruc_emisor}", title=BUTTON_TEACH_PORTAL)


def is_press(button_id: str) -> bool:
    """Return whether ``button_id`` is a gap alert's teach button."""
    return button_id.startswith(BUTTON_PREFIX)
