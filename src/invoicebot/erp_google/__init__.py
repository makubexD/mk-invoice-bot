"""The Google implementations of the kernel's storage ports (R-G2); only the composition root builds them."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.sinks.google_api import GoogleError, GoogleTransient

#: Every call's deadline: it can run inside a message, which holds a database connection.
TIMEOUT_S = 10.0


@asynccontextmanager
async def storage_errors() -> AsyncIterator[None]:
    """Turn a Google failure into the storage port's two errors (R-G9).

    Raises:
        StorageUnavailable: a rate limit, a server error, a timeout or a transport error.
        StorageRefused: a refusal no retry fixes; ``SignInNeeded`` when it is the account's.
    """
    try:
        yield
    except (GoogleTransient, httpx.TransportError, TimeoutError) as err:
        raise StorageUnavailable(type(err).__name__) from err
    except AuthRequired as err:
        raise SignInNeeded(type(err).__name__) from err
    except GoogleError as err:
        raise StorageRefused(type(err).__name__) from err
