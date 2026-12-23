"""Screenshots a run keeps, so a person can see the page at the moment something went wrong.

aria-runner gives every run a folder in ``ARIA_SCREENSHOT_DIR``, uploads what lands there and
shows each image in the run's log panel next to the notice that names it. Outside a run (no
folder) nothing is saved. A screenshot never raises: it must not change how a sync ends.

Screens can show what the vendor's page shows (hotel data, the signed-in user's name). They
stay in the deployment's private bucket, like the run's log.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from singer_playwright import progress

if TYPE_CHECKING:
    from playwright.sync_api import Page

DIR_ENV = "ARIA_SCREENSHOT_DIR"
QUALITY = 60


def _slug(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:60] or "screen"


def _stem(label: str) -> str:
    return f"{datetime.now(UTC):%H%M%S%f}"[:9] + f"-{_slug(label)}"


def screenshot(
    page: Page | None, label: str, logger: logging.Logger, *, stream: str | None = None, stem: str | None = None
) -> str | None:
    """Save the visible page as JPEG and report a notice naming it. Returns the file name.
    ``stem``: the file name without extension, to pair the image with other evidence."""
    folder = os.environ.get(DIR_ENV)
    if not folder or page is None:
        return None
    try:
        if page.is_closed():
            return None
        name = f"{stem or _stem(label)}.jpg"
        final = Path(folder) / name
        partial = final.with_name(final.name + ".part")
        page.screenshot(path=str(partial), type="jpeg", quality=QUALITY, timeout=10_000)
        # The runner uploads only complete .jpg files, so rename into place once written.
        os.replace(partial, final)
    except Exception:  # noqa: BLE001
        logger.debug("could not take screenshot %r", label, exc_info=True)
        return None
    progress.report(logger, "notice", message=f"Screenshot: {label} ({page.url[:200]})", code="screenshot", screenshot=name, stream=stream)
    return name


def save_html(html: str, label: str, logger: logging.Logger) -> str | None:
    """Save a page's HTML as evidence; pass the returned name's stem to ``screenshot(stem=)`` to
    pair them. Returns the file name. Outside a run, or on any error, nothing is saved and None
    is returned; never raises."""
    folder = os.environ.get(DIR_ENV)
    if not folder:
        return None
    try:
        final = Path(folder) / f"{_stem(label)}.html"
        partial = final.with_name(final.name + ".part")
        partial.write_text(html, encoding="utf-8", errors="replace")
        # Like screenshots: the runner uploads only complete files, so rename into place once written.
        os.replace(partial, final)
    except Exception:  # noqa: BLE001
        logger.debug("could not save the HTML of %r", label, exc_info=True)
        return None
    return final.name
