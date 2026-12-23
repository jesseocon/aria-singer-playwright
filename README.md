# aria-singer-playwright

Shared **Playwright + Singer SDK** framework for browser-backed taps (`PlaywrightTap`, `PlaywrightStream`, auth CLI, workshop daemon).

Site-specific taps live in **separate repos** (e.g. [aria-lighthouse-tap](https://github.com/jesseocon/aria-lighthouse-tap)). They depend on this package only—not on each other.

## Install as a dependency

**Local sibling checkout (development):**

```toml
# consumer pyproject.toml
[tool.uv.sources]
singer-playwright = { path = "../aria-singer-playwright", editable = true }
```

**Git tag (CI / production):**

```toml
[tool.uv.sources]
singer-playwright = { git = "https://github.com/jesseocon/aria-singer-playwright.git", rev = "v0.1.0" }
```

Then `dependencies = ["singer-playwright", …]` and `uv sync`.

## Develop the framework

```bash
cd aria-singer-playwright
uv sync
uv run pytest
```

## Auth CLI

```bash
uv run python -m singer_playwright auth --url https://example.com/login --out storage_state.json
```

## Workshop (scraper iteration)

The workshop CLI lives in this package. **Site-specific** DOM helpers belong in the Meltano project, e.g. `aria-lighthouse/workshop/page_scripts.js`.

From a tap project root (Lighthouse):

```bash
./scripts/scraper.sh start --storage-state storage_state.json --detach
./scripts/scraper.sh observe
```

Or set `MELTANO_PROJECT_ROOT` / `SINGER_PLAYWRIGHT_WORKSHOP_SCRIPTS` before `uv run python -m singer_playwright workshop …`.

See Lighthouse `.cursor/skills/playwright-scraper-workshop/SKILL.md`.

### Sign-ins nobody should see

A sealed aria-runner login (the customer typed it in through a request link) goes into the
daemon's environment, and `fill --value-env` types it; steps and recipes keep only the name:

```bash
aria-runner credentials exec crd_abc123 -- \
  uv run python -m singer_playwright workshop start --storage-state /tmp/ws.json --headed --detach
# exec printed ARIA_SIGN_IN_URL (not secret)
uv run python -m singer_playwright workshop goto --url "https://login.vendor.example/"
uv run python -m singer_playwright workshop act fill --selector '#username' --value-env TAP_USERNAME
uv run python -m singer_playwright workshop act fill --selector '#password' --value-env TAP_PASSWORD
```

## Catching browser errors

A login set to max stealth runs on patchright, whose `Error` and `TimeoutError` are not
Playwright's. Never catch `playwright.sync_api.Error` or `TimeoutError` in a tap; catch the
framework's tuples, which cover both engines:

```python
from singer_playwright.errors import BROWSER_ERRORS, BROWSER_TIMEOUTS

try:
    locator.count()
except BROWSER_ERRORS:  # e.g. the frame detached mid-redirect
    ...
```

## Refusals: rate limits and bot challenges

Every browser `BrowserRuntime` opens is watched (`singer_playwright.blocks`). What counts:

- **Challenge**: the page's **main-frame** document is a challenge page. Vendor challenge
  platforms (Cloudflare, DataDome, PerimeterX, Imperva, Akamai) by their headers or markers. A
  reCAPTCHA or hCaptcha counts only when the page is an interstitial (`blocks.is_interstitial`):
  at most 1,500 characters of visible text, at most 5 links and no `<nav>`, and no form fields
  of its own (text, email, select, textarea) beside the captcha's. Iframe documents (lead
  forms, widgets, ads) never count, so a page with a captcha on an embedded form is a normal
  page: no event, no screenshot.
- **Rate limit**: a 429 on the main-frame document or on a request to the page's own site
  (www.example.com and api.example.com are one site; third-party assets and trackers are not).

Each challenged URL is reported once, with its evidence: `url` (the page's main-frame URL),
`frame_url`, `main_frame`, `status`, `vendor`, `marker` (the exact header or text that
matched), `html` (a copy of the matched document) and `screenshot` (the rendered page); a rate
limit also carries `request_url`. `html` and `screenshot` are file names in the run's
screenshot folder (`ARIA_SCREENSHOT_DIR`), sharing a stem. At most 25 URLs per browser get
files; past that the event's message says the limit was reached.

What a challenge is depends on the tap:

```python
from singer_playwright.browser import BrowserConfig, BrowserRuntime

# Login scrapers (default): a challenge is a refused run. Events are `blocked`; aria-runner
# cools the login down.
BrowserConfig(challenges="blocked")

# Crawlers: a challenged page is a page result, not a refused run. Events are `quarantined`
# (url, reason="challenge", host, vendor, status, screenshot, message, plus the evidence above).
# Rate limits stay `blocked` in both modes.
runtime = BrowserRuntime(BrowserConfig(challenges="quarantine", user_agent=ua))
runtime.start()
response = runtime.page.goto(url)
challenge = runtime.challenged()  # or runtime.challenged(page) for another page
if challenge is not None:
    # {"url", "frame_url", "main_frame", "host", "reason", "status", "vendor", "marker",
    #  "screenshot", "html", ...}
    record_quarantined_page(url, challenge)
```

`runtime.challenged(page=None) -> dict | None` is the challenge the page shows now (reset by its
next main-frame navigation). `runtime.take_challenges() -> list[dict]` returns every challenge
since the last call, once each. Both wait briefly for the page's checks to finish and take the
screenshot: the browser's event handlers can't take one, so call `challenged()` right after each
navigation. A page that navigates on first is reported without a screenshot (its HTML is kept);
`runtime.stop()` reports anything still waiting. The watcher itself is `runtime.blocks`
(`blocks.watch(context, logger, challenges=...)` for a context a tap opens on its own).

## New vendor Meltano repo

```bash
./scripts/new-vendor-repo.sh
# or: cookiecutter cookiecutter-vendor-meltano -o ..
```

See [docs/new-vendor-repo.md](docs/new-vendor-repo.md).

## Releases

Tag `v0.1.0`, `v0.3.0`, … on this repo. Consumer taps pin `rev` in `[tool.uv.sources]`.
