"""The port through which the admin turns a module on or off (R-A32).

A choice is stored by the caller and applies at the next start (E-D520). Only the app knows how
the modules are built and how the process restarts, so it implements this.
"""

from collections.abc import Mapping, Sequence
from typing import Protocol

from invoicebot.kernel.registry import ModuleProblem
from invoicebot.kernel.setting_store import StoredSetting


class ModuleControl(Protocol):
    """What the admin screens ask of the running app about its modules."""

    def would_be_off(self, stored: Sequence[StoredSetting]) -> Mapping[str, ModuleProblem]:
        """Why each module that ``stored`` enables would not start.

        Builds them as startup does but reaches nothing outside, so what only the server knows
        (a password, a sign-in) is not seen here.
        """
        ...

    def restart(self) -> None:
        """Restart the bot so the stored choices apply; call only after they are committed."""
        ...
