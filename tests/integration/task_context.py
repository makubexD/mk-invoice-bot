"""The context the kernel gives a module's daily or periodic task, for tests that run one."""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.config.loader import load_config
from invoicebot.kernel.context import KernelServices, address_taken_for, recipient_channel_for
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.texts import merge

CFG = load_config(Path(__file__).resolve().parents[2] / "config" / "example.yaml")
FOCUS_TIMEOUT = timedelta(minutes=30)


def task_context(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    module: Module,
    now: datetime,
    registry: Registry | None = None,
) -> KernelTaskContext:
    """Return the owner's task context for ``module`` at ``now``.

    With the running ``registry``, a task can act as another module (``as_module``), as it does on the server.
    """
    running = registry or Registry.build([module], frozenset())
    senders = DbSenders()
    services = KernelServices(
        senders,
        recipient_channel_for(CFG, senders),
        address_taken_for(CFG, senders),
        CFG.owner.timezone,
        MenuSlot(),
        code_key=CODE_KEY,
        **({} if registry is None else {"registry": registry}),
    )
    return KernelTaskContext(
        pool, module, services, merge(running.catalogs()), CFG.owner.profile, lambda: now, FOCUS_TIMEOUT
    )
