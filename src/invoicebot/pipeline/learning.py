"""Keep each receipt photo and its reading, so a better reader can be tried on it (R-2.16)."""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from invoicebot.channels.media_limits import DIRECTORY_MODE, PNG_SIGNATURE
from invoicebot.extract.fields import HINTS
from invoicebot.logging import error_where

LEARNING_DIRECTORY = "learning"
_FILE_MODE = 0o600
_RECORD = "record.json"

_log = logging.getLogger(__name__)


def keep_photo(data_dir: Path, invoice_id: int, photo: Path) -> None:
    """Copy ``photo`` into the invoice's learning folder; a failure is only logged (R-2.16).

    An earlier photo and record there are removed first: ids repeat after a restore.
    """
    try:
        with photo.open("rb") as source:
            suffix = "png" if source.read(len(PNG_SIGNATURE)) == PNG_SIGNATURE else "jpg"
            source.seek(0)
            case = _case_dir(data_dir, invoice_id)
            for stale in ("photo.jpg", "photo.png", _RECORD):
                (case / stale).unlink(missing_ok=True)
            target = case / f"photo.{suffix}"
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, _FILE_MODE)
            with os.fdopen(fd, "wb") as copy:
                shutil.copyfileobj(source, copy)
    except OSError as err:
        _log.warning(
            "photo not kept",
            extra={"invoice_id": invoice_id, "error_type": type(err).__name__, "where": error_where(err)},
        )


def keep_reading(data_dir: Path, invoice_id: int, result: Mapping[str, Any]) -> None:
    """Write the helper's ``result`` as the case's ``record.json``, without the OCR hints (R-2.16).

    The first read is kept: an existing file is left as it is. A failure is only logged.
    """
    try:
        record = dict(result)
        reading = record.get("reading")
        if reading is not None:
            fields = {name: field for name, field in reading["fields"].items() if name not in HINTS}
            # ``url_strip`` is raw OCR text, which could hold a name.
            kept = {name: value for name, value in reading.items() if name != "url_strip"}
            record["reading"] = {**kept, "fields": fields}
        _write_once(_case_dir(data_dir, invoice_id) / _RECORD, json.dumps(record))
    except FileExistsError:
        return
    except (KeyError, AttributeError, TypeError) as err:
        _log.warning("reading not kept", extra={"invoice_id": invoice_id, "error_type": type(err).__name__})
    except OSError as err:
        _log.warning(
            "reading not kept",
            extra={"invoice_id": invoice_id, "error_type": type(err).__name__, "where": error_where(err)},
        )


def _write_once(target: Path, text: str) -> None:
    """Write ``target`` whole or not at all; raise ``FileExistsError`` when it exists."""
    part = target.with_name(f"{target.name}.part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, _FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.link(part, target)
    finally:
        part.unlink(missing_ok=True)


def _case_dir(data_dir: Path, invoice_id: int) -> Path:
    """Return the invoice's learning folder, creating it and its parent as owner only."""
    root = data_dir / LEARNING_DIRECTORY
    case = root / str(invoice_id)
    case.mkdir(mode=DIRECTORY_MODE, parents=True, exist_ok=True)
    for directory in (root, case):
        directory.chmod(DIRECTORY_MODE)  # mkdir's mode is cut by the umask, and parents ignore it
    return case
