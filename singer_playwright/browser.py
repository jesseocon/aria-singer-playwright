"""Chromium lifecycle: launch once per tap run, reuse context across streams."""

from __future__ import annotations

import contextlib
import ipaddress
import json
import logging
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from singer_playwright import blocks, network, progress, videos
from singer_playwright.errors import ProxyMismatch, ProxyUnavailable

if TYPE_CHECKING:
    from collections.abc import Iterator

    from playwright.sync_api import Playwright


def chromium_launch_args() -> list[str]:
    """Flags Chromium needs in Cloud Run. A virtual display still counts as headed."""
    args = ["--disable-dev-shm-usage"]
    if os.environ.get("CLOUD_RUN_JOB") or os.environ.get("K_SERVICE"):
        args.extend(["--no-sandbox", "--disable-gpu"])
    return args


# aria-runner sets ARIA_BROWSER from the run's login, so every run on one login drives the same
# browser. "max_stealth" swaps Playwright's Chromium for patchright driving Google Chrome: no
# automation leaks over the DevTools protocol, a real Chrome build, a visible window, the same
# locale and time zone on every run, and a small pause between actions.
BROWSER_ENV = "ARIA_BROWSER"
MAX_STEALTH = "max_stealth"
TIMEZONE_ENV = "ARIA_BROWSER_TIMEZONE"
DEFAULT_TIMEZONE = "America/Chicago"
SLOW_MO_MS = 120
# Playwright's own --disable-features list (patchright 1.64, chromiumSwitches.ts) minus
# ThirdPartyStoragePartitioning, which a normal Chrome keeps on. Chrome keeps the last
# --disable-features it is given, so this one replaces Playwright's.
STEALTH_DISABLED_FEATURES = (
    "AvoidUnnecessaryBeforeUnloadCheckSync,DestroyProfileOnBrowserClose,DialMediaRouteProvider,"
    "GlobalMediaControls,HttpsUpgrades,LensOverlay,MediaRouter,PaintHolding,"
    "BlockOriginHeaderModificationOnRedirect,AvoidCorsURLLoaderRestartOnRedirect,Translate,"
    "AutoDeElevate,OptimizationHints,NetworkTimeServiceQuerying,AimEnabled"
)


# aria-runner sets these from the run's login when it has its own proxy: every browser leaves
# through it, and a run whose proxy is down or exits from another IP fails rather than use the
# cloud's IP. ARIA_PROXY_URL is http://user:pass@host:port; its username and password are never
# logged.
PROXY_ENV = "ARIA_PROXY_URL"
PROXY_EXPECTED_IP_ENV = "ARIA_PROXY_EXPECTED_IP"
# Asked in order, through the browser, for the IP the browser exits from.
IP_CHECK_URLS = ("https://api.ipify.org?format=json", "https://ifconfig.me/ip")
IP_CHECK_TIMEOUT_MS = 20_000


def max_stealth() -> bool:
    return os.environ.get(BROWSER_ENV, "").strip().lower() == MAX_STEALTH


def chrome_home() -> str:
    """A writable HOME for Google Chrome, which will not start without one (its crash handler
    needs a folder there); Playwright's Chromium does not care."""
    home = os.environ.get("HOME", "")
    if home and os.access(home, os.W_OK):
        return home
    return tempfile.gettempdir()


def start_playwright(*, stealth: bool = False) -> Playwright:
    """Start the driver for this run's browser. playwright-stealth applies only to standard runs:
    its init scripts are themselves a tell, and patchright needs none of them."""
    if max_stealth():
        from patchright.sync_api import sync_playwright as patchright_playwright

        return patchright_playwright().start()
    playwright = sync_playwright().start()
    if stealth:
        apply_stealth(playwright)
    return playwright


def proxy_settings() -> dict[str, str] | None:
    """Playwright's proxy option from ARIA_PROXY_URL, or None when the login has no proxy."""
    raw = os.environ.get(PROXY_ENV, "").strip()
    if not raw:
        return None
    parts = urlsplit(raw if "://" in raw else f"http://{raw}")
    try:
        port = parts.port
    except ValueError:
        port = None
    if not parts.hostname or port is None:
        # Never echo the value: it holds the proxy's password.
        msg = f"{PROXY_ENV} is not a proxy address (http://user:pass@host:port); the run stops rather than use the cloud's IP"
        raise ProxyUnavailable(msg)
    settings = {"server": f"{parts.scheme}://{parts.hostname}:{port}"}
    if parts.username:
        settings["username"] = unquote(parts.username)
    if parts.password:
        settings["password"] = unquote(parts.password)
    return settings


def launch_chromium(
    playwright: Playwright,
    *,
    headless: bool,
    width: int = 1600,
    height: int = 1000,
    logger: logging.Logger | None = None,
) -> Browser:
    """Every browser a tap opens goes through here, so a login's settings reach all of them.

    With a proxy (ARIA_PROXY_URL) the browser is checked before it is handed back: it must answer
    through the proxy, from ARIA_PROXY_EXPECTED_IP when that is set, or ProxyError is raised.
    """
    proxy = proxy_settings()
    extra: dict[str, object] = {"proxy": proxy} if proxy else {}
    if max_stealth():
        # Language and time zone come from Chrome's own process, not CDP overrides, so web workers
        # agree with the page.
        timezone = os.environ.get(TIMEZONE_ENV, "").strip() or DEFAULT_TIMEZONE
        browser = playwright.chromium.launch(
            channel="chrome",
            headless=False,
            args=[
                *chromium_launch_args(),
                f"--window-size={width},{height}",
                "--lang=en-US",
                f"--disable-features={STEALTH_DISABLED_FEATURES}",
            ],
            env={**os.environ, "TZ": timezone, "LANG": "en_US.UTF-8", "HOME": chrome_home()},
            slow_mo=SLOW_MO_MS,
            **extra,
        )
    else:
        browser = playwright.chromium.launch(headless=headless, args=chromium_launch_args(), **extra)
    if proxy:
        try:
            verify_proxy(browser, logger or logging.getLogger("singer_playwright"))
        except BaseException:
            with contextlib.suppress(Exception):
                browser.close()
            raise
    return browser


def verify_proxy(browser: Browser, logger: logging.Logger) -> str:
    """The IP this browser exits from, asked by a page in a throwaway context, so through the
    browser's own network stack and the proxy.

    Raises ProxyUnavailable when no check answers and ProxyMismatch when ARIA_PROXY_EXPECTED_IP is
    set and differs.
    """
    expected = os.environ.get(PROXY_EXPECTED_IP_ENV, "").strip()
    context = browser.new_context()
    try:
        ip = exit_ip(context.new_page(), logger)
    finally:
        context.close()
    if ip is None:
        msg = "The login's proxy did not answer; the run stops rather than use the cloud's IP"
        raise ProxyUnavailable(msg)
    if expected and ip != expected:
        msg = f"The browser exits from {ip}, not the login's proxy IP {expected}; the run stops rather than use another IP"
        raise ProxyMismatch(msg)
    progress.report(logger, "notice", message=f"Browser exits from {ip} through the login's proxy", code="proxy")
    return ip


def exit_ip(page: Page, logger: logging.Logger) -> str | None:
    """The first IP an IP_CHECK_URLS service reports to this page, or None."""
    for url in IP_CHECK_URLS:
        try:
            response = page.goto(url, timeout=IP_CHECK_TIMEOUT_MS, wait_until="domcontentloaded")
            if response is None or not response.ok:
                logger.info("Exit IP check %s answered %s", url, response.status if response else "nothing")
                continue
            body = response.text().strip()
        except Exception as exc:  # noqa: BLE001 - try the next service
            # The type only: a proxy error's text is not ours to vouch for.
            logger.info("Exit IP check %s failed (%s)", url, type(exc).__name__)
            continue
        if body.startswith("{"):
            try:
                body = str(json.loads(body).get("ip", ""))
            except (ValueError, AttributeError):
                body = ""
        try:
            return str(ipaddress.ip_address(body))
        except ValueError:
            logger.info("Exit IP check %s answered something other than an IP", url)
    return None


def context_options(*, width: int = 1600, height: int = 1000) -> dict[str, object]:
    """new_context options for this run's browser (add storage_state and video on top)."""
    if max_stealth():
        # The page takes the real window's size, so screen, window and viewport agree. The time
        # zone is Chrome's own (TZ at launch).
        return {"no_viewport": True}
    options: dict[str, object] = {"viewport": {"width": width, "height": height}}
    # A login with its own time zone (to match its proxy's city) gets it under Playwright too.
    timezone = os.environ.get(TIMEZONE_ENV, "").strip()
    if timezone:
        options["timezone_id"] = timezone
    return options


@dataclass
class BrowserConfig:
    """Runtime browser settings."""

    storage_state_path: str | None = None
    headless: bool = True
    viewport_width: int = 1600
    viewport_height: int = 1000
    # Mask the signs of an automated browser (playwright-stealth): navigator.webdriver, headless user agent,
    # plugins, WebGL vendor and the like. Off by default; a tap turns it on per connection. Ignored when
    # the run's login is set to max stealth (ARIA_BROWSER), which drives patchright instead.
    stealth: bool = False
    # Names this browser in the run's network profile (several browsers can serve one run).
    label: str = "browser"
    # The user agent every page and request of this browser sends, for a tap that identifies
    # itself (a site crawler with its own name). None: the engine's own. Ignored under max
    # stealth, which keeps real Chrome's.
    user_agent: str | None = None
    # What a bot-challenge page is (singer_playwright.blocks). "blocked" (default, for login
    # scrapers): a refused run, the login cools down. "quarantine" (for crawlers): a page result,
    # reported as a "quarantined" event; ask BrowserRuntime.challenged(page) per page. Rate
    # limits (429) are "blocked" either way.
    challenges: str = blocks.BLOCKED


def stealth_platform() -> str:
    """navigator.platform for this host, so it agrees with the user agent (stealth's default is Win32)."""
    if sys.platform == "darwin":
        return "MacIntel"
    if sys.platform.startswith("win"):
        return "Win32"
    return "Linux x86_64"


def apply_stealth(playwright: Playwright) -> None:
    """Hook every browser this Playwright launches: init scripts and request headers both."""
    from playwright_stealth import Stealth

    Stealth(navigator_platform_override=stealth_platform()).hook_playwright_context(playwright)


class BrowserRuntime:
    """Owns Playwright browser + context for the duration of a tap run."""

    def __init__(self, config: BrowserConfig, logger: logging.Logger | None = None) -> None:
        self._config = config
        self._logger = logger or logging.getLogger("singer_playwright")
        # Set when the run asked for a video (aria-runner's ARIA_RECORD_VIDEO).
        self._video_dir: Path | None = None
        self._network: network.NetworkProfile | None = None
        self._blocks: blocks.BlockWatch | None = None
        self._playwright: Playwright | None = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None

    @property
    def context(self) -> BrowserContext:
        if self._context is None:
            msg = "BrowserRuntime.start() must be called before accessing context"
            raise RuntimeError(msg)
        return self._context

    @property
    def page(self) -> Page:
        if self._page is None:
            msg = "BrowserRuntime.start() must be called before accessing page"
            raise RuntimeError(msg)
        return self._page

    @property
    def blocks(self) -> blocks.BlockWatch:
        """The refusal watcher on this browser's context (singer_playwright.blocks)."""
        if self._blocks is None:
            msg = "BrowserRuntime.start() must be called before accessing blocks"
            raise RuntimeError(msg)
        return self._blocks

    def challenged(self, page: Page | None = None) -> dict[str, object] | None:
        """The bot challenge ``page`` (default: this runtime's page) shows now, or None: url,
        frame_url, main_frame, host, reason, status, vendor, marker, screenshot, html. Call it
        after each navigation: it takes the challenged page's screenshot."""
        return self.blocks.challenged(page or self.page)

    def take_challenges(self) -> list[dict[str, object]]:
        """Challenges seen since the last call, oldest first; each returned once."""
        return self.blocks.take_challenges()

    def start(self) -> None:
        blocks.BlockWatch(challenges=self._config.challenges)  # an unknown mode fails before Chrome starts
        storage_state: str | None = None
        if self._config.storage_state_path:
            path = Path(self._config.storage_state_path).expanduser()
            if not path.is_file():
                msg = (
                    f"storage_state not found at {path}. "
                    "Run `python -m singer_playwright auth` first."
                )
                raise FileNotFoundError(msg)
            storage_state = str(path)

        width, height = self._config.viewport_width, self._config.viewport_height
        self._playwright = start_playwright(stealth=self._config.stealth)
        if max_stealth():
            self._logger.info("Browser: patchright with Google Chrome (this login is set to max stealth)")
        self._browser = launch_chromium(
            self._playwright, headless=self._config.headless, width=width, height=height, logger=self._logger
        )
        options = context_options(width=width, height=height)
        if self._config.user_agent and not max_stealth():
            options["user_agent"] = self._config.user_agent
        if storage_state is not None:
            options["storage_state"] = storage_state
        self._video_dir = videos.recording_dir()
        if self._video_dir is not None:
            options["record_video_dir"] = str(self._video_dir)
            options["record_video_size"] = videos.SIZE
        self._context = self._browser.new_context(**options)
        self._blocks = blocks.watch(self._context, self._logger, challenges=self._config.challenges)
        self._network = network.NetworkProfile.watch(self._context, self._config.label, self._logger, watch_blocks=False)
        self._page = self._context.new_page()

    def stop(self) -> None:
        recordings: list[Path] = []
        if self._blocks is not None:
            # Refusals still waiting for their page to render are reported while it is open.
            self._blocks.flush()
        if self._context is not None:
            if self._video_dir is not None:
                recordings = self._recordings()
            self._context.close()
            self._context = None
        if self._browser is not None:
            self._browser.close()
            self._browser = None
        if self._playwright is not None:
            self._playwright.stop()
            self._playwright = None
        self._page = None
        if self._video_dir is not None:
            # Playwright finishes writing each video when its page's context closes.
            videos.keep(recordings, self._logger)
            shutil.rmtree(self._video_dir, ignore_errors=True)
            self._video_dir = None
        if self._network is not None:
            self._network.report()
            self._network = None

    def _recordings(self) -> list[Path]:
        paths: list[Path] = []
        for page in self.context.pages:
            try:
                if page.video is not None:
                    paths.append(Path(page.video.path()))
            except Exception:  # noqa: BLE001 - a recording must never stop the run
                self._logger.debug("no recording for a page", exc_info=True)
        return paths

    def __enter__(self) -> BrowserRuntime:
        self.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.stop()


def browser_session(config: BrowserConfig) -> Iterator[BrowserRuntime]:
    """Context manager yielding a started BrowserRuntime."""
    runtime = BrowserRuntime(config)
    try:
        runtime.start()
        yield runtime
    finally:
        runtime.stop()
