"""The client of the unlock helper: starts ``python -m invoicebot.pdfunlock`` and maps its answer (E-D037)."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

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
    """A ``PdfUnlocker`` that runs the helper process; ``passwords`` stay out of ``repr``.

    ``helper_prefix`` is the sandbox wrapper put before the helper's argv (D147). ``slot`` is held while the
    helper runs; the app passes its heavy slot, which is not reentrant. ``timeout_s`` times only the run.
    """

    passwords: tuple[str, ...] = field(repr=False)
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_bytes: int = DEFAULT_MAX_BYTES
    max_pages: int = DEFAULT_MAX_PAGES
    helper_prefix: tuple[str, ...] = ()
    slot: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(1), repr=False)

    async def unlock(self, data: bytes) -> UnlockedPdf:
        """Open ``data`` with no password, then with each one (E-D037).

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
        request = json.dumps(
            {"pdf": base64.b64encode(data).decode("ascii"), "passwords": list(self.passwords)}
        )
        numerator, denominator = BASE64_RATIO
        max_output = self.max_bytes * numerator // denominator + TEXT_ALLOWANCE_BYTES
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
        async with self.slot:
            stdout = await run_helper(argv, request.encode("ascii"), env, self.timeout_s, max_output)
        return _read_answer(stdout, data)


def _read_answer(stdout: bytes, original: bytes) -> UnlockedPdf:
    try:
        answer: Any = json.loads(stdout)
        state = answer["state"]
        if state == "plain":
            data = base64.b64decode(answer["pdf"]) if "pdf" in answer else original
            return UnlockedPdf(text=answer["text"], data=data, was_locked=False)
        if state == "unlocked":
            return UnlockedPdf(text=answer["text"], data=base64.b64decode(answer["pdf"]), was_locked=True)
    except (ValueError, KeyError, TypeError) as err:
        raise RuntimeError("unlock helper printed an unreadable answer") from err
    if state == "locked":
        raise PdfLocked
    if state == "unreadable":
        raise PdfUnreadable
    raise RuntimeError("unlock helper printed an unknown state")


def build_unlocker(
    store: SecretStore,
    bank_section: Mapping[str, Any],
    *,
    helper_prefix: tuple[str, ...],
    slot: asyncio.Semaphore,
) -> HelperUnlocker:
    """Collect the password of every active account from the secret store.

    A secret the store lacks is skipped and logged by name, never by value.
    """
    names = list(
        dict.fromkeys(
            account["password_secret"]
            for account in bank_section.get("accounts", ())
            if account.get("active", True) and account.get("password_secret")
        )
    )
    secrets = store.scoped(SECRET_ADAPTER, set(names))
    passwords: list[str] = []
    for name in names:
        try:
            passwords.append(secrets.get(name))
        except SecretMissing:
            logger.error("bank password secret missing", extra={"secret": name})
    return HelperUnlocker(passwords=tuple(passwords), helper_prefix=helper_prefix, slot=slot)
