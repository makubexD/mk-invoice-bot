"""A scripted ``Issuer`` for tests and for the build before a real one exists (E-D610).

It registers documents in memory, plays scripted outcomes per call and records
what it was given. It is never wired with ``env: production``.
"""

from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from invoicebot.sunat.issue_port import (
    Answer,
    Document,
    Guide,
    Invoice,
    IssueNotSent,
    IssueUnclear,
    Prepared,
)

_ALL_KINDS = frozenset({"guide", "invoice", "credit_note"})


@dataclass(frozen=True)
class Scripted:
    """One scripted outcome of a ``send`` call.

    ``registers``: SUNAT keeps the document even though the call raised (an
    unclear outcome that did register).
    """

    outcome: Answer | IssueNotSent | IssueUnclear
    registers: bool = False


def accepted_answer(matches: bool | None = True) -> Answer:
    """The answer for a document SUNAT accepted."""
    return Answer(state="accepted", code="0", message="aceptado", matches=matches)


def _kind_of(document: Document) -> str:
    if isinstance(document, Guide):
        return "guide"
    if isinstance(document, Invoice):
        return "invoice"
    return "credit_note"


class FakeIssuer:
    """An in-memory ``Issuer``.

    Without a script, ``send`` accepts. ``sent`` and ``asked`` record each call.
    """

    def __init__(
        self,
        environment: str = "test",
        *,
        kinds: frozenset[str] = _ALL_KINDS,
        send_script: Iterable[Scripted] = (),
        status_script: Iterable[Answer | IssueNotSent] = (),
    ) -> None:
        """Set the environment, the kinds offered and the scripted outcomes."""
        self.environment = environment
        self._kinds = kinds
        self._send_script = deque(send_script)
        self._status_script = deque(status_script)
        self.registered: dict[str, Prepared] = {}
        self.sent: list[Prepared] = []
        self.asked: list[tuple[Prepared, str]] = []

    def kinds(self) -> frozenset[str]:
        """The kinds this fake can issue."""
        return self._kinds

    def prepare(self, document: Document) -> Prepared:
        """Build a deterministic stand-in for the signed XML."""
        kind = _kind_of(document)
        doc = f"{document.series}-{document.number}"
        xml = f"<fake kind={kind!r} doc={doc!r} env={self.environment!r}>{document!r}</fake>".encode()
        return Prepared(
            doc=doc,
            kind=kind,
            environment=self.environment,
            xml=xml,
            sha256=hashlib.sha256(xml).hexdigest(),
        )

    def send(self, prepared: Prepared) -> Answer:
        """Play the next scripted outcome, else register and accept."""
        self._check_environment(prepared)
        self.sent.append(prepared)
        scripted = self._send_script.popleft() if self._send_script else None
        if scripted is None:
            return self._register(prepared)
        if scripted.registers:
            self._register(prepared)
        if isinstance(scripted.outcome, Answer):
            if scripted.outcome.state == "accepted":
                self._register(prepared)
            return scripted.outcome
        raise scripted.outcome

    def status(self, prepared: Prepared, ticket: str) -> Answer:
        """Play the next scripted answer, else say what is registered."""
        self._check_environment(prepared)
        self.asked.append((prepared, ticket))
        if self._status_script:
            scripted = self._status_script.popleft()
            if isinstance(scripted, IssueNotSent):
                raise scripted
            return scripted
        registered = self.registered.get(prepared.doc)
        if registered is None:
            return Answer(state="absent")
        return accepted_answer(matches=registered.sha256 == prepared.sha256)

    def _register(self, prepared: Prepared) -> Answer:
        self.registered.setdefault(prepared.doc, prepared)
        return accepted_answer(matches=self.registered[prepared.doc].sha256 == prepared.sha256)

    def _check_environment(self, prepared: Prepared) -> None:
        if prepared.environment != self.environment:
            raise IssueNotSent("data")
