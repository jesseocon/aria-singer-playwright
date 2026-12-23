"""A refused browser is reported with its evidence: rate limits and challenge pages, once per URL.

Fixtures in tests/fixtures/blocks:

- uide_pardot_form.html: https://go.uide.edu.ec/l/455762/2023-03-15/8c1nxm as served on
  2026-12-23 (HTTP 200, 14,910 bytes), a Salesforce Pardot lead form that loads reCAPTCHA
  Enterprise. Inside an iframe it was reported as a challenge in production that day.
- uide_alianza_page.html: https://www.uide.edu.ec/alianza-uide-ministerio-de-educacion/, the page
  that embeds it (scripts, styles and SVGs stripped to keep it small).
- captcha_interstitial.html: a reCAPTCHA gate shaped like Google's /sorry page: a notice, the
  widget, nothing of the site.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from singer_playwright import blocks, progress, screenshots
from singer_playwright.browser import BrowserConfig, BrowserRuntime
from singer_playwright.network import NetworkProfile
from singer_playwright.progress import MARKER

FIXTURES = Path(__file__).parent / "fixtures" / "blocks"
PARDOT = (FIXTURES / "uide_pardot_form.html").read_text(encoding="utf-8")
PARENT = (FIXTURES / "uide_alianza_page.html").read_text(encoding="utf-8")
INTERSTITIAL = (FIXTURES / "captcha_interstitial.html").read_text(encoding="utf-8")
PARENT_URL = "https://www.uide.edu.ec/alianza-uide-ministerio-de-educacion/"
PARDOT_URL = "https://go.uide.edu.ec/l/455762/2023-03-15/8c1nxm"
CHALLENGE = "<html><head><title>Just a moment...</title></head><body><script>window._cf_chl_opt={}</script></body></html>"
FINE = "<html><body><p>fine</p></body></html>"


def _events(caplog: pytest.LogCaptureFixture, *kinds: str) -> list[dict]:
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith(MARKER)]
    wanted = kinds or ("blocked", "quarantined")
    return [e for e in (json.loads(x.removeprefix(MARKER)) for x in lines) if e["kind"] in wanted]


def _site(route) -> None:  # never leaves the machine
    url = route.request.url
    if url == PARENT_URL:
        # The page lazy-loads the form (data-src); load it straight away.
        route.fulfill(status=200, content_type="text/html", body=PARENT.replace(f'data-src="{PARDOT_URL}"', f'src="{PARDOT_URL}"'))
    elif url == PARDOT_URL:
        route.fulfill(status=200, content_type="text/html", body=PARDOT)
    elif url.endswith(("/gate", "/gate2")):
        route.fulfill(status=200, content_type="text/html", body=INTERSTITIAL)
    elif url.endswith(("/challenge", "/challenge2")):
        route.fulfill(status=403, content_type="text/html", body=CHALLENGE)
    elif url.endswith("/api"):
        route.fulfill(status=429, content_type="application/json", body="{}")
    elif url.startswith(("https://site.test/", "https://www.uide.edu.ec/")):
        route.fulfill(status=200, content_type="text/html", body=FINE)
    else:
        route.abort()  # third-party scripts, fonts, trackers


@pytest.fixture
def run_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(screenshots.DIR_ENV, str(tmp_path))
    return tmp_path


@pytest.fixture
def logger(caplog: pytest.LogCaptureFixture) -> logging.Logger:
    caplog.set_level(logging.INFO, logger="test-blocks")
    return logging.getLogger("test-blocks")


def _runtime(logger: logging.Logger, **config: object) -> BrowserRuntime:
    runtime = BrowserRuntime(BrowserConfig(**config), logger)
    runtime.start()
    runtime.context.route("**/*", _site)
    return runtime


def test_challenge_pages_and_rate_limits_are_reported_once_per_url(caplog, logger) -> None:
    with BrowserRuntime(BrowserConfig(), logger) as runtime:
        runtime.context.route("**/*", _site)
        page = runtime.page
        page.goto("https://site.test/")
        page.goto("https://site.test/challenge")
        page.goto("https://site.test/challenge")
        page.goto("https://site.test/challenge2")
        page.evaluate("() => fetch('/api')")
        page.evaluate("() => fetch('/api')")
    events = sorted(_events(caplog), key=lambda e: (e["reason"], e["url"]))
    assert [(e["kind"], e["reason"], e.get("vendor"), e["url"]) for e in events] == [
        ("blocked", "challenge", "cloudflare", "https://site.test/challenge"),
        ("blocked", "challenge", "cloudflare", "https://site.test/challenge2"),
        ("blocked", "rate_limited", None, "https://site.test/challenge2"),
    ]
    assert events[0]["marker"] == "_cf_chl_opt" and events[0]["main_frame"] is True
    assert events[2]["request_url"] == "https://site.test/api" and events[2]["marker"] == "HTTP 429"
    assert events[2]["frame_url"] == "https://site.test/challenge2" and events[2]["main_frame"] is True


def test_a_captcha_on_an_embedded_form_is_a_normal_page(caplog, logger, run_dir) -> None:
    """The 2026-12-23 incident: the Pardot form in its parent page produces no event at all."""
    runtime = _runtime(logger)
    try:
        page = runtime.page
        page.goto(PARENT_URL, wait_until="load")
        assert any(f.url == PARDOT_URL for f in page.frames), "the form's iframe loaded"
        assert runtime.challenged(page) is None
        assert runtime.take_challenges() == []
    finally:
        runtime.stop()
    assert _events(caplog) == []
    assert list(run_dir.iterdir()) == []  # no screenshot, no HTML


def test_the_pardot_form_alone_is_not_a_challenge(caplog, logger, run_dir) -> None:
    assert blocks.challenge_match(200, {}, PARDOT) is None
    runtime = _runtime(logger)
    try:
        runtime.page.goto(PARDOT_URL)
        assert runtime.challenged() is None
    finally:
        runtime.stop()
    assert _events(caplog) == []


def test_a_captcha_interstitial_is_a_challenge_with_its_evidence(caplog, logger, run_dir) -> None:
    runtime = _runtime(logger)
    try:
        page = runtime.page
        page.goto("https://site.test/gate")
        found = runtime.challenged(page)
    finally:
        runtime.stop()
    assert found is not None
    assert found["url"] == found["frame_url"] == "https://site.test/gate"
    assert (found["vendor"], found["marker"], found["status"], found["main_frame"]) == ("captcha", "www.google.com/recaptcha", 200, True)
    (event,) = _events(caplog)
    assert event["kind"] == "blocked" and event["url"] == "https://site.test/gate"
    assert event["screenshot"] and event["html"]
    assert Path(event["html"]).stem == Path(event["screenshot"]).stem
    assert (run_dir / event["html"]).read_text(encoding="utf-8") == INTERSTITIAL
    assert (run_dir / event["screenshot"]).stat().st_size > 0
    assert sorted(p.suffix for p in run_dir.iterdir()) == [".html", ".jpg"]


def test_screenshots_stop_at_the_cap_and_the_event_says_so(caplog, logger, run_dir) -> None:
    runtime = _runtime(logger)
    runtime.blocks.max_screenshots = 1
    try:
        for url in ("https://site.test/gate", "https://site.test/gate2"):
            runtime.page.goto(url)
            assert runtime.challenged()["url"] == url
    finally:
        runtime.stop()
    first, second = _events(caplog)
    assert first["screenshot"] and "limit" not in first["message"]
    assert "screenshot" not in second and "html" not in second
    assert "the limit of 1 per browser was reached" in second["message"]
    assert second["marker"] == "www.google.com/recaptcha"  # evidence of what matched stays


def test_quarantine_mode_makes_a_challenge_a_page_result(caplog, logger, run_dir) -> None:
    runtime = _runtime(logger, challenges="quarantine")
    try:
        page = runtime.page
        page.goto("https://site.test/challenge")
        assert runtime.challenged(page) is not None  # the crawler asks per page; that takes the screenshot
        page.goto("https://site.test/")
        page.evaluate("() => fetch('/api')")
    finally:
        runtime.stop()
    quarantined, rate_limited = _events(caplog)
    assert quarantined["kind"] == "quarantined"
    assert {k: quarantined[k] for k in ("url", "reason", "host", "vendor", "status")} == {
        "url": "https://site.test/challenge",
        "reason": "challenge",
        "host": "site.test",
        "vendor": "cloudflare",
        "status": 403,
    }
    assert quarantined["screenshot"] and quarantined["message"]
    assert (rate_limited["kind"], rate_limited["reason"]) == ("blocked", "rate_limited")


def test_a_page_that_moves_on_keeps_its_html_and_says_why_there_is_no_screenshot(caplog, logger, run_dir) -> None:
    runtime = _runtime(logger)
    try:
        runtime.page.goto("https://site.test/challenge")
        runtime.page.goto("https://site.test/")
    finally:
        runtime.stop()
    (event,) = _events(caplog)
    assert "screenshot" not in event and event["html"]
    assert "the page moved on before one could be taken" in event["message"]


def test_a_tap_asks_per_page_whether_it_was_challenged(logger) -> None:
    runtime = _runtime(logger, challenges="quarantine")
    try:
        page = runtime.page
        page.goto("https://site.test/challenge")
        assert runtime.challenged(page)["url"] == "https://site.test/challenge"
        page.goto("https://site.test/")
        assert runtime.challenged(page) is None  # the next page is not
        page.goto("https://site.test/challenge")  # again: the same evidence, not reported twice
        assert [c["url"] for c in runtime.take_challenges()] == ["https://site.test/challenge"] * 2
        assert runtime.take_challenges() == []
        other = runtime.context.new_page()
        other.goto("https://site.test/")
        assert runtime.challenged(other) is None and runtime.challenged(page) is not None
    finally:
        runtime.stop()


def test_rate_limits_count_only_for_the_page_or_its_own_site(caplog, logger) -> None:
    def answer(route) -> None:
        if route.request.url.endswith("/limited"):
            route.fulfill(status=429, body="", headers={"access-control-allow-origin": "*"})
        else:
            route.fulfill(status=200, content_type="text/html", body=FINE)

    runtime = BrowserRuntime(BrowserConfig(), logger)
    runtime.start()
    runtime.context.route("**/*", answer)
    try:
        page = runtime.page
        page.goto("https://www.uide.edu.ec/")
        page.evaluate("() => fetch('https://tracker.example.net/limited').catch(() => null)")
        page.evaluate("() => fetch('https://go.uide.edu.ec/limited').catch(() => null)")
    finally:
        runtime.stop()
    assert [(e["host"], e["url"]) for e in _events(caplog)] == [("go.uide.edu.ec", "https://www.uide.edu.ec/")]


def test_network_profile_alone_still_watches(caplog, logger) -> None:
    with BrowserRuntime(BrowserConfig(), logger) as runtime:
        context = runtime._browser.new_context()  # a tap's own extra browser context
        context.route("**/*", _site)
        NetworkProfile.watch(context, "sign-out", logger)
        context.new_page().goto("https://site.test/challenge")
        context.close()
    assert [e["url"] for e in _events(caplog)] == ["https://site.test/challenge"]


def test_markers() -> None:
    assert blocks.challenge_vendor(200, {"cf-mitigated": "challenge"}, "") == "cloudflare"
    assert blocks.challenge_match(403, {"x-datadome": "1"}, "") == ("datadome", "x-datadome header on HTTP 403")
    assert blocks.challenge_vendor(200, {}, "<p>an ordinary page</p>") is None
    assert blocks.challenge_match(200, {}, INTERSTITIAL) == ("captcha", "www.google.com/recaptcha")
    # A site page carrying reCAPTCHA (navigation, text) is a normal page.
    page = '<nav><a href="/">Home</a></nav><script src="https://www.google.com/recaptcha/api.js"></script><p>Programs</p>'
    assert blocks.challenge_vendor(200, {}, page) is None


def test_interstitial_rule() -> None:
    assert blocks.is_interstitial(INTERSTITIAL)
    assert not blocks.is_interstitial(PARDOT)  # a form with fields of its own
    assert not blocks.is_interstitial(PARENT)  # navigation, links, text
    assert not blocks.is_interstitial("<p>" + "word " * 400 + "</p>")
    links = "".join(f'<a href="/{n}">{n}</a>' for n in range(blocks.INTERSTITIAL_MAX_LINKS + 1))
    assert not blocks.is_interstitial(links)
    assert blocks.is_interstitial('<form><textarea name="g-recaptcha-response"></textarea><input type="hidden"></form>')


def test_site() -> None:
    assert blocks.site("www.uide.edu.ec") == blocks.site("go.uide.edu.ec") == "uide.edu.ec"
    assert blocks.site("cdn.example.com") == "example.com"
    assert blocks.site("www.bbc.co.uk") == "bbc.co.uk"
    assert blocks.site("www.google.com") != blocks.site("www.uide.edu.ec")


def test_unknown_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="challenges must be one of"):
        blocks.BlockWatch(challenges="ignore")
    with pytest.raises(ValueError, match="challenges must be one of"):
        BrowserRuntime(BrowserConfig(challenges="ignore")).start()


def test_quarantined_is_a_known_progress_kind() -> None:
    assert '"kind":"quarantined"' in progress.line("quarantined", url="https://site.test/x", reason="challenge")
    with pytest.raises(ValueError, match="needs url"):
        progress.line("quarantined", reason="challenge")
