"""Signs that a site refused the browser: rate limits and bot-challenge pages.

Every context a tap opens is watched (``BrowserRuntime``, ``NetworkProfile.watch`` and
``attach`` start it). What counts:

- **Challenge**: the page's *main-frame* document is a challenge page. A vendor challenge
  platform (Cloudflare, DataDome, PerimeterX, Imperva, Akamai) is recognised by its headers or
  markers. A generic captcha (reCAPTCHA, hCaptcha) counts only when the page is an interstitial
  (``is_interstitial``): a page that merely embeds a captcha, such as a lead form, is a normal
  page. Iframe documents (lead forms, widgets, ads) never count.
- **Rate limit**: a 429 on the main-frame document or on a request to the same site as the
  page (third-party assets and trackers don't count).

Each challenged or rate-limited URL is reported once, with its evidence: the URL, the frame,
the status, the vendor, the exact marker that matched, a copy of its HTML and a screenshot of
the rendered page, taken on the tap's thread (at most ``MAX_SCREENSHOTS`` URLs per browser). By default
(``challenges="blocked"``, for login scrapers) both are ``blocked`` progress events: aria-runner
treats a failed run that saw one as blocked rather than transient and cools the login down,
since knocking again is what gets an account or IP flagged. A crawler passes
``challenges="quarantine"``: a challenged page is then a page result, reported as a
``quarantined`` event, and the run is not refused. Rate limits are ``blocked`` in both modes.

A tap learns whether a page was challenged with ``BlockWatch.challenged(page)`` or
``take_challenges()`` (also on ``BrowserRuntime``); asking takes the screenshot.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from singer_playwright import progress

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Page, Response

BLOCKED = "blocked"
QUARANTINE = "quarantine"
CHALLENGE_MODES = (BLOCKED, QUARANTINE)

# Text in a challenge platform's page -> who served the challenge.
VENDOR_MARKERS: tuple[tuple[str, str], ...] = (
    ("_cf_chl_opt", "cloudflare"),
    ("cf-challenge", "cloudflare"),
    ("Attention Required! | Cloudflare", "cloudflare"),
    ("captcha-delivery.com", "datadome"),
    ("px-captcha", "perimeterx"),
    ("_pxCaptcha", "perimeterx"),
    ("Pardon Our Interruption", "imperva"),
    ("Incapsula incident ID", "imperva"),
    ("errors.edgesuite.net", "akamai"),
    ("/_sec/cp_challenge/", "akamai"),
)
# A captcha script or widget. Many ordinary pages (lead forms, sign-ups) carry one, so these
# count only on an interstitial page (is_interstitial).
CAPTCHA_MARKERS: tuple[str, ...] = ("hcaptcha.com/captcha", "js.hcaptcha.com", "www.google.com/recaptcha", "www.recaptcha.net/recaptcha")
# Kept for callers of v0.14 and earlier.
BODY_MARKERS: tuple[tuple[str, str], ...] = (*VENDOR_MARKERS, *((m, "captcha") for m in CAPTCHA_MARKERS))
# Pages worth reading for markers: challenge pages are small, data pages can be large.
MAX_BODY = 512_000
# A 200 page is read only when its Content-Length says it is at most this big.
MAX_INTERSTITIAL_BYTES = 20_000
# Statuses a challenge or refusal page comes back with.
REFUSAL_STATUSES = frozenset({401, 403, 405, 429, 503})
# An interstitial says little and links almost nowhere.
INTERSTITIAL_MAX_TEXT = 1_500
INTERSTITIAL_MAX_LINKS = 5
# How long asking about a page waits for its responses' checks to finish.
CHECK_WAIT_SECONDS = 5.0
# Screenshots of challenged pages per browser, so a storm of challenges doesn't flood storage.
MAX_SCREENSHOTS = 25

_HIDDEN = re.compile(r"(?is)<(script|style|noscript|template|svg)\b.*?</\1\s*>")
_TAG = re.compile(r"(?s)<[^>]*>")
_LINK = re.compile(r"(?i)<a\s[^>]*\bhref\s*=")
_NAV = re.compile(r"(?i)<nav\b|role\s*=\s*[\"']?navigation")
_INPUT = re.compile(r"(?i)<input\b[^>]*>")
_INPUT_TYPE = re.compile(r"(?i)\btype\s*=\s*[\"']?([a-z-]+)")
_FIELD = re.compile(r"(?i)<(select|textarea)\b([^>]*)>")
_ENTITY = re.compile(r"&[#a-z0-9]+;", re.IGNORECASE)
# Input types that are not a person's own data entry.
_NOT_A_FIELD = frozenset({"hidden", "submit", "button", "image", "reset", "checkbox", "radio"})
# Fields a captcha widget writes into itself.
_CAPTCHA_FIELDS = ("g-recaptcha-response", "h-captcha-response", "cf-turnstile-response")
# Second-level labels under a country code that are a public suffix (co.uk, com.ec, gob.ec).
_PUBLIC_SECOND_LEVEL = frozenset({"ac", "co", "com", "edu", "gob", "gov", "mil", "net", "nom", "or", "org"})


def _host(url: str) -> str | None:
    try:
        return urlsplit(url).hostname or None
    except ValueError:
        return None


def site(host: str) -> str:
    """The registrable domain of ``host``, close enough to tell first party from third:
    www.uide.edu.ec and go.uide.edu.ec -> uide.edu.ec; cdn.example.com -> example.com."""
    labels = host.lower().rstrip(".").split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _PUBLIC_SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def visible_text(body: str) -> str:
    """The page's text a person sees, roughly: tags, scripts and styles removed, spaces squeezed."""
    text = _ENTITY.sub(" ", _TAG.sub(" ", _HIDDEN.sub(" ", body)))
    return " ".join(text.split())


def _has_own_fields(body: str) -> bool:
    for tag in _INPUT.findall(body):
        kind = _INPUT_TYPE.search(tag)
        if (kind.group(1).lower() if kind else "text") not in _NOT_A_FIELD:
            return True
    return any(not any(name in attrs for name in _CAPTCHA_FIELDS) for _, attrs in _FIELD.findall(body))


def is_interstitial(body: str) -> bool:
    """Whether a page is a stand-in shown instead of the site (a "verify you are human" page)
    rather than a page of the site. All of:

    - at most ``INTERSTITIAL_MAX_TEXT`` characters of visible text,
    - at most ``INTERSTITIAL_MAX_LINKS`` links and no site navigation (``<nav>``), and
    - no form fields of its own (text, email, select, textarea…) beside the captcha's.

    A lead form with a reCAPTCHA has fields; a site page with one has navigation and text.
    """
    if _NAV.search(body) or len(_LINK.findall(body)) > INTERSTITIAL_MAX_LINKS:
        return False
    if _has_own_fields(body):
        return False
    return len(visible_text(body)) <= INTERSTITIAL_MAX_TEXT


def challenge_match(status: int, headers: dict[str, str], body: str) -> tuple[str, str] | None:
    """(vendor, marker) for a challenge page: who served it and the exact header or text that
    matched. None when the document doesn't look like a challenge. ``headers`` are lower-cased.

    Judges one document; the watcher asks only for a page's main-frame document."""
    if headers.get("cf-mitigated", "").lower() == "challenge":
        return "cloudflare", "cf-mitigated: challenge"
    if status in REFUSAL_STATUSES and "x-datadome" in headers:
        return "datadome", f"x-datadome header on HTTP {status}"
    for marker, vendor in VENDOR_MARKERS:
        if marker in body:
            return vendor, marker
    if status == 403 and "AkamaiGHost" in headers.get("server", "") and "Reference&#32;&#35;" in body:
        return "akamai", "server: AkamaiGHost and Reference&#32;&#35;"
    for marker in CAPTCHA_MARKERS:
        if marker in body and is_interstitial(body):
            return "captcha", marker
    return None


def challenge_vendor(status: int, headers: dict[str, str], body: str) -> str | None:
    """Who challenged this page, or None when it doesn't look like a challenge."""
    match = challenge_match(status, headers, body)
    return match[0] if match else None


# What a record shows a tap (BlockWatch.challenged / take_challenges) and every event carries.
# request_url: a rate limit's request (an API call, not the page itself).
EVIDENCE = ("url", "frame_url", "main_frame", "request_url", "host", "reason", "status", "vendor", "marker", "screenshot", "html")


class BlockWatch:
    """Watches one browser context for refusals; reports each challenged or rate-limited URL once.

    ``challenges``: ``"blocked"`` (default) reports a challenge page as ``blocked``, a refused
    run; ``"quarantine"`` reports it as ``quarantined``, a page result.

    No judgment without evidence: every record carries the page's URL, the frame's URL and
    whether it is the main frame, the status, the vendor, the exact marker that matched, a copy
    of the matched document's HTML (saved at once) and a screenshot of the page showing it (at
    most ``max_screenshots`` URLs get files, per browser).

    The screenshot is taken on the tap's own thread, never inside the browser's event handlers
    (a capture there does not finish while the tap goes on driving the page): when the tap asks
    ``challenged(page)`` or ``take_challenges()``, or calls ``settle()``, and when the browser
    closes (``flush()``). The event is reported then. A page that navigates on before any of
    those is reported without a screenshot, its HTML kept.
    """

    def __init__(
        self,
        logger: logging.Logger | None = None,
        *,
        challenges: str = BLOCKED,
        max_screenshots: int = MAX_SCREENSHOTS,
    ) -> None:
        if challenges not in CHALLENGE_MODES:
            msg = f"challenges must be one of {', '.join(CHALLENGE_MODES)}, not {challenges!r}"
            raise ValueError(msg)
        self.challenges = challenges
        self.max_screenshots = max_screenshots
        self._logger = logger or logging.getLogger("singer_playwright")
        # (frame url, reason) -> its record: each URL is reported once.
        self._seen: dict[tuple[str, str], dict[str, Any]] = {}
        self._evidenced = 0
        # Every refusal reported or waiting for its screenshot: see EVIDENCE.
        self.blocks: list[dict[str, Any]] = []
        self._untaken: list[dict[str, Any]] = []
        # page -> the challenge its current main-frame document is (None: not challenged).
        self._current: dict[Any, dict[str, Any] | None] = {}
        # page -> a refusal of its main-frame document waiting for its screenshot.
        self._pending: dict[Any, dict[str, Any]] = {}
        # page -> responses of it still being checked.
        self._checking: dict[Any, int] = {}

    # --- what a tap asks (the tap's thread) ------------------------------------------------

    def challenged(self, page: Page) -> dict[str, Any] | None:
        """The challenge ``page`` shows now, or None. Reset by the page's next main-frame
        navigation. Keys: see ``EVIDENCE`` (screenshot and html are file names, or None).
        Takes the page's screenshot first if it is due."""
        self.settle(page)
        found = self._current.get(page)
        return _public(found) if found else None

    def take_challenges(self) -> list[dict[str, Any]]:
        """Challenges seen since the last call, oldest first, each returned once (a URL
        challenged twice comes back twice, with the first one's evidence)."""
        self.settle()
        taken, self._untaken = self._untaken, []
        return [_public(c) for c in taken]

    def settle(self, page: Page | None = None) -> None:
        """Screenshot and report refusals waiting on ``page`` (default: every page). Call from
        the tap's thread, never from a browser event handler. Never raises."""
        self._wait_for_checks(page)
        for waiting in [page] if page is not None else list(self._pending):
            try:
                self._settle(waiting, shoot=True)
            except Exception:  # noqa: BLE001 - evidence must never break the run
                self._logger.debug("could not report a refusal", exc_info=True)

    def flush(self) -> None:
        """Report everything still waiting (the browser is about to close). Never raises."""
        self.settle()

    # --- watching (browser event handlers: no browser calls that wait on the page) ---------

    def attach(self, context: BrowserContext) -> None:
        context.on("response", self._response)
        context.on("page", self._page)
        for page in context.pages:
            self._page(page)

    def _page(self, page: Page) -> None:
        page.on("close", lambda: self._closed(page))

    def _response(self, response: Response) -> None:
        try:
            page = response.frame.page
        except Exception:  # noqa: BLE001 - a service worker's request has no frame
            page = None
        # Reading a body waits on the browser, so a goto can return before its check is done.
        self._checking[page] = self._checking.get(page, 0) + 1
        try:
            self._check(response)
        except Exception:  # noqa: BLE001 - watching must never break the run
            self._logger.debug("block check failed", exc_info=True)
        finally:
            self._checking[page] -= 1
            if not self._checking[page]:
                del self._checking[page]

    def _wait_for_checks(self, page: Page | None) -> None:
        """Let checks still reading a body finish (the tap's thread; pumping the browser's events
        is what lets them)."""
        deadline = time.monotonic() + CHECK_WAIT_SECONDS
        while time.monotonic() < deadline:
            busy = [p for p in self._checking if p is not None and (page is None or p is page)]
            if not busy:
                return
            try:
                busy[0].wait_for_timeout(20)
            except Exception:  # noqa: BLE001 - the page closed; its checks are moot
                return

    def _check(self, response: Response) -> None:
        url = response.url
        host = _host(url)
        if host is None:
            return
        request = response.request
        try:
            frame = response.frame
        except Exception:  # noqa: BLE001 - a service worker's request has no frame
            return
        main_document = request.resource_type == "document" and frame.parent_frame is None
        page = frame.page
        if main_document:
            # A new main-frame document: the page no longer shows what it showed before.
            self._settle(page, shoot=False)
            self._current[page] = None
        status = response.status
        headers = {k.lower(): v for k, v in response.headers.items()}
        if status == 429:
            if main_document or _same_site(host, page.url):
                body = _body(response) if main_document else ""
                found = {
                    "url": url if main_document else page.main_frame.url,
                    "frame_url": url if main_document else frame.url,
                    "main_frame": frame.parent_frame is None,
                    "request_url": url,
                }
                self._refused(found, host, "rate_limited", status, None, "HTTP 429", body, page if main_document else None)
            return
        if not main_document:
            return  # iframe documents (lead forms, widgets, ads) and assets are never a challenge
        if status not in REFUSAL_STATUSES and "cf-mitigated" not in headers:
            # A 200 page is read only when it is small enough to be an interstitial.
            length = headers.get("content-length")
            if length is None or not length.isdigit() or int(length) > MAX_INTERSTITIAL_BYTES:
                return
        body = _body(response)
        match = challenge_match(status, headers, body)
        if match is not None:
            found = {"url": url, "frame_url": url, "main_frame": True}
            self._refused(found, host, "challenge", status, match[0], match[1], body, page)

    def _refused(
        self,
        found: dict[str, Any],
        host: str,
        reason: str,
        status: int,
        vendor: str | None,
        marker: str,
        body: str,
        page: Page | None,
    ) -> None:
        key = (found.get("request_url") or found["frame_url"], reason)
        record = self._seen.get(key)
        first = record is None
        if record is None:
            record = {**found, "host": host, "reason": reason, "status": status, "vendor": vendor, "marker": marker, "screenshot": None, "html": None}
            self._seen[key] = record
            self.blocks.append(record)
        if reason == "challenge" and page is not None:
            self._current[page] = record
            self._untaken.append(record)
        if not first:
            return  # reported already, with its evidence
        if self._evidenced >= self.max_screenshots:
            record["_capped"] = True
        elif body or page is not None:
            self._evidenced += 1
            if body:
                from singer_playwright import screenshots

                record["html"] = screenshots.save_html(body, _label(record), self._logger)
        if page is None or record.get("_capped"):
            self._report(record)
        else:
            self._pending[page] = record  # the screenshot is taken on the tap's thread

    def _settle(self, page: Page, *, shoot: bool) -> None:
        record = self._pending.pop(page, None)
        if record is None:
            return
        try:
            if shoot and not page.is_closed() and page.url == record["url"]:
                from singer_playwright import screenshots

                stem = Path(record["html"]).stem if record["html"] else None
                record["screenshot"] = screenshots.screenshot(page, _label(record), self._logger, stem=stem)
            elif not shoot:
                record["_moved_on"] = True
        finally:
            self._report(record)

    def _closed(self, page: Page) -> None:
        self._settle(page, shoot=False)
        self._current.pop(page, None)

    def _report(self, record: dict[str, Any]) -> None:
        url, host, status, vendor = record["url"], record["host"], record["status"], record["vendor"]
        note = ""
        if record.pop("_capped", False):
            note = f"; no screenshot or HTML, the limit of {self.max_screenshots} per browser was reached"
        elif record.pop("_moved_on", False):
            note = "; no screenshot, the page moved on before one could be taken"
        if record["reason"] == "challenge" and self.challenges == QUARANTINE:
            kind = "quarantined"
            message = f"{url} is a challenge page ({vendor}: {record['marker']}, HTTP {status}); kept as a page result{note}"
        else:
            kind = BLOCKED
            at = record.get("request_url") or url
            message = f"{host} refused the browser ({vendor or record['reason']}: {record['marker']}, HTTP {status}) at {at}{note}"
        fields = {key: record.get(key) for key in EVIDENCE}
        for key in ("url", "frame_url", "request_url"):
            if fields[key]:
                fields[key] = str(fields[key])[:2000]
        progress.report(self._logger, kind, **fields, message=message[:2000])


def _label(record: dict[str, Any]) -> str:
    return f"{record['vendor'] or record['reason']} on {record['host']}"


def _body(response: Response) -> str:
    try:
        return response.text()[:MAX_BODY]
    except Exception:  # noqa: BLE001 - redirects and closed pages have no body
        return ""


def _public(record: dict[str, Any]) -> dict[str, Any]:
    return {key: record.get(key) for key in EVIDENCE}


def _same_site(host: str, page_url: str) -> bool:
    page_host = _host(page_url)
    return page_host is not None and site(host) == site(page_host)


def watch(
    context: BrowserContext,
    logger: logging.Logger | None = None,
    *,
    challenges: str = BLOCKED,
    max_screenshots: int = MAX_SCREENSHOTS,
) -> BlockWatch:
    """Start watching ``context`` for refusals. ``challenges="quarantine"`` for crawlers: a
    challenge page is a page result (``quarantined``), not a refused run."""
    watcher = BlockWatch(logger, challenges=challenges, max_screenshots=max_screenshots)
    watcher.attach(context)
    return watcher
