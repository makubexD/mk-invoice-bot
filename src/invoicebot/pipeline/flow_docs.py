"""The seam through which capture reads a flow's documents as the owner chose them (Q48).

App wiring passes a :data:`FlowResolver` that overlays the saved choice; without one, a flow is
what ``config.yaml`` says. ``pipeline/`` knows nothing of where the choice is kept.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import Flow

#: Given a connection, the flow's name and the flow of ``config.yaml``: the flow to use now.
type FlowResolver = Callable[[AsyncConnection[Any], str, Flow], Awaitable[Flow]]


async def as_configured(_conn: AsyncConnection[Any], _flow_name: str, flow: Flow) -> Flow:
    """The default resolver: the flow of ``config.yaml``, unchanged."""
    return flow
