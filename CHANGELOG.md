# Changelog

## v0.15.0

- Challenge detection judges only the page's main-frame document. Iframe documents (lead forms,
  widgets, ads) are never a refusal, and a reCAPTCHA or hCaptcha counts only on an interstitial
  page (`blocks.is_interstitial`: little text, few links, no navigation, no form fields of its
  own). Vendor challenge platforms keep their markers. A 429 counts only for the main-frame
  document or a request to the page's own site. (UIDE crawl, 2026-12-23: a Pardot lead form in an
  iframe loads reCAPTCHA Enterprise and was reported as a challenge, so the run was refused.)
- Every challenged URL is reported (once per URL, not per host), with its evidence: `url`,
  `frame_url`, `main_frame`, `status`, `vendor`, `marker`, `html` (a copy of the document) and
  `screenshot` (the rendered page, taken on the tap's thread; the old one was taken inside the
  response handler before the page rendered). At most 25 URLs per browser get files.
- `BrowserConfig(challenges="quarantine")` (or `blocks.watch(..., challenges="quarantine")`) for
  crawlers: a challenged page is a page result, reported as a `quarantined` event, not a refused
  run. Default `"blocked"` keeps the old behaviour. Rate limits are `blocked` in both modes.
- `BrowserRuntime.challenged(page=None)` and `take_challenges()`: whether a page was challenged,
  with its evidence. `BrowserRuntime.blocks` is the watcher.
- `NetworkProfile.watch(..., watch_blocks=False)` for a caller that watches the context itself.
- `screenshots.save_html` and `screenshot(stem=)`: HTML evidence beside a screenshot.

## v0.14.0

- `BROWSER_ERRORS` and `BROWSER_TIMEOUTS` (`singer_playwright.errors`, also exported at the top
  level): the browser's `Error` and `TimeoutError` from both engines. A login set to max stealth
  drives patchright, whose error classes are not Playwright's, so `except playwright.sync_api.Error`
  misses them. Taps catch these tuples instead. (Hotel Effectiveness, 2026-12-20: a sign-in guard
  for a frame detaching mid-redirect caught only Playwright's `Error`, and the run failed.)

## v0.13.0

- `BrowserConfig.user_agent`: the user agent every page and request of the browser sends, for a tap
  that identifies itself (the site crawler sends its own name, so sites can see who reads them and
  robots.txt rules for it apply). Left out, the engine's own; ignored for a login set to max stealth.

## v0.12.2

- While a `PlaywrightTap` syncs, `sys.stdout` goes to stderr and Singer messages go to the real stdout
  (`GuardedSingerWriter`). A stray `print()` can no longer reach the loader, which failed on any line
  that isn't JSON (Lighthouse, 2026-12-12: "Unable to parse: Waiting for Spider table (rate-plans)… 10s").
  A subclass's own `sync_all` is guarded too, so its teardown (sign-out, hand-off) is covered.

## v0.12.1

- Pins `playwright==1.63.0` and `patchright==1.64.4` exactly (they were floors). Playwright 1.65
  reached images that install through Meltano or pip, whose driver also needs `libatomic1`. These
  are the versions the connectors were tested on (aria-str-tap's uv.lock). The two packages ship
  their own drivers and share only greenlet and pyee, which both accept.

## v0.12.0

- `workshop act fill --value-env NAME` types the value of the daemon's environment variable NAME
  instead of `--value`. For sign-ins nobody should see: aria-runner's sealed logins (a customer
  typed them in through a request link) reach the daemon's environment through
  `aria-runner credentials exec <login> -- python -m singer_playwright workshop start ...`. The step,
  the step log and saved recipes keep `value_env`, never the value, and replaying a recipe reads the
  variable again (`recipe.fill_value`). Each such value is also replaced with `[sealed]` in the
  request bodies the network recorder saves (as typed, form-encoded and JSON-escaped).

## v0.11.0

- A login's own proxy: aria-runner sets `ARIA_PROXY_URL` (`http://user:pass@host:port`) for every
  run on a login that has one, and `launch_chromium` gives it to both engines (Playwright and
  patchright). Before the browser is handed back, a page in a throwaway context asks
  api.ipify.org (then ifconfig.me) for the exit IP. No answer raises `ProxyUnavailable`; an IP
  other than `ARIA_PROXY_EXPECTED_IP` raises `ProxyMismatch`. Both are `ProxyError`, never retried,
  and never name the proxy's username or password. The exit IP is reported as a `proxy` notice.
- `ARIA_BROWSER_TIMEZONE` now applies under the standard engine too (the context's
  `timezone_id`); max stealth keeps setting Chrome's own `TZ`.

## v0.7.0

- Video of a run's browser: when aria-runner starts a run with "record video" it sets
  `ARIA_RECORD_VIDEO=1`, and `BrowserRuntime` records every page (1280x800 WebM). When the browser
  closes, each recording moves into the run's `ARIA_SCREENSHOT_DIR` and a notice names it
  (`code: video`, `video: <file>`), so the runner uploads it and the console plays it. Nothing is
  recorded otherwise. `BrowserRuntime(config, logger)` takes the tap's logger for that notice;
  `PlaywrightTap` passes its own.

## v0.6.0

- Stealth (playwright-stealth 2.0.3), off by default: `BrowserConfig(stealth=True)`, the tap setting
  `stealth: true`, or `workshop start --stealth`. It hides the signs of an automated browser
  (`navigator.webdriver`, the HeadlessChrome user agent in the page and in request headers, empty
  plugins, WebGL vendor, and so on). `navigator.platform` follows the host (Linux x86_64 in Cloud Run)
  so it agrees with the user agent; stealth's own default is Win32.

## v0.5.0

- `singer_playwright.errors.TransientError`: raise it (or any exception with `retryable = True`)
  once a tap's own retries have run out on a failure that usually clears up (a rate limit, a
  vendor outage). The stream's error event says `"retryable": true`, and aria-runner (0.1.29)
  queues the run again later instead of treating it as permanent.

## v0.4.0

- `singer_playwright.codes.wait_for_code(address, after=...)`: the newest sign-in code a vendor
  emailed to the login's code inbox since `after`, handed over once by aria-runner's code
  broker (runner 0.1.24). For logins with an emailed one-time code, such as Okta's email factor.

## v0.3.0

- Screenshots for aria-runner runs: `singer_playwright.screenshots.screenshot(page, label, logger)`
  and `PlaywrightStream.screenshot(label)` save a JPEG to the run's `ARIA_SCREENSHOT_DIR` and
  report a `notice` naming it (`code: screenshot`), which the console shows in the run's log
  panel. A failing stream keeps one automatically before it reports the error. Never raises;
  outside a run nothing is saved.

## v0.2.0

- `PlaywrightStream` reports run progress for aria-runner (contract v1): each stream's start,
  finish with its row count, and failure. New `report`, `progress`, `notice` and `skip` helpers
  (`singer_playwright.progress`).
- Password login (`auth_method: password`), SSO with TOTP, Cloud Run Chromium flags, workshop
  tab following and downloads (since v0.1.0).
- Template: run progress section, `v0.2.0` pin.

## v0.1.0

- Initial release: `PlaywrightTap`, `PlaywrightStream`, auth CLI, workshop daemon.
- Vendor repo cookiecutter (`cookiecutter-vendor-meltano`).
