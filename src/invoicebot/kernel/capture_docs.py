"""What each flow downloads: the owner's choice over ``required_docs`` of ``config.yaml`` (Q48).

A choice is one row of ``k_settings`` per flow, ``capture/docs/<flow>``, holding a code of
:data:`invoicebot.config.models.DOCS_CHOICES`. Capture reads it through :func:`effective_flow`,
which app wiring hands to the pipeline, so ``pipeline/`` and ``rules/`` import nothing from here.
"""

from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.config.models import (
    DOCS_CHOICES,
    Config,
    Flow,
    GoogleDriveSink,
    MailerSink,
    OneDriveFolderSink,
    docs_choice_of,
)
from invoicebot.kernel.setting_store import stored_value

_PREFIX = "capture/docs/"
#: The document kinds a choice is about.
DOCS_KINDS = ("pdf", "xml")


def docs_key(flow_name: str) -> str:
    """The ``k_settings`` key of ``flow_name``'s choice."""
    return f"{_PREFIX}{flow_name}"


def is_docs_key(key: str) -> bool:
    """Whether ``key`` is a flow's download choice, not a module's own setting."""
    return key.startswith(_PREFIX)


async def stored_choice(conn: AsyncConnection[Any], flow_name: str) -> str | None:
    """The code the owner saved for ``flow_name``, None when none is saved or the code is unknown."""
    value = await stored_value(conn, docs_key(flow_name))
    return value if isinstance(value, str) and value in DOCS_CHOICES else None


async def effective_flow(conn: AsyncConnection[Any], flow_name: str, flow: Flow) -> Flow:
    """Return ``flow`` with the saved choice as its ``required_docs``; the file's own without one."""
    code = await stored_choice(conn, flow_name)
    return flow if code is None else flow.model_copy(update={"required_docs": list(DOCS_CHOICES[code])})


@dataclass(frozen=True, slots=True)
class CaptureFlow:
    """One flow of Ajustes, Captura: its label, what ``config.yaml`` requires, what its sinks expect."""

    name: str
    label: str
    file_docs: tuple[str, ...]
    sink_expects: frozenset[str]


def _sink_expects(flow: Flow) -> frozenset[str]:
    """The pdf/xml kinds the flow's sinks expect: a OneDrive folder, a mail's attachments, a Drive upload."""
    expected: set[str] = set()
    for sink in flow.sinks:
        if isinstance(sink, OneDriveFolderSink):
            expected |= {"pdf", "xml"}
        elif isinstance(sink, MailerSink):
            expected |= set(sink.attach)
        elif isinstance(sink, GoogleDriveSink):
            expected |= set(sink.upload)
    return frozenset(expected & set(DOCS_KINDS))


def capture_flows(cfg: Config) -> tuple[CaptureFlow, ...]:
    """The flows that fetch documents; one that fetches nothing has no choice to make (Q48)."""
    return tuple(
        CaptureFlow(name, flow.label, tuple(flow.required_docs), _sink_expects(flow))
        for name, flow in cfg.flows.items()
        if flow.fetchers
    )


#: The codes of a choice, in the order Ajustes offers them.
CHOICES = tuple(DOCS_CHOICES)


def choice_of(flow: CaptureFlow) -> str | None:
    """The code the file's own ``required_docs`` of ``flow`` reads as, None when it reads as none."""
    return docs_choice_of(list(flow.file_docs))


def dropped_by(flow: CaptureFlow, code: str) -> frozenset[str]:
    """The kinds a sink of ``flow`` expects that ``code`` would not download."""
    return flow.sink_expects - set(DOCS_CHOICES[code])
