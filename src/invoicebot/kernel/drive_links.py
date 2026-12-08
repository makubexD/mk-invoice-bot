"""The file id inside a pasted Drive address (admin spec R-A20, E-D205).

Only the id is kept; the address itself is never fetched.
"""

import re
from urllib.parse import urlsplit

from invoicebot.config.models import GOOGLE_ID_PATTERN

#: A Drive address is far shorter; longer input is not read.
_MAX_CHARS = 500
_FOLDER_PATH = re.compile(r"/drive(?:/u/\d{1,2})?/folders/(?P<id>[^/]+)/?")
_SHEET_PATH = re.compile(r"/spreadsheets(?:/u/\d{1,2})?/d/(?P<id>[^/]+)(?:/.*)?")


def _file_id(text: str, host: str, path: re.Pattern[str]) -> str | None:
    link = text.strip()
    if len(link) > _MAX_CHARS:
        return None
    try:
        parts = urlsplit(link)
    except ValueError:
        return None
    # The whole authority must be the host, so userinfo and a port are refused.
    if parts.scheme != "https" or parts.netloc.lower() != host:
        return None
    found = path.fullmatch(parts.path)
    if found is None or GOOGLE_ID_PATTERN.fullmatch(found["id"]) is None:
        return None
    return found["id"]


def folder_id(text: str) -> str | None:
    """Return the id of the folder ``text`` addresses, or None when it is no Drive folder address."""
    return _file_id(text, "drive.google.com", _FOLDER_PATH)


def spreadsheet_id(text: str) -> str | None:
    """Return the id of the spreadsheet ``text`` addresses, or None when it addresses no spreadsheet."""
    return _file_id(text, "docs.google.com", _SHEET_PATH)


def folder_url(folder: str) -> str:
    """Return the address that opens the folder with this id."""
    return f"https://drive.google.com/drive/folders/{folder}"


def spreadsheet_url(spreadsheet: str) -> str:
    """Return the address that opens the spreadsheet with this id."""
    return f"https://docs.google.com/spreadsheets/d/{spreadsheet}"


def file_url(file: str) -> str:
    """Return the address that opens the Drive file with this id."""
    return f"https://drive.google.com/file/d/{file}/view"
