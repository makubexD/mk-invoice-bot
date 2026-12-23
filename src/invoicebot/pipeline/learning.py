"""Keep each receipt photo and its reading, so a better reader can be tried on it (R-2.16)."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

from invoicebot.channels.media_limits import DIRECTORY_MODE, PNG_SIGNATURE
from invoicebot.logging import error_where

LEARNING_DIRECTORY = "learning"
_FILE_MODE = 0o600

_log = logging.getLogger(__name__)


def keep_photo(data_dir: Path, invoice_id: int, photo: Path) -> None:
    """Copy ``photo`` into the invoice's learning folder; a failure is only logged (R-2.16)."""
    try:
        with photo.open("rb") as source:
            suffix = "png" if source.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE else "jpg"
            source.seek(0)
            target = _case_dir(data_dir, invoice_id) / f"photo.{suffix}"
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, _FILE_MODE)
            with os.fdopen(fd, "wb") as copy:
                shutil.copyfileobj(source, copy)
    except OSError as err:
        _log.warning(
            "photo not kept",
            extra={"invoice_id": invoice_id, "error_type": type(err).__name__, "where": error_where(err)},
        )


def _case_dir(data_dir: Path, invoice_id: int) -> Path:
    """Return the invoice's learning folder, creating it and its parent as owner only."""
    root = data_dir / LEARNING_DIRECTORY
    case = root / str(invoice_id)
    case.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
    for directory in (root, case):
        directory.chmod(DIRECTORY_MODE)  # mkdir's mode is cut by the umask, and parents ignore it
    return case
