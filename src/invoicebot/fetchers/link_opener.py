"""The bot's side of the link helper (D254, R-9.2).

``BrowserLinkOpener`` opens a receipt's link once in the link helper, in its own process and
temporary folder like the portal fetcher's helper. The helper ran an untrusted page, so its
report is checked again here: only ``https`` links on the site of the opened link are kept.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import FetchReason, FetchResult
from invoicebot.fetchers.browser.link_protocol import LinkOutcome, LinkReport, LinkRequest, is_link_text
from invoicebot.fetchers.portal import PAGE_TIMEOUT_MS, BrowserJob, run_browser_job
from invoicebot.fetchers.qr_url import https_host
from invoicebot.net.site import is_approved_host

#: The link helper module; ``-P`` keeps the working directory off its import path.
DEFAULT_LINK_COMMAND = (sys.executable, "-P", "-m", "invoicebot.fetchers.browser.link")
#: The name a failed link job logs under.
LINK_NAME = "qr_link"
#: How long the helper waits for the page's links to stop changing.
LINK_SETTLE_MS = 10_000
#: One open: Chromium's start, the page (15 s) and the wait (10 s).
LINK_HELPER_TIMEOUT_S = 40.0


class LinkOpener(Protocol):
    """Opens a link and reports the links its page shows (D254)."""

    async def open(self, url: str, out_dir: Path) -> LinkReport:
        """Open ``url`` once; ``out_dir`` is the fetch's folder, the one the helper's sandbox may reach.

        Every link returned is ``https`` on the default port with no user info, on the site
        of ``url``. An expected failure comes back as an outcome, never as an exception.
        """
        ...


class BrowserLinkOpener:
    """Opens a link in the link helper and checks its report again (D254, R-9.2)."""

    def __init__(
        self,
        max_bytes: MediaMaxBytes,
        *,
        helper_command: Sequence[str] = DEFAULT_LINK_COMMAND,
        timeout_s: float = LINK_HELPER_TIMEOUT_S,
    ) -> None:
        self._max_bytes = max_bytes
        self._helper_command = helper_command
        self._timeout_s = timeout_s

    async def open(self, url: str, out_dir: Path) -> LinkReport:
        """Open ``url`` in the helper; a helper that timed out is ``BUSY``, one that failed ``TECHNICAL``."""
        request = LinkRequest(
            url=url,
            max_bytes=self._max_bytes,
            page_timeout_ms=PAGE_TIMEOUT_MS,
            settle_ms=LINK_SETTLE_MS,
        )
        job = BrowserJob(
            command=self._helper_command,
            payload=request.model_dump_json().encode(),
            timeout_s=self._timeout_s,
            name=LINK_NAME,
            out_dir=out_dir,
            model=LinkReport,
        )
        output = await run_browser_job(job)
        if isinstance(output, FetchResult):
            busy = output.reason is FetchReason.TIMEOUT
            return LinkReport(outcome=LinkOutcome.BUSY if busy else LinkOutcome.TECHNICAL)
        return _checked(output, url)


def _checked(report: LinkReport, url: str) -> LinkReport:
    """Return ``report`` with only the links the bot accepts, each once.

    Only a ``LINKS`` report carries links, and one left with none is ``NOTHING``.
    """
    if report.outcome is not LinkOutcome.LINKS:
        return report.model_copy(update={"links": ()})
    site = https_host(url) or ""
    links = tuple(dict.fromkeys(link for link in report.links if _is_kept(link, site)))
    if not links:
        return LinkReport(outcome=LinkOutcome.NOTHING)
    return report.model_copy(update={"links": links})


def _is_kept(link: str, site: str) -> bool:
    """Whether ``link`` is a plain https link on ``site``'s site, in short visible ASCII."""
    host = https_host(link)
    return host is not None and is_approved_host(host, site) and is_link_text(link)
