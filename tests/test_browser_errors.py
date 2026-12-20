"""BROWSER_ERRORS / BROWSER_TIMEOUTS catch both engines' errors (max stealth runs on patchright)."""

from __future__ import annotations

import patchright.sync_api as patchright
import playwright.sync_api as playwright
import pytest

import singer_playwright
from singer_playwright.errors import BROWSER_ERRORS, BROWSER_TIMEOUTS


def test_the_engines_error_classes_are_unrelated() -> None:
    # The reason the tuples exist: catching Playwright's Error misses patchright's.
    assert not issubclass(patchright.Error, playwright.Error)
    assert not issubclass(patchright.TimeoutError, playwright.TimeoutError)


@pytest.mark.parametrize("error", [playwright.Error, patchright.Error, playwright.TimeoutError, patchright.TimeoutError])
def test_browser_errors_catches_every_engine_error(error: type[Exception]) -> None:
    with pytest.raises(BROWSER_ERRORS):
        raise error("Locator.count: Frame was detached")


@pytest.mark.parametrize("error", [playwright.TimeoutError, patchright.TimeoutError])
def test_browser_timeouts_catches_both_engines_timeouts(error: type[Exception]) -> None:
    try:
        raise error("Timeout 30000ms exceeded.")
    except BROWSER_TIMEOUTS:
        pass


@pytest.mark.parametrize("error", [playwright.Error, patchright.Error])
def test_browser_timeouts_lets_other_browser_errors_through(error: type[Exception]) -> None:
    with pytest.raises(error):
        try:
            raise error("Target page, context or browser has been closed")
        except BROWSER_TIMEOUTS:
            pass


def test_tuples_are_exported_at_the_top_level() -> None:
    assert singer_playwright.BROWSER_ERRORS is BROWSER_ERRORS
    assert singer_playwright.BROWSER_TIMEOUTS is BROWSER_TIMEOUTS
