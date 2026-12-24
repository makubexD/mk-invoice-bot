"""Integration tests for the bot's side of the link helper (D254, R-9.2)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.browser.link_protocol import LinkOutcome, LinkReport
from invoicebot.fetchers.link_opener import BrowserLinkOpener

URL = "https://portal.example.pe/factura?token=secret"
SAME_SITE_LINK = "https://files.example.pe/doc.pdf"
OTHER_SITE_LINK = "https://portal.example.com/doc.pdf"
HTTP_LINK = "http://portal.example.pe/doc.pdf"
USER_LINK = "https://user@portal.example.pe/doc.pdf"
PORT_LINK = "https://portal.example.pe:8443/doc.pdf"
SPACED_LINK = "https://portal.example.pe/doc one.pdf"
TIMEOUT_S = 5.0
SLEEP_TIMEOUT_S = 1.0
MEDIA_MAX_BYTES = MediaMaxBytes(image=10**7, pdf=10**7, xml=2 * 10**6, zip=2 * 10**7)

#: A fake link helper: it reads the request and prints the report line its mode names.
HELPER_SCRIPT = """\
import json
import os
import sys
import time
from pathlib import Path

MODE = sys.argv[1]
request = json.load(sys.stdin)

if MODE == "sleep":
    time.sleep(10)
elif MODE == "garbage":
    print("not json")
elif MODE == "record":
    Path(sys.argv[2]).write_text(json.dumps(request), encoding="utf-8")
    print(json.dumps({"outcome": "nothing"}))
elif MODE == "has_out_env":
    Path(sys.argv[2]).write_text(str("HELPER_OUT_DIR" in os.environ), encoding="utf-8")
    print(json.dumps({"outcome": "nothing"}))
else:
    print(json.dumps({"outcome": MODE, "links": sys.argv[2:]}))
"""


async def _open(tmp_path: Path, mode: str, *args: str, timeout_s: float = TIMEOUT_S) -> LinkReport:
    """Open ``URL`` with the fake helper in its ``mode``."""
    script = tmp_path / "helper.py"
    script.write_text(HELPER_SCRIPT, encoding="utf-8")
    opener = BrowserLinkOpener(
        MEDIA_MAX_BYTES, helper_command=(sys.executable, str(script), mode, *args), timeout_s=timeout_s
    )
    return await opener.open(URL)


def _recorded(path: Path) -> dict[str, Any]:
    """Return the request the fake helper wrote down, outside the async test's loop."""
    recorded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return recorded


async def test_open_keeps_only_plain_https_links_on_the_links_site(tmp_path: Path) -> None:
    """D254, R-9.2: of the helper's links, only a plain https one on the link's site is returned, once."""
    links = (SAME_SITE_LINK, OTHER_SITE_LINK, HTTP_LINK, USER_LINK, PORT_LINK, SPACED_LINK, SAME_SITE_LINK)
    report = await _open(tmp_path, "links", *links)
    assert report.outcome is LinkOutcome.LINKS
    assert report.links == (SAME_SITE_LINK,)


async def test_open_with_every_link_refused_is_nothing(tmp_path: Path) -> None:
    """D254, R-9.2: a links report whose links are all refused becomes nothing."""
    report = await _open(tmp_path, "links", OTHER_SITE_LINK, HTTP_LINK, USER_LINK, PORT_LINK)
    assert report.outcome is LinkOutcome.NOTHING
    assert report.links == ()


async def test_open_not_found_is_not_found_without_links(tmp_path: Path) -> None:
    """D254, R-9.2: a not_found report stays not_found and carries no link, even one the helper sent."""
    report = await _open(tmp_path, "not_found", SAME_SITE_LINK)
    assert report.outcome is LinkOutcome.NOT_FOUND
    assert report.links == ()


async def test_open_helper_outliving_its_timeout_is_busy(tmp_path: Path) -> None:
    """D254, R-9.2: a helper that outlives the timeout gives busy."""
    report = await _open(tmp_path, "sleep", timeout_s=SLEEP_TIMEOUT_S)
    assert report.outcome is LinkOutcome.BUSY
    assert report.links == ()


async def test_open_output_that_is_no_report_is_technical(tmp_path: Path) -> None:
    """D254, R-9.2: output that is not a report gives technical."""
    assert (await _open(tmp_path, "garbage")).outcome is LinkOutcome.TECHNICAL


async def test_open_starts_the_helper_without_a_fetch_folder(tmp_path: Path) -> None:
    """D254, R-9.2, D150: the helper's env has no HELPER_OUT_DIR, so its sandbox leaves no folder writable."""
    record = tmp_path / "has_helper_out_dir.txt"
    report = await _open(tmp_path, "has_out_env", str(record))
    assert report.outcome is LinkOutcome.NOTHING
    assert record.read_text(encoding="utf-8") == "False"


async def test_open_sends_the_url_and_both_waits(tmp_path: Path) -> None:
    """D254, R-9.2: the helper's request holds the URL, the page timeout and the settle wait."""
    record = tmp_path / "request.json"
    await _open(tmp_path, "record", str(record))
    request = _recorded(record)
    assert request["url"] == URL
    assert request["page_timeout_ms"] == 15_000
    assert request["settle_ms"] == 10_000
