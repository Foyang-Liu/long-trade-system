"""Tells a service outside this machine that everything is still running. If the signs stop, that service warns you.

The signs are empty requests: no stock or portfolio data leaves this machine.
"""
import logging

import httpx

TIMEOUT_SECONDS = 10
log = logging.getLogger(__name__)


def ping(url: str | None, failed: bool = False, client: httpx.Client | None = None) -> bool:
    """One sign of life. `failed` reports a problem at once: Healthchecks.io uses /fail at the end of the address for that."""
    if url is None:
        return False
    try:
        with client or httpx.Client(timeout=TIMEOUT_SECONDS) as http:
            http.get(url.rstrip("/") + "/fail" if failed else url).raise_for_status()
    except httpx.HTTPError as error:  # The full message contains the private address.
        log.warning("The outside watcher could not be reached (%s)", type(error).__name__)
        return False
    return True
