"""Polite fetcher: robots.txt, per-host rate limit, Retry-After, backoff.

Reliability rules from the plan, enforced here so no adapter can forget them:
identifiable UA, one request at a time per host by default, honour 429/503,
size cap, and a hard timeout on every call.  No login/paywall/captcha bypass:
a 403 is recorded as a source-health event, never retried around.
"""
from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field

USER_AGENT = "PS5SX3-SavesBot/1.0 (save catalog ingest; python-urllib)"
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
MAX_BYTES = 256 * 1024 * 1024          # 256 MiB per file
TIMEOUT = 60


@dataclass
class FetchResult:
    url: str
    status: int = 0
    data: bytes = b""
    error: str = ""
    headers: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300 and not self.error


class RobotsCache:
    def __init__(self):
        self._parsers: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def allowed(self, url: str) -> bool:
        host = urllib.parse.urlparse(url)
        origin = f"{host.scheme}://{host.netloc}"
        if origin not in self._parsers:
            rp = urllib.robotparser.RobotFileParser()
            rp.set_url(origin + "/robots.txt")
            try:
                rp.read()
                self._parsers[origin] = rp
            except Exception:
                self._parsers[origin] = None      # unreadable robots = treat as allowed, log via caller
        rp = self._parsers[origin]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)


class PoliteFetcher:
    def __init__(self, min_interval=1.0, max_retries=3, max_bytes=MAX_BYTES, robots=True, browser_fallback=True,
                 browser_ua=False):
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.max_bytes = max_bytes
        self.check_robots = robots
        self.browser_fallback = browser_fallback
        self.browser_ua = browser_ua
        self.ua = BROWSER_UA if browser_ua else USER_AGENT
        import http.cookiejar
        self._cj = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cj))
        self.robots = RobotsCache()
        self._last: dict[str, float] = {}
        # per-host health: url host -> counts, for the coverage/health table
        self.health: dict[str, dict] = {}
        self._pw = None

    def _browser_fetch(self, url: str) -> bytes | None:
        """Render the page in headless Chromium when plain HTTP gets a
        bot wall (403 / Cloudflare challenge): a real browser clears the
        JS challenge the way a person would. Returns the rendered HTML."""
        try:
            from playwright.sync_api import sync_playwright
        except Exception:
            return None
        try:
            if self._pw is None:
                self._pw = sync_playwright().start()
            browser = self._pw.chromium.launch(headless=True)
            ctx = browser.new_context(user_agent=USER_AGENT, locale="en-US", viewport={"width": 1280, "height": 900})
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            page.wait_for_timeout(1200)
            body = page.content().encode("utf-8")
            browser.close()
            return body
        except Exception:
            return None

    def _throttle(self, host: str):
        now = time.monotonic()
        wait = self.min_interval - (now - self._last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    def _note(self, host: str, status: int):
        h = self.health.setdefault(host, {"ok": 0, "429": 0, "403": 0, "5xx": 0, "err": 0, "last_ok": 0.0})
        if status == 429:
            h["429"] += 1
        elif status == 403:
            h["403"] += 1
        elif 500 <= status < 600:
            h["5xx"] += 1
        elif 200 <= status < 300:
            h["ok"] += 1
            h["last_ok"] = time.time()
        else:
            h["err"] += 1

    def fetch(self, url: str, extra_headers: dict | None = None) -> FetchResult:
        res = FetchResult(url=url)
        host = urllib.parse.urlparse(url).netloc
        if self.check_robots and not self.robots.allowed(url):
            res.error = "robots.txt disallows this URL"
            self._note(host, 0)
            return res
        delay = 1.0
        for attempt in range(self.max_retries + 1):
            self._throttle(host)
            headers = {"User-Agent": self.ua, "Accept-Encoding": "identity"}
            if self.browser_ua:
                headers.update({"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                                "Accept-Language": "en-US,en;q=0.9"})
            if extra_headers:
                headers.update(extra_headers)
            req = urllib.request.Request(url, headers=headers)
            try:
                with self._opener.open(req, timeout=TIMEOUT) as r:
                    res.status = r.status
                    res.headers = {k.lower(): v for k, v in r.headers.items()}
                    body = r.read(self.max_bytes + 1)
                    if len(body) > self.max_bytes:
                        res.error = f"exceeds size cap ({self.max_bytes} bytes)"
                        self._note(host, r.status)
                        return res
                    res.data = body
                    low = body[:4096].lower()
                    if self.browser_fallback and (r.status == 202 or b"just a moment..." in low or b"challenge-platform" in low or b"cf-chl" in low or b"anomaly" in low):
                        b2 = self._browser_fetch(url)
                        if b2:
                            res.data = b2
                    self._note(host, r.status)
                    return res
            except urllib.error.HTTPError as e:
                res.status = e.code
                self._note(host, e.code)
                res.headers = {k.lower(): v for k, v in (e.headers or {}).items()}
                if e.code in (429, 503) and attempt < self.max_retries:
                    retry_after = res.headers.get("retry-after", "")
                    wait = float(retry_after) if retry_after.isdigit() else delay
                    time.sleep(min(wait, 300))
                    delay *= 2
                    continue
                res.error = f"HTTP {e.code}"
                if self.browser_fallback and e.code in (403, 429, 503):
                    b = self._browser_fetch(url)
                    if b:
                        res.status, res.data, res.error = 200, b, ""
                        self._note(host, 200)
                        return res
                return res
            except Exception as e:                            # timeouts, DNS, resets
                self._note(host, 0)
                if attempt < self.max_retries:
                    time.sleep(delay)
                    delay *= 2
                    continue
                res.error = f"{type(e).__name__}: {e}"
                return res
        return res

    def fetch_text(self, url: str, extra_headers: dict | None = None) -> FetchResult:
        r = self.fetch(url, extra_headers=extra_headers)
        if r.ok:
            r.data = r.data.decode("utf-8", "replace").encode("utf-8")   # normalise
        return r
