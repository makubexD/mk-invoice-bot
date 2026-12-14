"""The client of the unlock helper: starts ``python -m invoicebot.pdfunlock`` and maps its answer (E-D037)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from invoicebot.helper import run_helper
from invoicebot.kernel.pdf_unlock import PdfLocked, PdfUnreadable, UnlockedPdf
from invoicebot.pdfunlock import MAX_TEXT_CHARS
from invoicebot.secrets import SecretMissing, SecretStore

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 30
DEFAULT_MAX_BYTES = 20_000_000
DEFAULT_MAX_PAGES = 50
#: Room in the helper's answer around the base64 copy: the longest text, where a character outside the BMP
#: escapes to 12 bytes of JSON, plus the keys and the line breaks between pages.
TEXT_ALLOWANCE_BYTES = 12 * MAX_TEXT_CHARS + 4096
#: The helper's answer carries base64, which is 4 characters for every 3 bytes.
BASE64_RATIO = (4, 3)
SECRET_ADAPTER = "bank"  # noqa: S105  # nosec B105  # an adapter name, not a secret
HELPER_MODULE = "invoicebot.pdfunlock"


@dataclass(frozen=True)
class HelperUnlocker:
    """A ``PdfUnlocker`` that runs the helper process; ``read_password`` gives a name its password, or None.

    ``helper_prefix`` is the sandbox wrapper put before the helper's argv (D147). ``slot`` is held while the
    helper runs; the app passes its heavy slot, which is not reentrant. ``timeout_s`` times only the run.
    """

    read_password: Callable[[str], str | None] = field(repr=False)
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_bytes: int = DEFAULT_MAX_BYTES
    max_pages: int = DEFAULT_MAX_PAGES
    helper_prefix: tuple[str, ...] = ()
    slot: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1), repr=False)

    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        """Open ``data`` with no password, then with each named one (E-D037).

        Raises:
            PdfLocked: no password opens it.
            PdfUnreadable: it is not a readable PDF, or the helper called it unreadable.
            TimeoutError: the helper outlived ``timeout_s``.
            RuntimeError: the helper crashed or printed something unexpected.
        """
        if len(data) > self.max_bytes:
            raise PdfUnreadable("the PDF is larger than the limit")
        helper = [sys.executable, "-P", "-m", HELPER_MODULE, str(self.max_bytes), str(self.max_pages)]
        argv = [*self.helper_prefix, *helper]
        named = (self.read_password(name) for name in dict.fromkeys(password_names))
        passwords = [password for password in named if password is not None]
        request = json.dumps({"pdf": base64.b64encode(data).decode("ascii"), "passwords": passwords})
        numerator, denominator = BASE64_RATIO
        max_output = self.max_bytes * numerator // denominator + TEXT_ALLOWANCE_BYTES
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        async with self.slot:
            stdout = await run_helper(argv, request.encode("ascii"), env, self.timeout_s, max_output)
        return _read_answer(stdout, data)


class _Answer(BaseModel):
    """The helper's answer line; strict, since the process behind it read an untrusted PDF (R-9.1)."""

    model_config = ConfigDict(frozen=True, strict=True)

    state: Literal["plain", "unlocked", "locked", "unreadable"]
    text: str | None = None
    pdf: str | None = None


def _read_answer(stdout: bytes, original: bytes) -> UnlockedPdf:
    # ``from None``: a validation message echoes the answer, which holds the statement's text.
    try:
        answer = _Answer.model_validate_json(stdout)
        copy = None if answer.pdf is None else base64.b64decode(answer.pdf, validate=True)
    except ValueError:
        raise RuntimeError("unlock helper printed an unreadable answer") from None
    if answer.state == "locked":
        raise PdfLocked
    if answer.state == "unreadable":
        raise PdfUnreadable
    was_locked = answer.state == "unlocked"
    if answer.text is None or (was_locked and copy is None):
        raise RuntimeError("unlock helper left a part of its answer out")
    return UnlockedPdf(text=answer.text, data=original if copy is None else copy, was_locked=was_locked)


def build_unlocker(
    store: SecretStore,
    bank_section: Mapping[str, Any],
    *,
    helper_prefix: tuple[str, ...],
    slot: asyncio.Semaphore,
) -> HelperUnlocker:
    """Return an unlocker that may read the password of any account of ``bank_section``.

    Which of them it reads is chosen at each ``unlock``, so an account switched on later is covered
    (E-D302). A secret the store lacks is skipped and logged by name, never by value.
    """
    declared = {
        account["password_secret"]
        for account in bank_section.get("accounts", ())
        if account.get("password_secret")
    }
    secrets = store.scoped(SECRET_ADAPTER, declared)

    def read(name: str) -> str | None:
        try:
            return secrets.get(name)
        except SecretMissing:
            logger.error("bank password secret missing", extra={"secret": name})
            return None

    return HelperUnlocker(read_password=read, helper_prefix=helper_prefix, slot=slot)
