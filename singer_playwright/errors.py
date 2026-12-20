"""Framework-specific exceptions, and the browser's own errors from either engine."""

from __future__ import annotations

from patchright.sync_api import Error as _PatchrightError
from patchright.sync_api import TimeoutError as _PatchrightTimeout
from playwright.sync_api import Error as _PlaywrightError
from playwright.sync_api import TimeoutError as _PlaywrightTimeout

# A login set to max stealth drives patchright, whose Error and TimeoutError are separate classes
# from Playwright's (not subclasses). `except playwright.sync_api.Error` lets a patchright error
# through, so a guard that works in every test fails the real run. Catch these tuples instead.
# (Hotel Effectiveness, 2026-12-20: a sign-in frame detached mid-redirect, the guard missed
# patchright's "Frame was detached", and the run failed.)
BROWSER_ERRORS: tuple[type[Exception], ...] = (_PlaywrightError, _PatchrightError)
"""Any error the browser raises, from either engine (timeouts included)."""

BROWSER_TIMEOUTS: tuple[type[Exception], ...] = (_PlaywrightTimeout, _PatchrightTimeout)
"""A browser timeout (waiting for a selector, a navigation, a download), from either engine."""


class TransientError(Exception):
    """A failure that usually clears up on its own: a rate limit, a vendor outage.

    Raise it (or any exception with ``retryable = True``) once a tap's own retries have run
    out. The stream's error event then says ``"retryable": true``, and aria-runner queues
    the run again later instead of treating the failure as permanent.
    """

    retryable = True


class SessionInvalidError(Exception):
    """Raised when storage_state is missing or the session probe fails."""


class ReAuthRequiredError(SessionInvalidError):
    """Raised when the site redirected to login — manual re-auth is required."""

    def __init__(self, message: str | None = None) -> None:
        default = (
            "Session expired or missing. Run `python -m singer_playwright auth` "
            "to sign in manually, then retry."
        )
        super().__init__(message or default)


class ProxyError(Exception):
    """The login's proxy failed: it did not answer, or the browser left from the wrong IP.

    Never retried: a run that cannot leave from its login's own IP stops rather than use the
    cloud's. The message never carries the proxy's username or password.
    """

    retryable = False


class ProxyUnavailable(ProxyError):
    """The proxy did not answer, or ARIA_PROXY_URL is not a proxy address."""


class ProxyMismatch(ProxyError):
    """The browser exits from an IP other than the login's expected one."""
